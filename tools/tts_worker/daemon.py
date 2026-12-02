"""Windows worker for the GetMedia private TTS transport."""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import ssl
import subprocess
import threading
import time
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request, build_opener
from uuid import uuid4
import wave

from .config import load_config
from .downloads import DownloadCancelled, DownloadError, ModelDownloader
from .engine_tasks import JobCancelled, run_engine
from .manifest import ManifestError, TaskStore, default_file_path, now_epoch
from .models import ModelRegistry
from .paths import (PathSafetyError, WorkerLock, assert_chain_safe, ensure_dir, is_reparse_point,
                    resolve_transfer_path, sha256_file)


log = logging.getLogger("getmedia.tts")


def store_run_snapshots(store: TaskStore, snapshots) -> list[dict]:
    """Write Run snapshots delivered by poll/heartbeat; return ACKs for saved versions."""
    acks: dict[str, int] = {}
    if not isinstance(snapshots, list):
        return []
    for raw in snapshots[:100]:
        try:
            saved = store.save_run_snapshot_payload(raw)
        except (ManifestError, PathSafetyError, OSError, ValueError, KeyError):
            # Invalid or for a task this worker does not have yet: leave unacked,
            # the server keeps it pending and sends it again later.
            continue
        run_id = saved["run_id"]
        acks[run_id] = max(acks.get(run_id, 0), saved["version"])
    return [{"run_id": run_id, "version": version} for run_id, version in acks.items()]


