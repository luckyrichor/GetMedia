"""Windows TTS：任务 / 文件 / 作业 / 动作队列的持久化服务。

浏览器永远只看到 uuid 和展示名；服务端暂存文件的真实路径由任务/文件 uuid 拼出。
所有写操作都在 ``BEGIN IMMEDIATE`` 事务里完成（见 db.make_engine），动作领取用
``status='claimed' + boot_id + lease_until`` 的持久租约，服务端重启不会重复派发。

状态机（作业）::

    queued -> preparing -> running -> uploading_result -> succeeded
                                 \\-> failed / cancelled / interrupted

调用方（tts_api / tts_worker_app）只负责 HTTP 形状，业务规则都在这里。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import unicodedata
import uuid
from pathlib import Path
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import text
from sqlalchemy.engine import Engine

from .config import Settings

# ---------- 常量 ----------

JOB_ACTIVE = ("queued", "preparing", "running", "uploading_result")
JOB_TERMINAL = ("succeeded", "failed", "cancelled", "interrupted")
JOB_STATUSES = frozenset(JOB_ACTIVE + JOB_TERMINAL)
ACTION_TYPES = frozenset({"task", "upload", "job", "restore", "register", "delete_file", "delete_task"})
FILE_KINDS = frozenset({"input", "output"})
TERMINAL_FINISH = frozenset({"succeeded", "failed", "cancelled", "interrupted"})
EVENT_STATUSES = frozenset({"preparing", "running", "uploading_result"})
EMPTY_CAPABILITIES = {
    "separation": [],
    "voice": [],
    "pretrained": [],
    "f0_methods": [],
    "formats": [],
}

_UUID_RE = re.compile(r"^[0-9a-f]{32}$")
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_BOOT_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_TOKEN_RE = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"
_CTRL = re.compile(r"[\x00-\x1f\x7f]")

# 新建任务名的白名单。只用于 create_task；文件/模型/清单里的旧名字继续走
# validate_name，避免收紧历史数据。
_TASK_NAME_MAX = 120
_TASK_NAME_DOTS = frozenset("·・‧•･⋅")
_TASK_NAME_DETAIL = "任务名只能包含文字、数字、空格、连字符、下划线和中点"


class TtsError(Exception):
    """带 HTTP 语义的业务错误；两个 HTTP 层都映射成 ``{detail, code}``。"""

    def __init__(self, status: int, code: str, detail: str):
        super().__init__(code)
        self.status, self.code, self.detail = status, code, detail


# ---------- 基础校验 ----------

def new_id() -> str:
    return uuid.uuid4().hex


def now_int(value) -> int:
    return int(value)


def clean_text(value, limit: int, *, fallback: str = "") -> str:
    if not isinstance(value, str):
        return fallback
    out = _CTRL.sub("", value).strip()
    return out[:limit] or fallback


def validate_id(value, field: str = "id") -> str:
    if not isinstance(value, str) or not _UUID_RE.match(value):
        raise TtsError(422, "invalid_id", f"{field} 必须是 32 位十六进制编号")
    return value


def validate_sha(value, field: str = "sha256") -> str:
    if not isinstance(value, str) or not _SHA_RE.match(value.lower()):
        raise TtsError(422, "invalid_sha256", f"{field} 必须是 64 位十六进制 SHA-256")
    return value.lower()


def validate_name(value, field: str = "名字") -> str:
    out = clean_text(value, 255)
    if not out:
        raise TtsError(422, "invalid_name", f"{field}不能为空")
    return out


def validate_task_name(value) -> str:
    """新建任务名的白名单校验。

    允许各语种文字、数字、组合记号、ASCII 空格、连字符、下划线和常见中点；
    其余标点、控制符、其他空白一律拒绝。**不裁剪、不替换**输入，避免悄悄把
    坏名字洗成另一个名字。历史任务只在展示时读取，不经过这里。
    """
    if not isinstance(value, str) or not value:
        raise TtsError(422, "invalid_task_name", "任务名不能为空")
    if len(value) > _TASK_NAME_MAX:
        raise TtsError(422, "invalid_task_name", f"任务名不能超过 {_TASK_NAME_MAX} 个字符")
    if value != value.strip():
        raise TtsError(422, "invalid_task_name", "任务名首尾不能有空白")
    has_text = False
    for ch in value:
        category = unicodedata.category(ch)
        if category[0] in ("L", "N"):
            has_text = True
        elif category[0] == "M":
            continue
        elif ch == " " or ch in "-_" or ch in _TASK_NAME_DOTS:
            continue
        else:
            raise TtsError(422, "invalid_task_name", _TASK_NAME_DETAIL)
    if not has_text:
        raise TtsError(422, "invalid_task_name", "任务名不能只有符号或空格")
    return value


def validate_boot(value) -> str:
    if not isinstance(value, str) or not _BOOT_RE.match(value):
        raise TtsError(422, "invalid_boot_id", "boot_id 不合法")
    return value


def safe_rel_path(value, *, job_id: str | None = None) -> str:
    """校验工作机传回的相对路径：POSIX 分段、无盘符/反斜杠/上跳，且位于 input 或 jobs/<id>/output。"""
    if not isinstance(value, str):
        raise TtsError(422, "invalid_path", "文件路径不合法")
    raw = value.strip()
    if not raw or len(raw) > 512 or raw.startswith("/") or "\\" in raw or ":" in raw or "\x00" in raw:
        raise TtsError(422, "invalid_path", "文件路径不合法")
    parts = raw.split("/")
    if len(parts) < 2 or len(parts) > 12:
        raise TtsError(422, "invalid_path", "文件路径不合法")
    for part in parts:
        if not part or part in (".", "..") or len(part) > 128:
            raise TtsError(422, "invalid_path", "文件路径不合法")
    if parts[0] == "input":
        return raw
    if parts[0] == "jobs" and len(parts) >= 4 and parts[2] == "output":
        validate_id(parts[1], "作业编号")
        if job_id is not None and parts[1] != job_id:
            raise TtsError(422, "invalid_path", "输出路径不属于该作业")
        return raw
    raise TtsError(422, "invalid_path", "文件路径必须位于 input/ 或 jobs/<id>/output/ 下")


def sha256_file(path: Path, limit: int | None = None) -> tuple[int, str]:
    h, size = hashlib.sha256(), 0
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            size += len(chunk)
            if limit is not None and size > limit:
                raise TtsError(413, "file_too_large", "文件超过单个上限")
            h.update(chunk)
    return size, h.hexdigest()


# ---------- 参数模型（与 Windows 端各自校验一遍） ----------

class SeparateParams(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str = Field(min_length=1, max_length=64, pattern=_TOKEN_RE)
    stem: str = Field(default="all", pattern=r"^[A-Za-z][A-Za-z0-9_ -]{0,31}$")
    format: Literal["wav", "flac", "mp3", "ogg", "m4a"] = "wav"


class ConvertParams(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str = Field(min_length=1, max_length=64, pattern=_TOKEN_RE)
    pitch: int = Field(default=0, ge=-24, le=24)
    index_rate: float = Field(default=0.75, ge=0, le=1)
    f0_method: Literal["rmvpe", "crepe", "fcpe"] = "rmvpe"
    protect: float = Field(default=0.5, ge=0, le=0.5)
    format: Literal["wav", "flac", "mp3", "ogg", "m4a"] = "wav"


class TrainParams(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=64)
    sample_rate: Literal[32000, 40000, 48000] = 40000
    epochs: int = Field(default=20, ge=1, le=2000)
    batch_size: int = Field(default=2, ge=1, le=16)
    save_every: int = Field(default=5, ge=1, le=100)
    pretrained: str = Field(default="default", pattern=r"^(default|none|[A-Za-z0-9][A-Za-z0-9._-]{0,63})$")

    @field_validator("name")
    @classmethod
    def _name(cls, v):
        return validate_name(v, "模型名")


_PARAM_MODELS = {"separate": SeparateParams, "convert": ConvertParams, "train": TrainParams}


def validate_params(kind: str, params) -> dict:
    model = _PARAM_MODELS.get(kind)
    if model is None:
        raise TtsError(422, "invalid_kind", "不支持的作业类型")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise TtsError(422, "invalid_params", "参数格式不正确")
    try:
        return model.model_validate(params).model_dump()
    except ValidationError:
        raise TtsError(422, "invalid_params", "参数超出允许范围") from None


# ---------- 服务 ----------

class TtsService:
    def __init__(self, engine: Engine | None, settings: Settings, clock):
        self.engine, self.s, self.clock = engine, settings, clock
        self.root = Path(settings.tts_dir)
        self.staging = self.root / "staging"

    # ----- 基础 -----
    @property
    def enabled(self) -> bool:
        return bool(self.s.tts_enabled and self.engine is not None)

    def now(self) -> int:
        return int(self.clock())

    def _ensure_ready(self) -> None:
        if not self.enabled:
            raise TtsError(503, "tts_disabled", "语音功能尚未启用")
        self.staging.mkdir(parents=True, exist_ok=True)
        try:
            self.staging.chmod(0o700)
        except OSError:
            pass

    def prepare(self) -> None:
        """给 HTTP 层准备暂存目录用（上传临时文件与正式暂存同盘，rename 才是原子的）。"""
        self._ensure_ready()

    def _staging_path(self, task_id: str, file_id: str) -> Path:
        # 只用两个 uuid 拼路径；浏览器给的名字只入库展示，不参与路径
        return self.staging / validate_id(task_id, "任务编号") / validate_id(file_id, "文件编号")

    # ----- 序列化 -----
    @staticmethod
    def _file_json(row) -> dict:
        m = row._mapping
        return {
            "id": m["id"], "name": m["name"], "path": m["path"], "size": int(m["size"] or 0),
            "sha256": m["sha256"], "ready": bool(m["ready"]), "kind": m["kind"],
            "job_id": m["job_id"], "staged": bool(m["staged"]),
            "transfer_error": m["transfer_error"],
        }

    def _job_json(self, row, *, include_log: bool = False) -> dict:
        m = row._mapping
        params = {}
        try:
            params = json.loads(m["params_json"] or "{}")
        except (TypeError, ValueError):
            params = {}
        try:
            input_ids = json.loads(m["input_ids"] or "[]")
        except (TypeError, ValueError):
            input_ids = []
        error = m["error"] or m["transfer_error"] or m["register_error"]
        out = {
            "id": m["id"], "task_id": m["task_id"], "kind": m["kind"], "status": m["status"],
            "progress": m["progress"], "phase": m["phase"], "created_at": m["created_at"],
            "started_at": m["started_at"], "ended_at": m["ended_at"], "error": error,
            "params": params, "input_ids": input_ids, "cancel_requested": bool(m["cancel_requested"]),
            "register_name": m["register_name"], "registered_at": m["registered_at"],
        }
        if include_log:
            out["log"] = m["log"] or ""
        return out

    def _task_status(self, files, jobs) -> str:
        statuses = [j["status"] for j in jobs]
        if any(s in ("preparing", "running", "uploading_result") for s in statuses):
            return "running"
        if any(s == "queued" for s in statuses):
            return "queued"
        if statuses:
            if any(s in ("failed", "interrupted") for s in statuses):
                return "failed"
            if all(s == "cancelled" for s in statuses):
                return "cancelled"
            if all(s in JOB_TERMINAL for s in statuses):
                return "done"
            return "queued"
        if files:
            return "ready" if all(f["ready"] for f in files) else "draft"
        return "draft"

    def _task_json(self, c, row, *, include_deleting: bool = False, include_log: bool = False) -> dict:
        m = row._mapping
        sql = "SELECT * FROM tts_files WHERE task_id=:t"
        if not include_deleting:
            sql += " AND delete_requested=0"
        sql += " ORDER BY created_at, rowid"
        files = [self._file_json(r) for r in c.execute(text(sql), {"t": m["id"]})]
        jobs = [self._job_json(r, include_log=include_log) for r in c.execute(
            text("SELECT * FROM tts_jobs WHERE task_id=:t ORDER BY created_at, rowid"), {"t": m["id"]})]
        return {
            "id": m["id"], "name": m["name"], "created_at": m["created_at"],
            "files": files, "jobs": jobs, "status": self._task_status(files, jobs),
        }

    def _job_by_id(self, c, job_id: str):
        row = c.execute(text("SELECT * FROM tts_jobs WHERE id=:j"), {"j": job_id}).first()
        if row is None:
            raise TtsError(404, "job_not_found", "作业不存在")
        return row

    def _file_by_id(self, c, file_id: str, *, allow_deleting: bool = False):
        row = c.execute(text("SELECT * FROM tts_files WHERE id=:f"), {"f": file_id}).first()
        if row is None or (not allow_deleting and row._mapping["delete_requested"]):
            raise TtsError(404, "file_not_found", "文件不存在")
        return row

    def _task_by_id(self, c, task_id: str, *, allow_deleting: bool = False):
        row = c.execute(text("SELECT * FROM tts_tasks WHERE id=:t"), {"t": task_id}).first()
        if row is None or (not allow_deleting and row._mapping["delete_requested"]):
            raise TtsError(404, "task_not_found", "任务不存在")
        return row

    def _touch_task(self, c, task_id: str, now: int) -> None:
        c.execute(text("UPDATE tts_tasks SET updated_at=:n WHERE id=:t"), {"n": now, "t": task_id})

    # ================= 浏览器侧 =================

    def state(self) -> dict:
        self._ensure_ready()
        now = self.now()
        with self.engine.begin() as c:
            self._expire_leases(c, now)
            used = int(c.execute(text("SELECT COALESCE(SUM(size),0) FROM tts_files WHERE staged=1")).scalar_one())
            worker = c.execute(text("SELECT * FROM tts_workers ORDER BY last_seen_at DESC LIMIT 1")).first()
            tasks = [self._task_json(c, r) for r in c.execute(
                text("SELECT * FROM tts_tasks WHERE delete_requested=0 ORDER BY created_at DESC, rowid DESC"))]
            active_job = None
            online = False
            gpu, caps = None, dict(EMPTY_CAPABILITIES)
            if worker is not None:
                w = worker._mapping
                online = now - int(w["last_seen_at"]) <= self.s.tts_online_seconds
                try:
                    gpu = json.loads(w["gpu_json"]) if w["gpu_json"] else None
                except (TypeError, ValueError):
                    gpu = None
                try:
                    caps = json.loads(w["capabilities_json"]) if w["capabilities_json"] else dict(EMPTY_CAPABILITIES)
                except (TypeError, ValueError):
                    caps = dict(EMPTY_CAPABILITIES)
                if online:
                    a = c.execute(text(
                        "SELECT job_id FROM tts_actions WHERE boot_id=:b AND status='claimed'"
                        " AND type='job' AND job_id IS NOT NULL LIMIT 1"), {"b": w["boot_id"]}).first()
                    active_job = a._mapping["job_id"] if a is not None else None
            return {
                "worker": {"online": online, "active_job": active_job, "gpu": gpu, "capabilities": caps},
                "tasks": tasks,
                "staging": {"used": used, "limit": int(self.s.tts_staging_limit_bytes)},
            }

    def get_job(self, job_id: str) -> dict:
        self._ensure_ready()
        with self.engine.begin() as c:
            return self._job_json(self._job_by_id(c, job_id), include_log=True)

    def create_task(self, name: str) -> dict:
        self._ensure_ready()
        name = validate_task_name(name)
        tid, now = new_id(), self.now()
        with self.engine.begin() as c:
            c.execute(text("INSERT INTO tts_tasks(id,name,status,created_at,updated_at)"
                           " VALUES(:i,:n,'draft',:t,:t)"), {"i": tid, "n": name, "t": now})
            self._enqueue(c, "task", task_id=tid, now=now)
            row = self._task_by_id(c, tid, allow_deleting=True)
            return self._task_json(c, row)

    def stage_input(self, task_id: str, name: str, tmp_path: Path, size: int, sha256: str) -> dict:
        """把浏览器上传的临时文件收进服务端暂存；返回 File（ready=false，等工作机分发）。"""
        self._ensure_ready()
        task_id = validate_id(task_id, "任务编号")
        name = validate_name(name, "文件名")
        sha256 = validate_sha(sha256)
        tmp_path = Path(tmp_path)
        if not tmp_path.is_file():
            raise TtsError(400, "empty_upload", "上传内容为空")
        real_size = tmp_path.stat().st_size
        if real_size != int(size) or real_size > self.s.tts_max_file_bytes:
            tmp_path.unlink(missing_ok=True)
            raise TtsError(413, "file_too_large", "文件超过单个上限")
        fid, now = new_id(), self.now()
        dest = self._staging_path(task_id, fid)
        try:
            with self.engine.begin() as c:
                self._task_by_id(c, task_id)
                used = int(c.execute(text("SELECT COALESCE(SUM(size),0) FROM tts_files WHERE staged=1")).scalar_one())
                if used + real_size > self.s.tts_staging_limit_bytes:
                    raise TtsError(507, "staging_full", "服务器暂存空间不足，请先删除或确认已下载的文件")
                dest.parent.mkdir(parents=True, exist_ok=True)
                try:
                    os.replace(tmp_path, dest)
                except OSError:
                    raise TtsError(500, "storage_error", "服务端暂存写入失败") from None
                try:
                    c.execute(text(
                        "INSERT INTO tts_files(id,task_id,name,path,size,sha256,ready,kind,staged,created_at,updated_at)"
                        " VALUES(:i,:t,:n,:p,:s,:h,0,'input',1,:now,:now)"),
                        {"i": fid, "t": task_id, "n": name, "p": f"input/{fid}", "s": real_size,
                         "h": sha256, "now": now})
                    self._touch_task(c, task_id, now)
                    self._enqueue(c, "upload", task_id=task_id, file_id=fid, now=now)
                except Exception:
                    dest.unlink(missing_ok=True)
                    raise
                return self._file_json(self._file_by_id(c, fid))
        except Exception:
            Path(tmp_path).unlink(missing_ok=True)
            raise

    def create_job(self, task_id: str, kind: str, input_ids, params) -> dict:
        self._ensure_ready()
        task_id = validate_id(task_id, "任务编号")
        if kind not in _PARAM_MODELS:
            raise TtsError(422, "invalid_kind", "不支持的作业类型")
        norm = validate_params(kind, params)
        if not isinstance(input_ids, list) or not input_ids or len(input_ids) > 16:
            raise TtsError(422, "invalid_inputs", "请选择 1–16 个输入文件")
        ids = []
        for raw in input_ids:
            fid = validate_id(raw, "输入文件编号")
            if fid in ids:
                raise TtsError(422, "invalid_inputs", "输入文件重复")
            ids.append(fid)
        jid, now = new_id(), self.now()
        with self.engine.begin() as c:
            self._task_by_id(c, task_id)
            for fid in ids:
                f = self._file_by_id(c, fid)
                m = f._mapping
                if m["task_id"] != task_id or m["kind"] != "input":
                    raise TtsError(409, "invalid_inputs", "输入文件不属于该任务")
                if not m["ready"]:
                    raise TtsError(409, "input_not_ready", "输入文件尚未同步到 Windows 工作机")
            c.execute(text(
                "INSERT INTO tts_jobs(id,task_id,kind,status,created_at,params_json,input_ids,updated_at)"
                " VALUES(:i,:t,:k,'queued',:now,:p,:ids,:now)"),
                {"i": jid, "t": task_id, "k": kind, "p": json.dumps(norm, ensure_ascii=False, sort_keys=True),
                 "ids": json.dumps(ids), "now": now})
            self._enqueue(c, "job", task_id=task_id, job_id=jid, now=now)
            self._touch_task(c, task_id, now)
            return self._job_json(self._job_by_id(c, jid))

    def cancel_job(self, job_id: str) -> dict:
        self._ensure_ready()
        job_id = validate_id(job_id, "作业编号")
        now = self.now()
        with self.engine.begin() as c:
            job = self._job_by_id(c, job_id)
            m = job._mapping
            if m["status"] in JOB_TERMINAL:
                return self._job_json(job)
            pending = c.execute(text(
                "SELECT id FROM tts_actions WHERE job_id=:j AND type='job' AND status='pending'"),
                {"j": job_id}).first()
            if pending is not None:
                c.execute(text("UPDATE tts_actions SET status='cancelled', done_at=:n, updated_at=:n, error=:e"
                               " WHERE id=:a"), {"n": now, "e": "已取消", "a": pending._mapping["id"]})
                c.execute(text("UPDATE tts_jobs SET status='cancelled', ended_at=:n, updated_at=:n,"
                               " phase='已取消' WHERE id=:j"), {"n": now, "j": job_id})
            else:
                # 已被工作机领走：不强行改状态，等工作机在下一次心跳看到 cancel_requested
                c.execute(text("UPDATE tts_jobs SET cancel_requested=1, updated_at=:n WHERE id=:j"),
                          {"n": now, "j": job_id})
            self._touch_task(c, m["task_id"], now)
            return self._job_json(self._job_by_id(c, job_id))

    def register_model(self, job_id: str, name: str) -> dict:
        self._ensure_ready()
        job_id = validate_id(job_id, "作业编号")
        name = validate_name(name, "模型名")
        now = self.now()
        with self.engine.begin() as c:
            job = self._job_by_id(c, job_id)
            m = job._mapping
            if m["kind"] != "train":
                raise TtsError(409, "not_train_job", "只有训练作业可以登记模型")
            if m["status"] != "succeeded":
                raise TtsError(409, "job_not_succeeded", "训练尚未成功完成")
            if m["registered_at"] is not None:
                raise TtsError(409, "already_registered", "该模型已经登记过")
            existing = c.execute(text(
                "SELECT id,status FROM tts_actions WHERE job_id=:j AND type='register'"
                " AND status IN ('pending','claimed') LIMIT 1"), {"j": job_id}).first()
            if existing is not None:
                return {"queued": True, "job_id": job_id, "action_id": existing._mapping["id"]}
            c.execute(text("UPDATE tts_jobs SET register_name=:n, register_error=NULL, updated_at=:t WHERE id=:j"),
                      {"n": name, "t": now, "j": job_id})
            aid = self._enqueue(c, "register", task_id=m["task_id"], job_id=job_id, name=name, now=now)
            return {"queued": True, "job_id": job_id, "action_id": aid}

    def restore_file(self, file_id: str) -> dict:
        self._ensure_ready()
        file_id = validate_id(file_id, "文件编号")
        now = self.now()
        with self.engine.begin() as c:
            row = self._file_by_id(c, file_id)
            m = row._mapping
            if not m["ready"] and not (m["kind"] == "input" and m["staged"]):
                raise TtsError(409, "file_not_ready", "文件尚未在 Windows 校验完成")
            action = "restore" if m["ready"] else "upload"
            if m["ready"] and m["staged"]:
                return {"queued": False, "file": self._file_json(row)}
            existing = c.execute(text(
                "SELECT id FROM tts_actions WHERE file_id=:f AND type=:a"
                " AND status IN ('pending','claimed') LIMIT 1"), {"f": file_id, "a": action}).first()
            if existing is not None:
                return {"queued": True, "file": self._file_json(row), "action_id": existing._mapping["id"]}
            aid = self._enqueue(c, action, task_id=m["task_id"], file_id=file_id, now=now)
            return {"queued": True, "file": self._file_json(row), "action_id": aid}

    def download_path(self, file_id: str) -> tuple[Path, dict]:
        self._ensure_ready()
        file_id = validate_id(file_id, "文件编号")
        with self.engine.begin() as c:
            row = self._file_by_id(c, file_id)
            m = row._mapping
            if not m["ready"]:
                raise TtsError(409, "file_not_ready", "文件尚未在 Windows 校验完成")
            if not m["staged"]:
                raise TtsError(409, "file_not_staged", "文件尚未同步到服务器")
            path = self._staging_path(m["task_id"], file_id)
            if not path.is_file():
                c.execute(text("UPDATE tts_files SET staged=0, updated_at=:n WHERE id=:f"),
                          {"n": self.now(), "f": file_id})
                raise TtsError(409, "file_not_staged", "文件尚未同步到服务器")
            return path, self._file_json(row)

    def ack_file(self, file_id: str, size: int, sha256: str) -> dict:
        self._ensure_ready()
        file_id = validate_id(file_id, "文件编号")
        sha256 = validate_sha(sha256)
        if not isinstance(size, int) or size < 0:
            raise TtsError(422, "invalid_size", "文件大小不合法")
        now = self.now()
        with self.engine.begin() as c:
            row = self._file_by_id(c, file_id, allow_deleting=True)
            m = row._mapping
            if not m["ready"]:
                raise TtsError(409, "file_not_ready", "文件尚未在 Windows 校验完成")
            if int(m["size"] or 0) != size or (m["sha256"] or "") != sha256:
                raise TtsError(409, "hash_mismatch", "文件校验不一致，未删除服务器副本")
            if not m["staged"]:
                return self._file_json(row)
            path = self._staging_path(m["task_id"], file_id)
            path.unlink(missing_ok=True)
            c.execute(text("UPDATE tts_files SET staged=0, transfer_error=NULL, updated_at=:n WHERE id=:f"),
                      {"n": now, "f": file_id})
            return self._file_json(self._file_by_id(c, file_id, allow_deleting=True))

    def delete_task(self, task_id: str) -> dict:
        self._ensure_ready()
        task_id = validate_id(task_id, "任务编号")
        now = self.now()
        with self.engine.begin() as c:
            task = self._task_by_id(c, task_id, allow_deleting=True)
            m = task._mapping
            if m["delete_requested"]:
                return {"queued": True, "task_id": task_id}
            busy = c.execute(text(
                "SELECT 1 FROM tts_jobs WHERE task_id=:t AND status IN"
                " ('queued','preparing','running','uploading_result') LIMIT 1"), {"t": task_id}).first()
            if busy is not None:
                raise TtsError(409, "task_busy", "还有排队或运行中的作业，不能删除")
            c.execute(text("UPDATE tts_tasks SET delete_requested=1, error=NULL, updated_at=:n WHERE id=:t"),
                      {"n": now, "t": task_id})
            # 尚未被领取的分发/恢复/登记动作直接取消；已领取的让工作机自己收尾
            c.execute(text("UPDATE tts_actions SET status='cancelled', done_at=:n, updated_at=:n, error='任务已删除'"
                           " WHERE task_id=:t AND status='pending' AND type!='delete_task'"),
                      {"n": now, "t": task_id})
            self._enqueue(c, "delete_task", task_id=task_id, now=now)
            return {"queued": True, "task_id": task_id}

    def delete_file(self, file_id: str) -> dict:
        self._ensure_ready()
        file_id = validate_id(file_id, "文件编号")
        now = self.now()
        with self.engine.begin() as c:
            row = self._file_by_id(c, file_id, allow_deleting=True)
            m = row._mapping
            if m["delete_requested"]:
                return {"queued": True, "file_id": file_id}
            busy = c.execute(text(
                "SELECT 1 FROM tts_jobs WHERE status IN ('queued','preparing','running','uploading_result')"
                " AND (id=:j OR input_ids LIKE :like) LIMIT 1"),
                {"j": m["job_id"] or "", "like": f'%"{file_id}"%'}).first()
            if busy is not None:
                raise TtsError(409, "file_busy", "文件正被排队或运行中的作业使用，不能删除")
            # 还没被工作机取走的输入文件：Windows 端没有副本，直接删服务端暂存
            active_upload = c.execute(text(
                "SELECT 1 FROM tts_actions WHERE file_id=:f AND type='upload' AND status='claimed'"
            ), {"f": file_id}).first()
            if m["kind"] == "input" and not m["ready"] and not active_upload:
                path = self._staging_path(m["task_id"], file_id)
                path.unlink(missing_ok=True)
                c.execute(text("DELETE FROM tts_files WHERE id=:f"), {"f": file_id})
                c.execute(text("DELETE FROM tts_actions WHERE file_id=:f AND status IN ('pending','claimed')"),
                          {"f": file_id})
                self._touch_task(c, m["task_id"], now)
                return {"deleted": True, "file_id": file_id}
            c.execute(text("UPDATE tts_files SET delete_requested=1, transfer_error=NULL, updated_at=:n WHERE id=:f"),
                      {"n": now, "f": file_id})
            c.execute(text("UPDATE tts_actions SET status='cancelled', done_at=:n, updated_at=:n, error='文件已删除'"
                           " WHERE file_id=:f AND status='pending' AND type!='delete_file'"),
                      {"n": now, "f": file_id})
            self._enqueue(c, "delete_file", task_id=m["task_id"], file_id=file_id, now=now)
            return {"queued": True, "file_id": file_id}

    # ================= 工作机侧 =================

    def poll(self, boot_id: str, gpu, capabilities) -> dict:
        self._ensure_ready()
        boot_id = validate_boot(boot_id)
        now = self.now()
        with self.engine.begin() as c:
            self._touch_worker(c, boot_id, gpu, capabilities, now)
            self._reconcile(c, boot_id, now)
            row = c.execute(text(
                "SELECT * FROM tts_actions WHERE boot_id=:b AND status='claimed'"
                " ORDER BY created_at, rowid LIMIT 1"), {"b": boot_id}).first()
            if row is not None:
                return {"action": self._action_json(c, row)}
            for _ in range(20):
                cand = c.execute(text(
                    "SELECT * FROM tts_actions WHERE status='pending' ORDER BY created_at, rowid LIMIT 1")).first()
                if cand is None:
                    return {"action": None}
                a = cand._mapping
                if a["type"] == "job" and a["job_id"]:
                    job = c.execute(text("SELECT * FROM tts_jobs WHERE id=:j"), {"j": a["job_id"]}).first()
                    if job is None or job._mapping["status"] in JOB_TERMINAL:
                        c.execute(text("UPDATE tts_actions SET status='cancelled', done_at=:n, updated_at=:n"
                                       " WHERE id=:a"), {"n": now, "a": a["id"]})
                        continue
                    if job._mapping["cancel_requested"]:
                        c.execute(text("UPDATE tts_actions SET status='cancelled', done_at=:n, updated_at=:n,"
                                       " error='已取消' WHERE id=:a"), {"n": now, "a": a["id"]})
                        c.execute(text("UPDATE tts_jobs SET status='cancelled', ended_at=:n, updated_at=:n,"
                                       " phase='已取消' WHERE id=:j"), {"n": now, "j": a["job_id"]})
                        continue
                    c.execute(text("UPDATE tts_jobs SET status='preparing', started_at=COALESCE(started_at,:n),"
                                   " phase=COALESCE(phase,'准备中'), updated_at=:n WHERE id=:j"),
                              {"n": now, "j": a["job_id"]})
                c.execute(text("UPDATE tts_actions SET status='claimed', boot_id=:b, lease_until=:l,"
                               " attempts=attempts+1, updated_at=:n WHERE id=:a"),
                          {"b": boot_id, "l": now + self.s.tts_lease_seconds, "n": now, "a": a["id"]})
                claimed = c.execute(text("SELECT * FROM tts_actions WHERE id=:a"), {"a": a["id"]}).first()
                return {"action": self._action_json(c, claimed)}
            return {"action": None}

    def heartbeat(self, boot_id: str, gpu, capabilities) -> dict:
        self._ensure_ready()
        boot_id = validate_boot(boot_id)
        now = self.now()
        with self.engine.begin() as c:
            self._touch_worker(c, boot_id, gpu, capabilities, now)
            self._reconcile(c, boot_id, now)
            rows = c.execute(text(
                "SELECT * FROM tts_actions WHERE boot_id=:b AND status='claimed'"), {"b": boot_id}).all()
            cancel = False
            for r in rows:
                m = r._mapping
                c.execute(text("UPDATE tts_actions SET lease_until=:l, updated_at=:n WHERE id=:a"),
                          {"l": now + self.s.tts_lease_seconds, "n": now, "a": m["id"]})
                if m["type"] == "job" and m["job_id"]:
                    j = c.execute(text("SELECT cancel_requested,status FROM tts_jobs WHERE id=:j"),
                                  {"j": m["job_id"]}).first()
                    if j is not None and j._mapping["cancel_requested"] and j._mapping["status"] in JOB_ACTIVE:
                        cancel = True
            return {"cancel_requested": cancel}

    def action_input(self, action_id: str, boot_id: str, file_id: str | None = None) -> tuple[Path, dict]:
        self._ensure_ready()
        action_id, boot_id = validate_id(action_id, "动作编号"), validate_boot(boot_id)
        now = self.now()
        with self.engine.begin() as c:
            action = self._claim_owned(c, action_id, boot_id, now)
            a = action._mapping
            if a["type"] == "upload":
                fid = a["file_id"]
            elif a["type"] == "job":
                jrow = c.execute(text("SELECT input_ids FROM tts_jobs WHERE id=:j"), {"j": a["job_id"]}).first()
                ids = json.loads((jrow._mapping["input_ids"] if jrow is not None else None) or "[]")
                if file_id is None:
                    if len(ids) != 1:
                        raise TtsError(409, "file_id_required", "该作业有多个输入，请指定 file_id")
                    fid = ids[0]
                else:
                    fid = validate_id(file_id, "文件编号")
                    if fid not in ids:
                        raise TtsError(409, "invalid_input", "该文件不是此作业的输入")
            elif a["type"] == "task":
                if file_id is None:
                    raise TtsError(409, "file_id_required", "请指定要读取的输入文件")
                fid = validate_id(file_id, "文件编号")
                f = self._file_by_id(c, fid)
                if f._mapping["task_id"] != a["task_id"] or f._mapping["kind"] != "input":
                    raise TtsError(409, "invalid_input", "该文件不是此任务的输入")
            else:
                raise TtsError(409, "no_input", "该动作没有可读取的输入文件")
            row = self._file_by_id(c, fid)
            m = row._mapping
            if not m["staged"]:
                raise TtsError(409, "file_not_staged", "文件尚未同步到服务器")
            path = self._staging_path(m["task_id"], fid)
            if not path.is_file():
                c.execute(text("UPDATE tts_files SET staged=0, updated_at=:n WHERE id=:f"),
                          {"n": now, "f": fid})
                raise TtsError(409, "file_not_staged", "文件尚未同步到服务器")
            return path, self._file_json(row)

    def put_output(self, action_id: str, boot_id: str, file_id: str, tmp_path: Path,
                   declared_size: int, declared_sha: str) -> dict:
        """工作机把产物传回服务端暂存；容量不足时保留 Windows 端文件并写可见的传输错误。"""
        self._ensure_ready()
        action_id, boot_id = validate_id(action_id, "动作编号"), validate_boot(boot_id)
        file_id = validate_id(file_id, "文件编号")
        declared_sha = validate_sha(declared_sha)
        if not isinstance(declared_size, int) or declared_size < 0:
            Path(tmp_path).unlink(missing_ok=True)
            raise TtsError(422, "invalid_size", "文件大小不合法")
        if declared_size > self.s.tts_max_file_bytes:
            Path(tmp_path).unlink(missing_ok=True)
            raise TtsError(413, "file_too_large", "文件超过单个上限")
        now = self.now()
        with self.engine.begin() as c:
            action = self._claim_owned(c, action_id, boot_id, now)
            a = action._mapping
            if a["type"] not in ("job", "restore"):
                raise TtsError(409, "invalid_action", "该动作不接受产物上传")
            row = self._file_by_id(c, file_id, allow_deleting=True)
            m = row._mapping
            if a["type"] == "job":
                if not a["job_id"] or m["job_id"] != a["job_id"] or m["kind"] != "output":
                    raise TtsError(409, "invalid_output", "该文件不是此作业的产物")
            else:
                if m["id"] != a["file_id"]:
                    raise TtsError(409, "invalid_output", "该文件不是此恢复动作的对象")
            if m["sha256"] and (m["sha256"] != declared_sha or int(m["size"] or 0) != declared_size):
                raise TtsError(409, "hash_mismatch", "文件元数据与实际内容不一致")
            real_size, real_sha = sha256_file(Path(tmp_path))
            if real_size != declared_size or real_sha != declared_sha:
                Path(tmp_path).unlink(missing_ok=True)
                raise TtsError(409, "hash_mismatch", "文件校验不一致，未写入服务器暂存")
            used = int(c.execute(text("SELECT COALESCE(SUM(size),0) FROM tts_files WHERE staged=1")).scalar_one())
            old = int(m["size"] or 0) if m["staged"] else 0
            if used - old + real_size > self.s.tts_staging_limit_bytes:
                msg = "服务器暂存空间不足，产物仍保留在 Windows 端，可稍后用恢复功能重传"
                c.execute(text("UPDATE tts_files SET transfer_error=:e, updated_at=:n WHERE id=:f"),
                          {"e": msg, "n": now, "f": file_id})
                if a["type"] == "job":
                    c.execute(text("UPDATE tts_jobs SET transfer_error=:e, updated_at=:n WHERE id=:j"),
                              {"e": msg, "n": now, "j": a["job_id"]})
                result = None
            else:
                dest = self._staging_path(m["task_id"], file_id)
                dest.parent.mkdir(parents=True, exist_ok=True)
                try:
                    os.replace(tmp_path, dest)
                except OSError:
                    raise TtsError(500, "storage_error", "服务端暂存写入失败") from None
                c.execute(text("UPDATE tts_files SET size=:s, sha256=:h, staged=1, ready=1, transfer_error=NULL,"
                               " staged_at=:n, updated_at=:n WHERE id=:f"),
                          {"s": real_size, "h": real_sha, "n": now, "f": file_id})
                result = self._file_json(self._file_by_id(c, file_id, allow_deleting=True))
        if result is None:
            Path(tmp_path).unlink(missing_ok=True)
            raise TtsError(507, "staging_full", msg)
        return result

    def record_stage_failure(self, action_id, boot_id, file_id, message):
        now = self.now()
        with self.engine.begin() as conn:
            action = self._claim_owned(conn, validate_id(action_id), validate_boot(boot_id), now)._mapping
            file = self._file_by_id(conn, validate_id(file_id))._mapping
            for_job = action["type"] == "job" and file["job_id"] == action["job_id"]
            for_restore = action["type"] == "restore" and file["id"] == action["file_id"]
            if for_job or for_restore:
                conn.execute(text("UPDATE tts_files SET transfer_error=:e WHERE id=:i"),
                             {"e": message, "i": file_id})
            if for_job:
                conn.execute(text("UPDATE tts_jobs SET transfer_error=:e WHERE id=:i"),
                             {"e": message, "i": action["job_id"]})

    def event(self, action_id: str, boot_id: str, body: dict) -> dict:
        self._ensure_ready()
        action_id, boot_id = validate_id(action_id, "动作编号"), validate_boot(boot_id)
        now = self.now()
        with self.engine.begin() as c:
            action = self._claim_owned(c, action_id, boot_id, now)
            a = action._mapping
            if a["type"] != "job" or not a["job_id"]:
                raise TtsError(409, "invalid_action", "该动作不接受作业事件")
            job = self._job_by_id(c, a["job_id"])
            if job._mapping["status"] in JOB_TERMINAL:
                raise TtsError(409, "job_finished", "作业已经结束")
            status = body.get("status")
            if status is not None:
                if status not in EVENT_STATUSES:
                    raise TtsError(422, "invalid_status", "事件状态不合法")
                c.execute(text("UPDATE tts_jobs SET status=:s, updated_at=:n WHERE id=:j"),
                          {"s": status, "n": now, "j": a["job_id"]})
            progress = body.get("progress")
            if progress is not None:
                if not isinstance(progress, int) or not 0 <= progress <= 100:
                    raise TtsError(422, "invalid_progress", "进度必须是 0–100 的整数")
                c.execute(text("UPDATE tts_jobs SET progress=:p, updated_at=:n WHERE id=:j"),
                          {"p": progress, "n": now, "j": a["job_id"]})
            if body.get("phase") is not None:
                c.execute(text("UPDATE tts_jobs SET phase=:p, updated_at=:n WHERE id=:j"),
                          {"p": clean_text(body.get("phase"), 200), "n": now, "j": a["job_id"]})
            if body.get("log") is not None:
                log = str(body.get("log") or "")[-int(self.s.tts_log_tail_chars):]
                c.execute(text("UPDATE tts_jobs SET log=:l, updated_at=:n WHERE id=:j"),
                          {"l": log, "n": now, "j": a["job_id"]})
            for item in body.get("outputs") or []:
                self._upsert_output(c, job, item, now)
            return {"ok": True}

    def finish(self, action_id: str, boot_id: str, body: dict) -> dict:
        self._ensure_ready()
        action_id, boot_id = validate_id(action_id, "动作编号"), validate_boot(boot_id)
        status = body.get("status")
        if status not in TERMINAL_FINISH:
            raise TtsError(422, "invalid_status", "结束状态不合法")
        error = clean_text(body.get("error"), 2000, fallback="") or None
        now = self.now()
        with self.engine.begin() as c:
            row = c.execute(text("SELECT * FROM tts_actions WHERE id=:a"), {"a": action_id}).first()
            if row is None:
                raise TtsError(404, "action_not_found", "动作不存在")
            a = row._mapping
            if a["status"] == "done":
                return {"ok": True, "idempotent": True}
            if a["status"] != "claimed" or a["boot_id"] != boot_id or a["lease_until"] <= now:
                raise TtsError(409, "action_lease_lost", "动作租约已失效")
            if a["type"] == "job" and a["job_id"]:
                job = self._job_by_id(c, a["job_id"])
                for item in body.get("outputs") or []:
                    self._upsert_output(c, job, item, now)
                self._finish_job(c, job, status, error, now)
            elif a["type"] == "task" and status != "succeeded":
                c.execute(text("UPDATE tts_tasks SET error=:e, updated_at=:n WHERE id=:t"),
                          {"e": error or "Windows 任务目录创建失败", "n": now, "t": a["task_id"]})
            elif a["type"] == "upload" and a["file_id"]:
                if status == "succeeded":
                    path = body.get("path")
                    safe = safe_rel_path(path)
                    frow = self._file_by_id(c, a["file_id"], allow_deleting=True)
                    if frow._mapping["kind"] == "input" and not safe.startswith("input/"):
                        raise TtsError(422, "invalid_path", "输入文件必须位于 input/ 下")
                    m = frow._mapping
                    self._stage_file(m["task_id"], m["id"]).unlink(missing_ok=True)
                    c.execute(text("UPDATE tts_files SET path=:p, ready=1, staged=0, staged_at=NULL,"
                                   " transfer_error=NULL, updated_at=:n WHERE id=:f"),
                              {"p": safe, "n": now, "f": a["file_id"]})
                else:
                    c.execute(text("UPDATE tts_files SET transfer_error=:e, updated_at=:n WHERE id=:f"),
                              {"e": error or "同步到 Windows 失败", "n": now, "f": a["file_id"]})
            elif a["type"] == "restore" and a["file_id"]:
                if status == "succeeded":
                    if body.get("path") is not None:
                        safe = safe_rel_path(body.get("path"))
                        c.execute(text("UPDATE tts_files SET path=:p, transfer_error=NULL, updated_at=:n"
                                       " WHERE id=:f"), {"p": safe, "n": now, "f": a["file_id"]})
                else:
                    c.execute(text("UPDATE tts_files SET transfer_error=:e, updated_at=:n WHERE id=:f"),
                              {"e": error or "恢复传输失败", "n": now, "f": a["file_id"]})
            elif a["type"] == "register" and a["job_id"]:
                if status == "succeeded":
                    c.execute(text("UPDATE tts_jobs SET registered_at=:n, register_error=NULL, updated_at=:n"
                                   " WHERE id=:j"), {"n": now, "j": a["job_id"]})
                else:
                    c.execute(text("UPDATE tts_jobs SET register_error=:e, updated_at=:n WHERE id=:j"),
                              {"e": error or "模型登记失败", "n": now, "j": a["job_id"]})
            elif a["type"] == "delete_file" and a["file_id"]:
                if status == "succeeded":
                    frow = c.execute(text("SELECT task_id FROM tts_files WHERE id=:f"), {"f": a["file_id"]}).first()
                    c.execute(text("DELETE FROM tts_files WHERE id=:f"), {"f": a["file_id"]})
                    c.execute(text("DELETE FROM tts_actions WHERE file_id=:f AND id<>:action AND status IN ('pending','claimed')"),
                              {"f": a["file_id"], "action": action_id})
                    if frow is not None:
                        self._stage_file(frow._mapping["task_id"], a["file_id"]).unlink(missing_ok=True)
                        self._touch_task(c, frow._mapping["task_id"], now)
                else:
                    c.execute(text("UPDATE tts_files SET delete_requested=0, transfer_error=:e, updated_at=:n"
                                   " WHERE id=:f"), {"e": error or "Windows 端删除失败", "n": now, "f": a["file_id"]})
            elif a["type"] == "delete_task" and a["task_id"]:
                if status == "succeeded":
                    c.execute(text("DELETE FROM tts_actions WHERE task_id=:t AND id<>:action AND status IN ('pending','claimed')"),
                              {"t": a["task_id"], "action": action_id})
                    c.execute(text("DELETE FROM tts_tasks WHERE id=:t"), {"t": a["task_id"]})
                    shutil.rmtree(self.staging / a["task_id"], ignore_errors=True)
                else:
                    c.execute(text("UPDATE tts_tasks SET delete_requested=0, error=:e, updated_at=:n WHERE id=:t"),
                              {"e": error or "Windows 端删除失败", "n": now, "t": a["task_id"]})
            c.execute(text("UPDATE tts_actions SET status='done', done_at=:n, updated_at=:n, error=:e"
                           " WHERE id=:a"), {"n": now, "e": error, "a": action_id})
            return {"ok": True}

    def inventory(self, boot_id: str, tasks) -> dict:
        """从工作机清单恢复索引：只补缺、不覆盖已有的服务端状态。"""
        self._ensure_ready()
        boot_id = validate_boot(boot_id)
        if not isinstance(tasks, list):
            raise TtsError(422, "invalid_inventory", "清单格式不正确")
        now = self.now()
        counts = {"tasks_added": 0, "files_added": 0, "jobs_added": 0, "skipped": 0}
        with self.engine.begin() as c:
            self._touch_worker(c, boot_id, None, None, now)
            for item in tasks[:1000]:
                try:
                    tid = validate_id(item.get("id"), "任务编号")
                    name = validate_name(item.get("name"), "任务名")
                    created = int(item.get("created_at") or now)
                except (TtsError, TypeError, ValueError, AttributeError):
                    counts["skipped"] += 1
                    continue
                exists = c.execute(text("SELECT 1 FROM tts_tasks WHERE id=:t"), {"t": tid}).first()
                if exists is None:
                    c.execute(text("INSERT INTO tts_tasks(id,name,status,created_at,updated_at)"
                                   " VALUES(:i,:n,'draft',:c,:u)"),
                              {"i": tid, "n": name, "c": created, "u": now})
                    counts["tasks_added"] += 1
                for f in (item.get("files") or [])[:200]:
                    try:
                        info = self._inventory_file(f, tid)
                    except (TtsError, TypeError, ValueError, AttributeError):
                        counts["skipped"] += 1
                        continue
                    if c.execute(text("SELECT 1 FROM tts_files WHERE id=:f"), {"f": info["id"]}).first() is None:
                        c.execute(text(
                            "INSERT INTO tts_files(id,task_id,name,path,size,sha256,ready,kind,job_id,"
                            "staged,created_at,updated_at) VALUES(:i,:t,:n,:p,:s,:h,:r,:k,:j,0,:c,:u)"),
                            {**info, "t": tid, "c": now, "u": now})
                        counts["files_added"] += 1
                for j in (item.get("jobs") or [])[:200]:
                    try:
                        info = self._inventory_job(j, tid)
                    except (TtsError, TypeError, ValueError, AttributeError):
                        counts["skipped"] += 1
                        continue
                    existing = c.execute(text("SELECT * FROM tts_jobs WHERE id=:j"), {"j": info["id"]}).first()
                    if existing is not None:
                        continue
                    c.execute(text(
                        "INSERT INTO tts_jobs(id,task_id,kind,status,progress,phase,created_at,started_at,"
                        "ended_at,error,params_json,input_ids,log,updated_at) VALUES(:i,:t,:k,:s,:p,:ph,:c,"
                        ":st,:en,:e,:pa,:ins,:log,:u)"),
                        {**info, "t": tid, "u": now})
                    counts["jobs_added"] += 1
        return counts

    # ================= 清扫 =================

    def _expire_leases(self, conn, now):
        rows = conn.execute(text(
            "SELECT * FROM tts_actions WHERE status='claimed' AND lease_until<=:n"
        ), {"n": now}).all()
        for row in rows:
            self._expire_action(conn, row._mapping, now)
        return len(rows)

    def sweep(self) -> dict:
        """Expire recoverable server copies. The task catalog is permanent."""
        out = {"leases": 0, "staged": 0, "orphans": 0, "actions": 0}
        if not self.enabled:
            return out
        now = self.now()
        with self.engine.begin() as conn:
            out["leases"] = self._expire_leases(conn, now)
            stale = conn.execute(text(
                "SELECT id,task_id FROM tts_files WHERE ready=1 AND staged=1 AND staged_at<=:cutoff"
            ), {"cutoff": now - self.s.tts_retention_seconds}).all()
            for row in stale:
                self._staging_path(row.task_id, row.id).unlink(missing_ok=True)
                conn.execute(text("UPDATE tts_files SET staged=0, staged_at=NULL WHERE id=:i"), {"i": row.id})
            out["staged"] = len(stale)
            out["actions"] = conn.execute(
                text("DELETE FROM tts_actions WHERE status IN ('done','cancelled') AND done_at<:c"),
                {"c": now - 86400}).rowcount
            conn.execute(text("DELETE FROM tts_workers WHERE last_seen_at<:c"), {"c": now - 30 * 86400})
        out["orphans"] = self._sweep_files(now)
        return out

    # ================= 内部 =================

    def _enqueue(self, c, type_: str, *, task_id=None, file_id=None, job_id=None, name=None, now=None) -> str:
        aid, now = new_id(), (self.now() if now is None else now)
        try:
            c.execute(text(
                "INSERT INTO tts_actions(id,type,task_id,file_id,job_id,name,status,created_at,updated_at)"
                " VALUES(:i,:y,:t,:f,:j,:n,'pending',:now,:now)"),
                {"i": aid, "y": type_, "t": task_id, "f": file_id, "j": job_id, "n": name,
                 "now": now})
        except Exception:
            # 唯一索引挡重复排队：返回已有动作编号，调用方保持幂等
            row = c.execute(text(
                "SELECT id FROM tts_actions WHERE type=:y AND status='pending'"
                " AND IFNULL(task_id,'')=:t AND IFNULL(file_id,'')=:f AND IFNULL(job_id,'')=:j"),
                {"y": type_, "t": task_id or "", "f": file_id or "", "j": job_id or ""}).first()
            if row is None:
                raise
            return row._mapping["id"]
        return aid

    def _action_json(self, c, row) -> dict:
        m = row._mapping
        out = {"id": m["id"], "type": m["type"], "task": None}
        if m["task_id"]:
            task = c.execute(text("SELECT * FROM tts_tasks WHERE id=:t"), {"t": m["task_id"]}).first()
            out["task"] = self._task_json(c, task, include_deleting=True) if task is not None else None
        if m["file_id"]:
            f = c.execute(text("SELECT * FROM tts_files WHERE id=:f"), {"f": m["file_id"]}).first()
            if f is not None:
                out["file"] = self._file_json(f)
        if m["job_id"]:
            j = c.execute(text("SELECT * FROM tts_jobs WHERE id=:j"), {"j": m["job_id"]}).first()
            if j is not None:
                out["job"] = self._job_json(j)
        if m["name"]:
            out["name"] = m["name"]
        return out

    def _claim_owned(self, c, action_id: str, boot_id: str, now: int):
        row = c.execute(text("SELECT * FROM tts_actions WHERE id=:a"), {"a": action_id}).first()
        if row is None:
            raise TtsError(404, "action_not_found", "动作不存在")
        m = row._mapping
        if m["status"] != "claimed" or m["boot_id"] != boot_id or m["lease_until"] <= now:
            raise TtsError(409, "action_lease_lost", "动作不属于当前工作机或租约已失效")
        c.execute(text("UPDATE tts_actions SET lease_until=:l, updated_at=:n WHERE id=:a"),
                  {"l": now + self.s.tts_lease_seconds, "n": now, "a": action_id})
        return row

    def _touch_worker(self, c, boot_id: str, gpu, capabilities, now: int) -> None:
        gpu_json = json.dumps(gpu, ensure_ascii=False, sort_keys=True) if gpu is not None else None
        caps_json = json.dumps(capabilities, ensure_ascii=False, sort_keys=True) if capabilities is not None else None
        if caps_json is not None and len(caps_json) > 65536:
            raise TtsError(413, "capabilities_too_large", "能力清单过大")
        c.execute(text(
            "INSERT INTO tts_workers(boot_id,gpu_json,capabilities_json,last_seen_at,created_at,updated_at)"
            " VALUES(:b,:g,:c,:n,:n,:n)"
            " ON CONFLICT(boot_id) DO UPDATE SET last_seen_at=:n, updated_at=:n,"
            " gpu_json=COALESCE(:g,gpu_json), capabilities_json=COALESCE(:c,capabilities_json)"),
            {"b": boot_id, "g": gpu_json, "c": caps_json, "n": now})

    def _reconcile(self, c, boot_id: str, now: int) -> None:
        """处理别的 boot 留下的动作和本 boot 超时的租约：作业中断，其余动作重排队。"""
        rows = c.execute(text("SELECT * FROM tts_actions WHERE status='claimed'")).all()
        for row in rows:
            m = row._mapping
            if m["boot_id"] == boot_id and m["lease_until"] is not None and int(m["lease_until"]) > now:
                continue
            self._expire_action(c, m, now)

    def _expire_action(self, c, m, now: int) -> None:
        if m["type"] == "job" and m["job_id"]:
            job = c.execute(text("SELECT status FROM tts_jobs WHERE id=:j"), {"j": m["job_id"]}).first()
            if job is not None and job._mapping["status"] in JOB_ACTIVE:
                c.execute(text("UPDATE tts_jobs SET status='interrupted', ended_at=:n, updated_at=:n,"
                               " phase='已中断', error=COALESCE(error,:e) WHERE id=:j"),
                          {"n": now, "e": "Windows 工作机离线或租约超时，作业已中断", "j": m["job_id"]})
            c.execute(text("UPDATE tts_actions SET status='done', done_at=:n, updated_at=:n,"
                           " error=COALESCE(error,'租约超时') WHERE id=:a"), {"n": now, "a": m["id"]})
            return
        # 上传/恢复/登记/删除这类动作可安全重试，回到待领取
        c.execute(text("UPDATE tts_actions SET status='pending', boot_id=NULL, lease_until=NULL,"
                       " updated_at=:n WHERE id=:a"), {"n": now, "a": m["id"]})

    def _finish_job(self, c, job, status: str, error: str | None, now: int) -> None:
        m = job._mapping
        if m["status"] in JOB_TERMINAL:
            return
        progress = 100 if status == "succeeded" else m["progress"]
        phase = {"succeeded": "已完成", "failed": "失败", "cancelled": "已取消",
                 "interrupted": "已中断"}[status]
        c.execute(text(
            "UPDATE tts_jobs SET status=:s, progress=:p, phase=:ph, ended_at=:n, updated_at=:n,"
            " error=CASE WHEN :s='succeeded' THEN error ELSE COALESCE(:e,error) END WHERE id=:j"),
            {"s": status, "p": progress, "ph": phase, "n": now, "e": error, "j": m["id"]})
        self._touch_task(c, m["task_id"], now)

    def _upsert_output(self, c, job, item, now: int) -> None:
        if not isinstance(item, dict):
            raise TtsError(422, "invalid_output", "产物信息格式不正确")
        fid = validate_id(item.get("id"), "产物编号")
        name = validate_name(item.get("name"), "产物名")
        size = item.get("size")
        if not isinstance(size, int) or size < 0 or size > self.s.tts_max_file_bytes:
            raise TtsError(422, "invalid_size", "产物大小不合法")
        sha = validate_sha(item.get("sha256"))
        jm = job._mapping
        path = safe_rel_path(item.get("path"), job_id=jm["id"])
        ready = True if item.get("ready") is None else bool(item.get("ready"))
        existing = c.execute(text("SELECT * FROM tts_files WHERE id=:f"), {"f": fid}).first()
        if existing is None:
            c.execute(text(
                "INSERT INTO tts_files(id,task_id,name,path,size,sha256,ready,kind,job_id,staged,"
                "created_at,updated_at) VALUES(:i,:t,:n,:p,:s,:h,:r,'output',:j,0,:now,:now)"),
                {"i": fid, "t": jm["task_id"], "n": name, "p": path, "s": size, "h": sha,
                 "r": 1 if ready else 0, "j": jm["id"], "now": now})
            return
        em = existing._mapping
        if em["job_id"] != jm["id"]:
            raise TtsError(409, "output_conflict", "产物编号已被其他作业占用")
        if em["staged"] and (int(em["size"] or 0) != size or em["sha256"] != sha or em["path"] != path):
            raise TtsError(409, "output_conflict", "已暂存的产物不能被覆盖")
        c.execute(text("UPDATE tts_files SET name=:n, path=:p, size=:s, sha256=:h, ready=:r, updated_at=:u"
                       " WHERE id=:f"),
                  {"n": name, "p": path, "s": size, "h": sha, "r": 1 if ready else 0,
                   "u": now, "f": fid})

    def _inventory_file(self, item, task_id: str) -> dict:
        if not isinstance(item, dict):
            raise TtsError(422, "invalid_file", "文件清单格式不正确")
        fid = validate_id(item.get("id"), "文件编号")
        kind = item.get("kind")
        if kind not in FILE_KINDS:
            kind = "output" if item.get("job_id") else "input"
        size = item.get("size")
        if not isinstance(size, int) or size < 0 or size > self.s.tts_max_file_bytes:
            raise TtsError(422, "invalid_size", "文件大小不合法")
        path = item.get("path")
        path = safe_rel_path(path) if path else (f"input/{fid}" if kind == "input" else None)
        sha = item.get("sha256")
        name = validate_name(item.get("name"), "文件名")
        return {
            "id": fid, "i": fid, "name": name, "n": name, "path": path, "p": path,
            "s": size, "h": validate_sha(sha) if sha else None, "r": 1 if item.get("ready") else 0,
            "k": kind, "j": validate_id(item.get("job_id"), "作业编号") if item.get("job_id") else None,
        }

    def _inventory_job(self, item, task_id: str) -> dict:
        if not isinstance(item, dict):
            raise TtsError(422, "invalid_job", "作业清单格式不正确")
        jid = validate_id(item.get("id"), "作业编号")
        kind = item.get("kind")
        if kind not in _PARAM_MODELS:
            raise TtsError(422, "invalid_kind", "作业类型不合法")
        status = item.get("status")
        if status not in JOB_STATUSES:
            raise TtsError(422, "invalid_status", "作业状态不合法")
        if status not in JOB_TERMINAL:
            item = dict(item, phase="已中断", error="从 Windows 清单恢复，旧作业不会重新执行",
                        ended_at=self.now())
            status = "interrupted"
        params = item.get("params") or {}
        input_ids = item.get("input_ids") or []
        if not isinstance(params, dict) or not isinstance(input_ids, list):
            raise TtsError(422, "invalid_inventory", "作业清单格式不正确")
        for fid in input_ids[:16]:
            validate_id(fid, "输入编号")
        progress = item.get("progress")
        if progress is not None and (not isinstance(progress, int) or not 0 <= progress <= 100):
            progress = None
        log = str(item.get("log") or "")[-int(self.s.tts_log_tail_chars):]
        return {
            "id": jid, "status": status,
            "i": jid, "k": kind, "s": status, "p": progress,
            "ph": clean_text(item.get("phase"), 200) or None,
            "c": int(item.get("created_at") or self.now()),
            "st": item.get("started_at"), "en": item.get("ended_at"),
            "e": clean_text(item.get("error"), 2000) or None,
            "pa": json.dumps(params, ensure_ascii=False, sort_keys=True)[:20000],
            "ins": json.dumps([validate_id(x, "输入编号") for x in input_ids], ensure_ascii=False),
            "log": log,
        }

    def _stage_file(self, task_id: str, file_id: str) -> Path:
        try:
            return self._staging_path(task_id, file_id)
        except TtsError:
            return Path("/nonexistent")

    def _sweep_files(self, now: int) -> int:
        """删掉不在库里的暂存文件 / 残缺 .part；同时把盘上已不存在的文件标回未暂存。"""
        orphans = 0
        if not self.staging.exists():
            return 0
        with self.engine.begin() as c:
            staged = {r._mapping["id"] for r in c.execute(text("SELECT id FROM tts_files WHERE staged=1")).all()}
            for f in self.staging.rglob("*"):
                if not f.is_file():
                    continue
                if f.suffix == ".part":
                    if now - int(f.stat().st_mtime) > 3600:
                        f.unlink(missing_ok=True)
                        orphans += 1
                    continue
                if f.name not in staged:
                    if now - int(f.stat().st_mtime) > 3600:
                        f.unlink(missing_ok=True)
                        orphans += 1
            for fid in list(staged):
                row = c.execute(text("SELECT task_id FROM tts_files WHERE id=:f"), {"f": fid}).first()
                if row is None:
                    continue
                p = self._staging_path(row._mapping["task_id"], fid)
                if not p.is_file():
                    c.execute(text("UPDATE tts_files SET staged=0, updated_at=:n WHERE id=:f"),
                              {"n": now, "f": fid})
        return orphans