class TransportError(RuntimeError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Transport:
    def __init__(self, config, boot):
        self.config, self.boot = config, boot
        address = urlsplit(config.server_url)
        if not address.hostname or address.username or address.password or address.query or address.fragment:
            raise ValueError("Worker 地址不合法")
        ctx = ssl.create_default_context(cafile=str(config.ca_file) if config.ca_file else None)
        self.opener = build_opener(ProxyHandler({}), HTTPSHandler(context=ctx), NoRedirect())

    def request(self, method, path, data=None, headers=None, timeout=None):
        base_headers = {"Authorization": f"Bearer {self.config.token}", "X-TTS-Boot": self.boot}
        if isinstance(data, dict):
            data = json.dumps(data, ensure_ascii=False).encode("utf-8")
            base_headers["Content-Type"] = "application/json"
        request = Request(self.config.server_url + "/worker/tts" + path, method=method, data=data,
                          headers={**base_headers, **(headers or {})})
        try:
            return self.opener.open(request, timeout=timeout or min(15, self.config.request_timeout))
        except HTTPError as error:
            with error:
                try:
                    detail = json.loads(error.read(4096)).get("detail", "工作机请求被拒绝")
                except (ValueError, AttributeError):
                    detail = "工作机请求被拒绝"
            raise TransportError(error.code, detail) from None

    def json(self, path, data):
        with self.request("POST", path, {"boot_id": self.boot, **data}) as response:
            return json.load(response)

    def upload(self, action, file, path):
        with path.open("rb") as stream:
            with self.request(
                "PUT", f"/actions/{action}/output?" + urlencode({"file_id": file["id"]}), stream,
                {"Content-Length": str(file["size"]), "Content-Type": "application/octet-stream",
                 "X-TTS-Size": str(file["size"]), "X-TTS-Sha256": file["sha256"]},
                timeout=self.config.upload_timeout,
            ) as response:
                return json.load(response)


class Worker:
    def __init__(self, config):
        self.config = config
        self.boot = uuid4().hex
        self.client = Transport(config, self.boot)
        self.store = TaskStore(config.tasks_dir)
        self.models = ModelRegistry(config.models_dir,
                                    applio_root=config.applio_root,
                                    root=config.root)
        self.downloader = ModelDownloader(config, self.models, config.model_catalog)
        self.cancel = threading.Event()
        self.stop = threading.Event()
        self.active = threading.Event()
        self.lost = threading.Event()
        self.caps_lock = threading.Lock()
        self.caps = {}
        self.acks_lock = threading.Lock()
        self.run_acks: dict[str, int] = {}
        self.last_contact = time.monotonic()
        self.last_model_scan = 0.0

    def take_run_acks(self) -> list[dict]:
        with self.acks_lock:
            return [{"run_id": run_id, "version": version}
                    for run_id, version in sorted(self.run_acks.items())]

    def drop_run_acks(self, sent: list[dict]) -> None:
        with self.acks_lock:
            for item in sent:
                if self.run_acks.get(item["run_id"]) == item["version"]:
                    self.run_acks.pop(item["run_id"], None)

    def remember_snapshots(self, snapshots) -> None:
        for ack in store_run_snapshots(self.store, snapshots):
            with self.acks_lock:
                if ack["version"] >= self.run_acks.get(ack["run_id"], -1):
                    self.run_acks[ack["run_id"]] = ack["version"]

    def telemetry(self):
        data = {"gpu": None}
        try:
            command = (str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/nvidia-smi.exe")
                       if os.name == "nt" else "nvidia-smi")
            result = subprocess.run(
                [command, "--query-gpu=name,memory.used,memory.total", "--format=csv,noheader,nounits"],
                capture_output=True, text=True, env=self.config.child_env(), cwd=self.config.root, timeout=4,
                creationflags=0x08000000 if os.name == "nt" else 0, check=True)
            name, used, total = result.stdout.splitlines()[0].rsplit(",", 2)
            data["gpu"] = {"name": name.strip(), "memory_used": int(used) * 1024**2,
                           "memory_total": int(total) * 1024**2}
        except (OSError, ValueError, IndexError, subprocess.SubprocessError):
            pass
        with self.caps_lock:
            data["capabilities"] = self.caps
        return data

    def refresh(self):
        caps = self.models.capabilities()
        caps["formats"] = [fmt.lower() for fmt in caps["formats"]]
        caps["min_free_bytes"] = self.config.min_free_bytes
        caps["model_downloads"] = bool(self.downloader.available)
        caps["model_catalog_version"] = self.downloader.version
        with self.caps_lock:
            self.caps = caps
        self.last_model_scan = time.monotonic()

    def heartbeat(self):
        while not self.stop.wait(self.config.heartbeat_interval):
            sent = self.take_run_acks()
            payload = self.telemetry()
            if sent:
                payload["run_acks"] = sent
            try:
                result = self.client.json("/heartbeat", payload)
                self.last_contact = time.monotonic()
                self.drop_run_acks(sent)
                self.remember_snapshots(result.get("runs"))
                if result.get("cancel_requested") and self.active.is_set():
                    self.cancel.set()
            except (OSError, ValueError, TransportError) as exc:
                log.warning("心跳失败 (%s)", type(exc).__name__)
                if self.active.is_set() and time.monotonic() - self.last_contact > 65:
                    self.lost.set()
                    self.cancel.set()

    def report(self, action, **data):
        return self.client.json(f"/actions/{action}/event", data)

    def finish(self, action, **data):
        for delay in (0, 1, 2, 4, 8, 16):
            if self.stop.wait(delay):
                break
            try:
                return self.client.json(f"/actions/{action}/finish", data)
            except TransportError as exc:
                if exc.status < 500:
                    raise
            except (OSError, ValueError):
                pass
        raise OSError("无法确认服务器收到作业结果")

    def transfer_input(self, action, task, file):
        folder = self.store.find_dir(task["id"])
        present = self.store.find_file(self.store.load(task["id"]) or {}, file["id"])
        relative = present["path"] if present else default_file_path(file["id"], file["name"])
        path = resolve_transfer_path(folder, relative)
        expected = file["sha256"]
        expected_size = file["size"]
        if not 0 < expected_size <= self.config.max_input_bytes:
            raise ValueError("文件大小超限")
        if path.exists() and (not path.is_file() or path.stat().st_size != expected_size
                              or sha256_file(path) != expected):
            raise ValueError("已有同路径文件，校验不一致，已保留原件")
        if not path.is_file():
            ensure_dir(path.parent)
            temporary = path.with_name("." + path.name + ".part")
            assert_chain_safe(folder, temporary)
            hasher, total = hashlib.sha256(), 0
            try:
                with self.client.request("GET", f"/actions/{action}/input") as response, temporary.open("wb") as stream:
                    while chunk := response.read(1024 * 1024):
                        total += len(chunk)
                        if total > expected_size:
                            raise ValueError("传输内容超过声明长度")
                        hasher.update(chunk)
                        stream.write(chunk)
                    stream.flush()
                    os.fsync(stream.fileno())
                if total != expected_size or hasher.hexdigest() != expected:
                    raise ValueError("输入文件 SHA-256 或大小校验失败")
                os.replace(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)
        self.store.add_or_update_file(task["id"], {**file, "path": relative, "ready": True, "staged": False})
        return relative

    def execute_job(self, action, task, job):
        tid, jid = task["id"], job["id"]
        previous = self.store.find_job(task, jid)
        if previous and previous["status"] in {"succeeded", "failed", "cancelled", "interrupted"}:
            return {"status": previous["status"], "error": previous["error"], "outputs": previous["outputs"],
                    **({"disk_bytes": previous["disk_bytes"]} if "disk_bytes" in previous else {})}
        manifest = self.store.add_or_update_job(tid, {**job, "status": "preparing"})
        folder = self.store.job_dir(tid, jid)
        log_path = folder / "log.txt"
        last_report = 0.0

        def progress(value, phase):
            nonlocal last_report
            now = time.monotonic()
            if now - last_report < 1:
                return
            last_report = now
            try:
                tail = ""
                if log_path.is_file():
                    with log_path.open("rb") as stream:
                        stream.seek(max(0, log_path.stat().st_size - 16000))
                        tail = stream.read(16000).decode("utf-8", "replace")
                self.report(action, status="running", progress=value, phase=phase, log=tail)
            except TransportError as exc:
                if exc.status in (404, 409):
                    self.lost.set()
                    self.cancel.set()
            except (OSError, ValueError):
                pass

        outputs, error, status = [], None, "failed"
        try:
            paths = [self.store.resolve_file(task, fid) for fid in manifest["input_ids"]]
            self.store.update_job(tid, jid, status="running", started_at=now_epoch())
            is_registration = job["kind"] == "register_checkpoint"
            engine_paths = paths[:4] if is_registration else paths
            artifacts = run_engine(self.config, self.models, job, engine_paths, folder, self.cancel, progress)
            if is_registration:
                if self.cancel.is_set():
                    raise JobCancelled("作业已取消")
                params = job["params"]
                if len(paths) > 4:
                    artifacts.extend(self.store.clean_checkpoints(
                        tid, jid, manifest["input_ids"][:4], params["cleanup_ids"],
                        confirmed_by=params["confirmed_by"], expected_files=params["cleanup_files"],
                    ))
                self.refresh()
            self.store.update_job(tid, jid, status="uploading_result")
            for artifact in artifacts:
                file = {"id": uuid4().hex, "name": artifact.name,
                        "path": artifact.relative_to(self.store.find_dir(tid)).as_posix(),
                        "size": artifact.stat().st_size, "sha256": sha256_file(artifact),
                        "kind": "output", "job_id": jid, "ready": True, "staged": False}
                if job["kind"] == "prepare_dataset" and artifact.suffix.lower() == ".wav":
                    try:
                        with wave.open(str(artifact), "rb") as audio:
                            file["duration_seconds"] = audio.getnframes() / audio.getframerate()
                    except (OSError, EOFError, wave.Error):
                        log.warning("无法读取训练片段的时长：%s", artifact.name)
                self.store.add_or_update_file(tid, file)
                outputs.append(file)
            self.store.update_job(tid, jid, outputs=outputs)
            try:
                self.report(action, status="uploading_result", progress=98, phase="回传产物", outputs=outputs)
                transfer_cap = job.get("transfer_limit_bytes")
                for file in outputs:
                    if self.cancel.is_set():
                        raise JobCancelled("作业已取消")
                    if isinstance(transfer_cap, int) and file["size"] > transfer_cap:
                        continue
                    self.client.upload(action, file, self.store.resolve_file(self.store.load(tid), file["id"]))
            except (OSError, TransportError) as exc:
                error = f"已在 Windows 保存，可重新获取。回传失败（{getattr(exc, 'status', '连接中断')}）"
                log.warning("%s", error)
            status = "succeeded"
        except JobCancelled:
            status = "interrupted" if self.lost.is_set() else "cancelled"
            error = "工作机失联，作业已中断" if self.lost.is_set() else "作业已取消"
        except (OSError, RuntimeError, ValueError, KeyError) as exc:
            error = str(exc)[:1000]
        try:
            with log_path.open("rb") as stream:
                stream.seek(max(0, log_path.stat().st_size - 16000))
                self.report(action, log=stream.read(16000).decode("utf-8", "replace"))
        except (OSError, TransportError, ValueError):
            pass
        metrics = {}
        if job["kind"] == "train" and job["params"].get("_pipeline") and status == "succeeded":
            try:
                total = 0
                for directory, folders, names in os.walk(folder):
                    folders[:] = [name for name in folders if not is_reparse_point(Path(directory) / name)]
                    for name in names:
                        path = Path(directory) / name
                        assert_chain_safe(folder, path)
                        total += path.stat().st_size
                metrics["disk_bytes"] = total
            except (OSError, PathSafetyError):
                log.warning("无法读取训练作业磁盘占用，作业 %s", jid)
        self.store.update_job(tid, jid, status=status, phase=status, error=error, ended_at=now_epoch(),
                              progress=100 if status == "succeeded" else None, outputs=outputs, **metrics)
        return {"status": status, "error": error, "outputs": outputs, **metrics}

    def download_model(self, action, key):
        if not self.downloader.available:
            raise ValueError("工作机没有可用的模型下载目录")
        last_report = [0.0]

        def progress(done, total, phase):
            now = time.monotonic()
            if phase == "downloading" and now - last_report[0] < 1:
                return
            last_report[0] = now
            try:
                self.report(action, status=phase, downloaded_bytes=int(done),
                            total_bytes=None if total is None else int(total),
                            phase="校验模型文件" if phase == "validating" else "下载模型文件")
            except (OSError, TransportError, ValueError):
                pass

        try:
            result = self.downloader.download(key, progress, self.cancel)
        except DownloadCancelled:
            raise JobCancelled("下载已取消") from None
        except DownloadError as exc:
            raise ValueError(str(exc)) from None
        downloaded = int(result.get("downloaded_bytes") or 0)
        total = result.get("total_bytes")
        self.refresh()
        return {"status": "succeeded", "downloaded_bytes": downloaded,
                "total_bytes": None if total is None else int(total)}

    def dispatch(self, action):
        kind = action["type"]
        aid = action["id"]
        if kind == "model_download":
            return self.download_model(aid, action.get("name"))
        task = action["task"]
        tid = task["id"]
        local = self.store.load(tid)
        if local is None and kind in {"task", "upload"}:
            local = self.store.create_task(tid, task["name"])
        if kind == "task":
            if isinstance(task.get("archived"), bool) and local.get("archived") != task["archived"]:
                self.store.save({**local, "archived": task["archived"]})
            return {"status": "succeeded"}
        if kind == "delete_task":
            self.store.delete_task(tid)
            return {"status": "succeeded"}
        if kind == "delete_file":
            self.store.delete_file(tid, action["file"]["id"])
            return {"status": "succeeded"}
        if local is None:
            raise ValueError("Windows 任务目录不存在")
        if kind == "upload":
            return {"status": "succeeded", "path": self.transfer_input(aid, local, action["file"])}
        if kind == "restore":
            file = self.store.find_file(local, action["file"]["id"])
            if file is None:
                raise ValueError("Windows 文件不在任务清单中")
            self.client.upload(aid, file, self.store.resolve_file(local, file["id"]))
            return {"status": "succeeded", "path": file["path"]}
        if kind == "job":
            return self.execute_job(aid, local, action["job"])
        if kind == "register":
            job = self.store.find_job(local, action["job"]["id"])
            if job is None or job["kind"] != "train" or job["status"] != "succeeded":
                raise ValueError("只能登记成功训练的模型")
            files = {file["name"]: self.store.resolve_file(local, file["id"]) for file in job["outputs"]}
            if "model.pth" not in files:
                raise ValueError("训练模型不存在")
            self.models.register_voice(files["model.pth"], files.get("model.index"),
                                       label=action["name"], sample_rate=job["params"].get("sample_rate"))
            self.refresh()
            return {"status": "succeeded"}
        raise ValueError("无法识别的动作类型")

    def run(self):
        self.models.ensure_layout()
        self.refresh()
        self.store.recover_interrupted()
        announced = False
        heartbeat = threading.Thread(target=self.heartbeat, daemon=True)
        heartbeat.start()
        try:
            while not self.stop.is_set():
                try:
                    if not announced:
                        inventory = self.store.inventory()
                        for index in range(0, len(inventory), 100):
                            self.client.json("/inventory", {"tasks": inventory[index:index + 100]})
                        announced = True
                    if time.monotonic() - self.last_model_scan >= self.config.heartbeat_interval * 3:
                        self.refresh()
                    sent = self.take_run_acks()
                    payload = self.telemetry()
                    if sent:
                        payload["run_acks"] = sent
                    response = self.client.json("/poll", payload)
                    self.last_contact = time.monotonic()
                    self.drop_run_acks(sent)
                    # Run/Step 快照和作业动作同一次 poll 下发；等待关卡不会因此入队。
                    self.remember_snapshots(response.get("runs"))
                    action = response.get("action")
                    if action is None:
                        self.stop.wait(self.config.poll_interval)
                        continue
                    self.cancel.clear()
                    self.lost.clear()
                    self.active.set()
                    try:
                        result = self.dispatch(action)
                    except TransportError as exc:
                        if action["type"] == "upload" and (exc.status == 409 or exc.status >= 500):
                            self.active.clear()
                            self.stop.wait(self.config.poll_interval)
                            continue
                        result = {"status": "failed", "error": str(exc)[:1000]}
                    except OSError as exc:
                        if action["type"] == "upload" and not isinstance(exc, PermissionError):
                            self.active.clear()
                            self.stop.wait(self.config.poll_interval)
                            continue
                        result = {"status": "failed", "error": str(exc)[:1000]}
                    except (RuntimeError, ValueError, KeyError) as exc:
                        log.warning("动作 %s 失败 (%s)", action["id"], type(exc).__name__)
                        result = {"status": "failed", "error": str(exc)[:1000]}
                    try:
                        self.finish(action["id"], **result)
                    finally:
                        self.active.clear()
                except (OSError, ValueError, TransportError) as exc:
                    log.warning("等待重连 (%s)", type(exc).__name__)
                    self.stop.wait(self.config.poll_interval)
        finally:
            self.stop.set()
            self.cancel.set()
            heartbeat.join(timeout=2)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path)
    args = parser.parse_args()
    config_values = os.environ.copy()
    if args.env_file is not None:
        root = Path(config_values.get("GETMEDIA_TTS_ROOT", r"E:\TTS"))
        assert_chain_safe(root, args.env_file)
        for line in args.env_file.read_text(encoding="utf-8-sig").splitlines():
            if line and not line.startswith("#"):
                name, value = line.split("=", 1)
                if name.startswith("GETMEDIA_TTS_"):
                    config_values[name] = value
    config = load_config(config_values)
    config.validate()
    config.ensure_layout()
    for variable in ("TEMP", "TMP", "TMPDIR"):
        os.environ[variable] = str(config.temp_dir)
    log_path = config.run_dir / "worker.log"
    assert_chain_safe(config.root, log_path)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[RotatingFileHandler(log_path, encoding="utf-8",
                                                     maxBytes=2 * 1024**2, backupCount=2)])
    try:
        with WorkerLock(config.run_dir / "worker.lock"):
            Worker(config).run()
    except (OSError, ValueError, RuntimeError):
        log.exception("Worker 启动或运行失败")
        raise


if __name__ == "__main__":
    main()
