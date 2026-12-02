"""网页端格式转换的 HTTP 层与任务执行（schema v29）。

同一次上传的源文件共用一组目标格式。数据库保留任务和文件元数据，
实际文件独立存放于 ``<cache_dir>/format-convert/job-<id>/``。
首次确认保存时清理整批源文件和转换产物，未确认的任务按服务器配置的缓存期限清理。
下载凭据绑定到任务、所有者及本次下载的字节大小和 SHA-256。
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import re
import shutil
import threading
import time
import uuid
import zipfile
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import BackgroundTasks, Depends, File, Form, Query, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from . import format_convert as fc
from .errors import ApiError
from .service import AuthCtx

# 一台机器同时只跑一个转换：转换可能是 VP9 编码，两个并发就能把接口拖到无响应。
log = logging.getLogger(__name__)
# 每个账号同时最多几个未结束的任务；全局再留一个上限，防止队列无限长。
_USER_ACTIVE_LIMIT = 3
_GLOBAL_ACTIVE_LIMIT = 20
_MAX_SOURCES = 1000  # Starlette multipart parser file-count limit
# 暂存目录名与目录内文件名都是服务端生成的；这里只做一层防穿越校验（防库被手工改坏）。
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")
_UNSAFE = re.compile(r'[\x00-\x1f\x7f/\\:*?"<>|]')
_TERMINAL = ("done", "failed", "cancelled", "expired")


# ---------------------------------------------------------------- 请求 / 响应

class AckBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["output", "bundle", "selection"] = "output"
    receipt: str | None = Field(default=None, min_length=64, max_length=64)
    output_id: int | None = Field(default=None, ge=1)
    size: int = Field(ge=0)
    sha256: str = Field(min_length=64, max_length=64)


class ConvertSource(BaseModel):
    id: int
    name: str
    media_type: str
    bytes: int


class DownloadSelection(BaseModel):
    files: list[Annotated[str, Field(pattern=r"^[so]:[1-9][0-9]{0,5}$")]] = Field(
        min_length=1, max_length=_MAX_SOURCES * (fc.MAX_FORMATS + 1)
    )


class ConvertOutput(BaseModel):
    id: int
    format: str
    media_type: str
    name: str
    bytes: int
    sha256: str
    source_id: int = 1


class ConvertJobOut(BaseModel):
    id: int
    source_name: str
    input_ext: str
    media_type: str
    bytes: int
    duration_sec: float | None = None
    status: str
    stage: str = ""
    formats: list[str] = Field(default_factory=list)
    sources: list[ConvertSource] = Field(default_factory=list)
    outputs: list[ConvertOutput] = Field(default_factory=list)
    done_count: int = 0
    total_count: int = 0
    error_code: str | None = None
    error_detail: str | None = None
    ttl_seconds: int = 0
    expires_at: int | None = None
    acked_at: int | None = None
    created_at: int
    started_at: int | None = None
    finished_at: int | None = None


_COLS = (
    "id, user_id, source_name, input_ext, media_type, bytes, duration_sec, status, stage,"
    " formats_json, outputs_json, done_count, total_count, error_code, error_detail,"
    " ttl_seconds, expires_at, cancelled, created_at, started_at, finished_at, acked_at, sources_json"
)


def _row_to_dict(row) -> dict:
    m = row._mapping
    try:
        formats = json.loads(m["formats_json"] or "[]")
    except ValueError:
        formats = []
    try:
        outputs = json.loads(m["outputs_json"] or "[]")
    except ValueError:
        outputs = []
    sources = json.loads(m["sources_json"])
    if not sources:
        sources = [{
            "id": 1, "name": m["source_name"], "file": f"source.{m['input_ext']}",
            "media_type": m["media_type"], "bytes": int(m["bytes"] or 0),
        }]
    return {
        "sources": sources,
        "id": m["id"],
        "user_id": m["user_id"],
        "source_name": m["source_name"],
        "input_ext": m["input_ext"],
        "media_type": m["media_type"],
        "bytes": int(m["bytes"] or 0),
        "duration_sec": m["duration_sec"],
        "status": m["status"],
        "stage": m["stage"] or "",
        "formats": formats if isinstance(formats, list) else [],
        "outputs": outputs if isinstance(outputs, list) else [],
        "done_count": int(m["done_count"] or 0),
        "total_count": int(m["total_count"] or 0),
        "error_code": m["error_code"],
        "error_detail": m["error_detail"],
        "ttl_seconds": int(m["ttl_seconds"] or 0),
        "expires_at": m["expires_at"],
        "cancelled": bool(m["cancelled"]),
        "created_at": m["created_at"],
        "started_at": m["started_at"],
        "finished_at": m["finished_at"],
        "acked_at": m["acked_at"],
    }


def _public(job: dict) -> dict:
    return {k: v for k, v in job.items() if k != "user_id"}


class ConvertStore:
    """``convert_jobs`` 的读写。所有面向账号的查询都带 ``user_id``，不提供裸按 id 取。"""

    def __init__(self, engine, clock):
        self.engine, self.now = engine, clock

    def create(self, user_id: str, *, source_name: str, input_ext: str, media_type: str,
               nbytes: int, duration: float, formats: list[str], ttl_seconds: int, sources: list[dict]) -> dict:
        now = int(self.now())
        with self.engine.begin() as c:
            c.execute(text(
                "INSERT INTO convert_jobs(user_id, source_name, input_ext, media_type, bytes,"
                " duration_sec, status, stage, formats_json, total_count, ttl_seconds, created_at, sources_json)"
                " VALUES(:u,:n,:e,:m,:b,:d,'queued','',:f,:total,:ttl,:t,:sources)"),
                {"u": user_id, "n": source_name, "e": input_ext, "m": media_type, "b": nbytes,
                 "d": duration, "f": json.dumps(formats), "total": len(formats) * len(sources),
                 "sources": json.dumps(sources, ensure_ascii=False), "ttl": ttl_seconds, "t": now})
            job_id = int(c.execute(text("SELECT last_insert_rowid()")).scalar_one())
            row = c.execute(text(f"SELECT {_COLS} FROM convert_jobs WHERE id=:i"),
                            {"i": job_id}).first()
        return _row_to_dict(row)

    def get(self, user_id: str, job_id: int) -> dict:
        with self.engine.begin() as c:
            row = c.execute(text(f"SELECT {_COLS} FROM convert_jobs WHERE id=:i AND user_id=:u"),
                            {"i": job_id, "u": user_id}).first()
        if row is None:
            raise ApiError(404, "convert_not_found", "没有这个转换任务")
        return _row_to_dict(row)

    def get_any(self, job_id: int) -> dict:
        with self.engine.begin() as c:
            row = c.execute(text(f"SELECT {_COLS} FROM convert_jobs WHERE id=:i"),
                            {"i": job_id}).first()
        if row is None:
            raise ApiError(404, "convert_not_found", "没有这个转换任务")
        return _row_to_dict(row)

    def list(self, user_id: str, limit: int) -> list[dict]:
        with self.engine.begin() as c:
            rows = c.execute(text(f"SELECT {_COLS} FROM convert_jobs WHERE user_id=:u"
                                  " ORDER BY id DESC LIMIT :n"), {"u": user_id, "n": limit}).fetchall()
        return [_row_to_dict(r) for r in rows]

    def update(self, job_id: int, **fields) -> None:
        if not fields:
            return
        sets = ", ".join(f"{k}=:{k}" for k in fields)
        with self.engine.begin() as c:
            c.execute(text(f"UPDATE convert_jobs SET {sets} WHERE id=:i"), {**fields, "i": job_id})

    def active_count(self, user_id: str | None = None) -> int:
        sql = "SELECT COUNT(*) FROM convert_jobs WHERE status IN ('queued','running')"
        params: dict = {}
        if user_id is not None:
            sql += " AND user_id=:u"
            params["u"] = user_id
        with self.engine.begin() as c:
            return int(c.execute(text(sql), params).scalar_one())

    def is_cancelled(self, job_id: int) -> bool:
        with self.engine.begin() as c:
            value = c.execute(text("SELECT cancelled FROM convert_jobs WHERE id=:i"),
                              {"i": job_id}).scalar_one_or_none()
        return bool(value)

    def cancel(self, user_id: str, job_id: int) -> dict:
        job = self.get(user_id, job_id)
        if job["status"] in _TERMINAL or job["acked_at"]:
            return job
        # 只置标志：执行线程会在下一个格式之间看到它并收尾。直接改状态会让
        # "文件还在写"和"任务已取消"同时成立。
        self.update(job_id, cancelled=1)
        return self.get(user_id, job_id)

    def retry(self, user_id: str, job_id: int) -> dict:
        job = self.get(user_id, job_id)
        if job["acked_at"]:
            raise ApiError(409, "convert_cleaned", "这个任务已经清理，不能重试")
        if job["status"] not in ("failed", "cancelled"):
            raise ApiError(409, "convert_not_retryable", "只有失败或已取消的任务可以重试")
        if not job["formats"]:
            raise ApiError(409, "convert_not_retryable", "任务没有记录输出格式，不能重试")
        self.update(job_id, status="queued", stage="", outputs_json="[]", done_count=0,
                    error_code=None, error_detail=None, cancelled=0, started_at=None,
                    finished_at=None, expires_at=None)
        return self.get(user_id, job_id)


# ---------------------------------------------------------------- 小工具

def _safe_stem(name: str) -> str:
    stem = Path((name or "").replace("\\", "/")).stem
    stem = _UNSAFE.sub("", stem).strip(" .")[:80]
    return stem or "转换结果"


def _sha256(path: Path) -> tuple[int, str]:
    digest = hashlib.sha256()
    size = 0
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            size += len(chunk)
            digest.update(chunk)
    return size, digest.hexdigest()


def _free_bytes(path: Path) -> int:
    probe = path
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    try:
        return shutil.disk_usage(probe).free
    except OSError:
        return 0


def _inside(job_dir: Path, name: str) -> Path:
    """只允许任务目录下的普通文件名（库被改坏也不会越界）。"""
    if not _NAME.match(name or ""):
        raise ApiError(500, "convert_path_invalid", "任务文件记录异常")
    path = (job_dir / name).resolve()
    if job_dir.resolve() not in path.parents:
        raise ApiError(500, "convert_path_invalid", "任务文件记录异常")
    return path


def _output_path(job_dir: Path, output: dict) -> Path:
    return _inside(job_dir, str(output.get("file") or ""))


# ---------------------------------------------------------------- 挂载

def register(app, guard, engine, clock, *, settings):
    """挂载格式转换路由；返回带 ``sweep`` 的服务对象（启动与周期清理共用）。"""
    store = ConvertStore(engine, clock)
    root = Path(settings.cache_dir) / "format-convert"
    ttl_seconds = int(settings.cache_ttl_seconds)
    conversion_slot = asyncio.Semaphore(1)
    mutations = threading.RLock()

    def _job_dir(job_id: int) -> Path:
        return root / f"job-{job_id}"

    # ------------------------------------------------------------ 后台执行

    def _fail(job_id: int, code: str, detail: str) -> None:
        # 失败不删文件：源文件与已经产出的部分都留到 TTL，用户可以先重试。
        store.update(job_id, status="failed", stage="", error_code=code, error_detail=detail,
                     finished_at=int(clock()), expires_at=int(clock()) + ttl_seconds)

    def _run_job(job_id: int) -> None:
        job = store.get_any(job_id)
        if job["cancelled"]:
            store.update(job_id, status="cancelled", stage="", finished_at=int(clock()),
                         expires_at=int(clock()) + ttl_seconds)
            return
        store.update(job_id, status="running", started_at=int(clock()), stage="convert")
        job_dir = _job_dir(job_id)
        outputs: list[dict] = []
        total = 0
        deadline = time.monotonic() + fc.CONVERT_TIMEOUT if len(job["sources"]) > 1 else None
        try:
            for source in job["sources"]:
                src = _inside(job_dir, source["file"])
                if not src.is_file():
                    raise fc.ConvertError("source_missing", "源文件已经清理，请重新上传", 410)
                for fmt in job["formats"]:
                    if store.is_cancelled(job_id):
                        raise fc.ConvertError("cancelled", "已取消", 409)
                    out_id = len(outputs) + 1
                    ext = fc.output_ext(fmt)
                    dest = job_dir / f"out-{out_id}.{ext}"
                    free = _free_bytes(root) - 64 * 1024**2
                    limit = min(fc.MAX_OUTPUT_BYTES, fc.MAX_TOTAL_OUTPUT_BYTES - total, free)
                    if limit <= 0:
                        raise fc.ConvertError("insufficient_storage", "服务器缓存空间不足或已达输出总上限", 507)
                    timeout = deadline - time.monotonic() if deadline is not None else fc.CONVERT_TIMEOUT
                    if timeout <= 0:
                        raise fc.ConvertError("convert_timeout", "整批转换超时，请减少文件或目标格式", 504)
                    fc.convert(src, dest, fmt, cancelled=lambda: store.is_cancelled(job_id),
                               timeout=timeout, max_bytes=limit)
                    size, digest = _sha256(dest)
                    total += size
                    if size > limit:
                        raise fc.ConvertError("output_too_large", "转换结果超过本次任务的缓存上限", 413)
                    outputs.append({
                        "id": out_id, "source_id": source["id"], "format": fmt,
                        "media_type": "audio" if fmt in fc.AUDIO_OUTPUT_SET else "video",
                        "name": f"{_safe_stem(source['name'])}（{fmt}）.{ext}",
                        "file": dest.name, "bytes": size, "sha256": digest,
                    })
                    store.update(job_id, done_count=out_id, stage="convert")
            now = int(clock())
            store.update(job_id, status="done", stage="",
                         outputs_json=json.dumps(outputs, ensure_ascii=False),
                         finished_at=now, expires_at=now + ttl_seconds)
        except fc.ConvertError as exc:
            if exc.code == "cancelled":
                store.update(job_id, status="cancelled", stage="", error_code=None,
                             error_detail=None, finished_at=int(clock()),
                             expires_at=int(clock()) + ttl_seconds)
            else:
                _fail(job_id, exc.code, exc.detail)
        except Exception:
            log.exception("Format conversion job %d failed", job_id)
            _fail(job_id, "convert_failed", "转换失败，请稍后重试")

    async def _process_job(job_id: int) -> None:
        async with conversion_slot:
            await run_in_threadpool(_run_job, job_id)

    # ------------------------------------------------------------ 清理

    def _remove(job_id: int) -> None:
        try:
            shutil.rmtree(_job_dir(job_id))
        except FileNotFoundError:
            pass

    def sweep(*, startup: bool = False) -> dict:
        """清理过期文件。重启时保留中断任务的源文件以便重试。"""
        now = int(clock())
        interrupted = expired = 0
        with engine.begin() as c:
            if startup:
                rows = c.execute(text(
                    "SELECT id FROM convert_jobs WHERE status IN ('queued','running')")).fetchall()
            else:
                rows = []
        for (job_id,) in rows:
            store.update(int(job_id), status="failed", stage="", error_code="server_restarted",
                         error_detail="服务器重启，这次转换已中断，请点重试",
                         finished_at=now, expires_at=now + ttl_seconds)
            interrupted += 1
        with engine.begin() as c:
            rows = c.execute(text(
                "SELECT id FROM convert_jobs WHERE status IN ('done','failed','cancelled')"
                " AND acked_at IS NULL AND expires_at IS NOT NULL AND expires_at<=:n"),
                {"n": now}).fetchall()
        for (job_id,) in rows:
            with mutations:
                job = store.get_any(int(job_id))
                if job["acked_at"] is not None or not job["expires_at"] or job["expires_at"] > now:
                    continue
                _remove(int(job_id))
                store.update(int(job_id), status="expired", stage="")
            expired += 1
        # 上传中途崩溃留下的 tmp-* 目录（没有任务行指向它）
        try:
            for child in root.iterdir():
                if child.is_dir() and child.name.startswith("tmp-"):
                    if now - int(child.stat().st_mtime) > ttl_seconds:
                        shutil.rmtree(child, ignore_errors=True)
        except OSError:
            pass
        return {"interrupted": interrupted, "expired": expired}

    def _ensure_bundle(job: dict) -> tuple[Path, int, str]:
        job_dir = _job_dir(job["id"])
        bundle = job_dir / "bundle.zip"
        expected = (job_dir / "bundle.sha256")
        if bundle.is_file() and expected.is_file():
            size, digest = _sha256(bundle)
            if expected.read_text(encoding="utf-8").strip() == digest:
                return bundle, size, digest
        tmp = job_dir / f".bundle-{uuid.uuid4().hex}.zip"
        try:
            if _free_bytes(root) < sum(int(o["bytes"]) for o in job["outputs"]) + 64 * 1024**2:
                raise ApiError(507, "insufficient_storage", "服务器缓存空间不足，无法打包")
            with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as zf:
                for output in job["outputs"]:
                    path = _output_path(job_dir, output)
                    if not path.is_file():
                        raise ApiError(410, "convert_file_missing", "有产物已经不在服务器上")
                    zf.write(path, arcname=output["name"])
            size, digest = _sha256(tmp)
            tmp.replace(bundle)
            expected.write_text(digest, encoding="utf-8")
            return bundle, size, digest
        finally:
            tmp.unlink(missing_ok=True)

    def _clean_after_ack(job: dict) -> None:
        try:
            _remove(job["id"])
        except OSError:
            log.exception("Could not remove files for conversion job %d", job["id"])
            raise ApiError(503, "convert_cleanup_failed", "服务器清理暂未完成，请重试确认") from None
        store.update(job["id"], acked_at=int(clock()))

    # ------------------------------------------------------------ 路由

    @app.get("/v2/convert/capabilities")
    def capabilities(ctx: AuthCtx = Depends(guard)):
        return {
            "inputs": {"audio": list(fc.AUDIO_INPUTS), "video": list(fc.VIDEO_INPUTS)},
            "outputs": {"audio": list(fc.AUDIO_OUTPUTS), "video": list(fc.VIDEO_OUTPUTS)},
            "limits": {
                "max_input_bytes": fc.MAX_INPUT_BYTES,
                "max_sources": _MAX_SOURCES,
                "max_output_bytes": fc.MAX_OUTPUT_BYTES,
                "max_total_output_bytes": fc.MAX_TOTAL_OUTPUT_BYTES,
                "max_duration_seconds": fc.MAX_DURATION_SECONDS,
                "max_formats": fc.MAX_FORMATS,
                "max_active_jobs": _USER_ACTIVE_LIMIT,
                "concurrency": 1,
                "timeout_seconds": int(fc.CONVERT_TIMEOUT),
            },
            # UI 不写死天数：保留时长直接来自服务端现有的 cache_ttl_seconds。
            "ttl_seconds": ttl_seconds,
        }

    @app.get("/v2/convert")
    def list_convert(limit: int = Query(20, ge=1, le=50), ctx: AuthCtx = Depends(guard)):
        return {"items": [ConvertJobOut(**_public(j)) for j in store.list(ctx.user_id, limit)]}

    @app.post("/v2/convert", response_model=ConvertJobOut, status_code=202)
    async def create_convert(background: BackgroundTasks, files: list[UploadFile] | None = File(None),
                             file: UploadFile | None = File(None),
                             formats: str = Form(""), ctx: AuthCtx = Depends(guard)):
        if store.active_count(ctx.user_id) >= _USER_ACTIVE_LIMIT:
            raise ApiError(429, "too_many_convert_jobs",
                           f"同时最多 {_USER_ACTIVE_LIMIT} 个转换任务，请等前面的完成或取消")
        if store.active_count() >= _GLOBAL_ACTIVE_LIMIT:
            raise ApiError(429, "convert_queue_full", "服务器转换队列满了，请稍后再试")

        uploads = [*(files or []), *([file] if file is not None else [])]
        if not uploads or len(uploads) > _MAX_SOURCES:
            raise ApiError(400, "invalid_file_count", f"请选择 1 至 {_MAX_SOURCES} 个源文件")
        if sum(upload.size or 0 for upload in uploads) > fc.MAX_INPUT_BYTES:
            raise ApiError(413, "input_too_large", "单次上传的文件总大小超过 500 MB")
        root.mkdir(parents=True, exist_ok=True)
        tmpdir = root / f"tmp-{uuid.uuid4().hex}"
        tmpdir.mkdir()
        moved = False
        sources: list[dict] = []
        size = 0
        try:
            for source_id, upload in enumerate(uploads, 1):
                name = Path((upload.filename or "").replace(chr(92), "/")).name
                ext = fc.ext_of(name)
                if ext not in fc.SUPPORTED_INPUTS:
                    raise ApiError(400, "unsupported_input", f"不支持源文件「{name}」的类型")
                src = tmpdir / (f"source.{ext}" if len(uploads) == 1 else f"source-{source_id}.{ext}")
                source_size = 0
                with src.open("wb") as out:
                    while chunk := await upload.read(1024 * 1024):
                        size += len(chunk)
                        source_size += len(chunk)
                        if size > fc.MAX_INPUT_BYTES:
                            raise ApiError(413, "input_too_large", "单次上传的文件总大小超过 500 MB")
                        out.write(chunk)
                if not source_size:
                    raise ApiError(400, "empty_file", f"源文件「{name}」是空的")
                try:
                    info = await run_in_threadpool(fc.probe, src)
                except fc.ConvertError as exc:
                    raise ApiError(exc.status, exc.code, f"「{name}」：{exc.detail}") from None
                if info["duration"] > fc.MAX_DURATION_SECONDS:
                    raise ApiError(413, "input_too_long",
                                   f"源文件「{name}」时长超过 {fc.MAX_DURATION_SECONDS // 3600} 小时")
                sources.append({
                    "id": source_id, "name": name, "file": src.name, "ext": ext,
                    "media_type": info["media_type"], "duration": info["duration"], "bytes": source_size,
                })
            kinds = {source["media_type"] for source in sources}
            common_type = "audio" if "audio" in kinds else "video"
            try:
                picked = fc.normalize_formats(formats, common_type)
                estimate = sum(fc.estimate_output_bytes(picked, source["duration"]) for source in sources)
            except fc.ConvertError as exc:
                raise ApiError(exc.status, exc.code, exc.detail) from None
            if estimate > fc.MAX_TOTAL_OUTPUT_BYTES:
                raise ApiError(413, "output_too_large", "预计批量输出超过缓存上限，请减少文件或目标格式")
            if _free_bytes(root) < estimate + 64 * 1024**2:
                raise ApiError(507, "insufficient_storage", "服务器暂存空间不足，请稍后再试")

            with mutations:
                if store.active_count(ctx.user_id) >= _USER_ACTIVE_LIMIT or store.active_count() >= _GLOBAL_ACTIVE_LIMIT:
                    raise ApiError(429, "convert_queue_full", "转换队列已满，请稍后重试")
                first = sources[0]
                job = store.create(ctx.user_id, source_name=first["name"], input_ext=first["ext"],
                                   media_type=common_type if len(kinds) == 1 else "mixed", nbytes=size,
                                   duration=sum(source["duration"] for source in sources), formats=picked,
                                   ttl_seconds=ttl_seconds, sources=sources)
                try:
                    tmpdir.replace(_job_dir(job["id"]))
                except OSError:
                    _fail(job["id"], "upload_storage_failed", "保存上传文件失败，请重新上传")
                    raise ApiError(503, "upload_storage_failed", "保存上传文件失败，请重新上传") from None
                moved = True
        finally:
            if not moved:
                shutil.rmtree(tmpdir, ignore_errors=True)

        background.add_task(_process_job, job["id"])
        return ConvertJobOut(**_public(store.get(ctx.user_id, job["id"])))

    @app.get("/v2/convert/{job_id}", response_model=ConvertJobOut)
    def get_convert(job_id: int, ctx: AuthCtx = Depends(guard)):
        return ConvertJobOut(**_public(store.get(ctx.user_id, job_id)))

    @app.post("/v2/convert/{job_id}/cancel")
    def cancel_convert(job_id: int, ctx: AuthCtx = Depends(guard)):
        return {"ok": True, "job": ConvertJobOut(**_public(store.cancel(ctx.user_id, job_id)))}

    @app.post("/v2/convert/{job_id}/retry", response_model=ConvertJobOut, status_code=202)
    def retry_convert(job_id: int, background: BackgroundTasks, ctx: AuthCtx = Depends(guard)):
        with mutations:
            job = store.get(ctx.user_id, job_id)
            if job["status"] not in ("failed", "cancelled") or (
                job["expires_at"] is not None and job["expires_at"] <= int(clock())
            ):
                raise ApiError(409, "convert_not_retryable", "只有缓存尚未到期的失败或取消任务可以重试")
            if store.active_count(ctx.user_id) >= _USER_ACTIVE_LIMIT or store.active_count() >= _GLOBAL_ACTIVE_LIMIT:
                raise ApiError(429, "convert_queue_full", "转换队列已满，请稍后重试")
            for child in _job_dir(job_id).glob("out-*"):
                child.unlink(missing_ok=True)
            job = store.retry(ctx.user_id, job_id)
        background.add_task(_process_job, job_id)
        return ConvertJobOut(**_public(job))

    def _require_downloadable(job: dict) -> None:
        if job["acked_at"] is not None or job["status"] == "expired":
            raise ApiError(410, "convert_cleaned", "这个任务的文件已清理")
        if job["expires_at"] is not None and job["expires_at"] <= int(clock()):
            raise ApiError(410, "convert_expired", "这个任务的文件已到期")
        if job["status"] != "done":
            raise ApiError(409, "convert_not_ready", "转换还没完成，暂时不能下载")

    def _artifact(job: dict, output_id: int) -> tuple[Path, dict]:
        _require_downloadable(job)
        for output in job["outputs"]:
            if int(output.get("id", 0)) == output_id:
                path = _output_path(_job_dir(job["id"]), output)
                if not path.is_file():
                    raise ApiError(410, "convert_file_missing", "这个产物已经不在服务器上")
                return path, output
        raise ApiError(404, "convert_output_not_found", "没有这个输出文件")

    @app.get("/v2/convert/{job_id}/outputs/{output_id}")
    def download_output(job_id: int, output_id: int, ctx: AuthCtx = Depends(guard)):
        job = store.get(ctx.user_id, job_id)
        path, output = _artifact(job, output_id)
        return FileResponse(path, media_type="application/octet-stream", filename=output["name"],
                            headers={"X-GetMedia-SHA256": output["sha256"], "Cache-Control": "private, no-store"})

    @app.get("/v2/convert/{job_id}/bundle")
    def download_bundle(job_id: int, ctx: AuthCtx = Depends(guard)):
        with mutations:
            job = store.get(ctx.user_id, job_id)
            _require_downloadable(job)
            try:
                path, _size, digest = _ensure_bundle(job)
            except OSError:
                raise ApiError(500, "bundle_failed", "打包失败，请稍后重试") from None
        name = f"{_safe_stem(job['source_name'])}-转换结果.zip"
        return FileResponse(path, media_type="application/zip", filename=name,
                            headers={"X-GetMedia-SHA256": digest, "Cache-Control": "private, no-store"})

    def _receipt(job: dict, size: int, digest: str) -> str:
        message = json.dumps(["convert-download-v1", job["user_id"], job["id"], size, digest],
                             separators=(",", ":")).encode()
        return hmac.digest(settings.secret_key, message, "sha256").hex()

    @app.post("/v2/convert/{job_id}/download")
    def download_selection(job_id: int, body: DownloadSelection, ctx: AuthCtx = Depends(guard)):
        with mutations:
            job = store.get(ctx.user_id, job_id)
            _require_downloadable(job)
            available = {
                f"{kind}:{item['id']}": item
                for kind, files in (("s", job["sources"]), ("o", job["outputs"]))
                for item in files
            }
            if len(set(body.files)) != len(body.files) or any(key not in available for key in body.files):
                raise ApiError(400, "invalid_selection", "下载选择包含重复或不存在的文件")
            job_dir = _job_dir(job_id)
            selected = []
            names: set[str] = set()
            for key in body.files:
                item = available[key]
                path = _inside(job_dir, item["file"])
                if not path.is_file():
                    raise ApiError(410, "convert_file_missing", "选中的文件已经不在服务器上")
                stem = _safe_stem(item["name"])
                filename = stem + path.suffix
                index = 2
                while filename.casefold() in names:
                    filename = f"{stem} ({index}){path.suffix}"
                    index += 1
                names.add(filename.casefold())
                selected.append((path, filename))

            if len(selected) == 1:
                path, name = selected[0]
                content_type = "application/octet-stream"
                try:
                    size, digest = _sha256(path)
                    stream = path.open("rb")
                except OSError:
                    raise ApiError(503, "convert_download_failed", "无法读取文件，请稍后重试") from None
            else:
                name, content_type = f"转换任务-{job_id}.zip", "application/zip"
                path = job_dir / f".download-{uuid.uuid4().hex}.zip"
                try:
                    if _free_bytes(root) < sum(file.stat().st_size for file, _ in selected) + 64 * 1024**2:
                        raise ApiError(507, "insufficient_storage", "服务器缓存空间不足，无法打包")
                    with zipfile.ZipFile(path, "x", compression=zipfile.ZIP_STORED, allowZip64=True) as bundle:
                        for file, filename in selected:
                            bundle.write(file, arcname=filename)
                    size, digest = _sha256(path)
                    stream = path.open("rb")
                except OSError:
                    raise ApiError(503, "convert_download_failed", "打包失败，请稍后重试") from None
                finally:
                    # Linux 已打开的文件可在解除链接后继续发送，下载结束即释放磁盘空间。
                    path.unlink(missing_ok=True)

        async def chunks():
            with stream:
                while block := await run_in_threadpool(stream.read, 1024 * 1024):
                    yield block

        return StreamingResponse(chunks(), media_type=content_type, background=BackgroundTask(stream.close),
                                 headers={
                                     "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name, safe='')}",
                                     "Content-Length": str(size),
                                     "Cache-Control": "private, no-store",
                                     "X-GetMedia-SHA256": digest,
                                     "X-GetMedia-Download-Receipt": _receipt(job, size, digest),
                                 })

    @app.post("/v2/convert/{job_id}/ack")
    def ack_convert(job_id: int, body: AckBody, ctx: AuthCtx = Depends(guard)):
        """确认浏览器已经完整保存；校验大小与 SHA-256 一致才删任务目录。"""
        with mutations:
            return _ack(ctx.user_id, job_id, body)

    def _ack(user_id: str, job_id: int, body: AckBody):
        job = store.get(user_id, job_id)
        if job["acked_at"]:
            return {"ok": True, "already": True}
        _require_downloadable(job)
        job_dir = _job_dir(job_id)
        if body.kind == "selection":
            if not body.receipt or not re.fullmatch(r"[0-9a-f]{64}", body.sha256) or not hmac.compare_digest(
                body.receipt.encode(), _receipt(job, body.size, body.sha256).encode()
            ):
                raise ApiError(409, "checksum_mismatch", "下载凭据或校验值不匹配，服务器已保留文件")
            size, digest = body.size, body.sha256
        elif body.kind == "bundle":
            try:
                path, size, digest = _ensure_bundle(job)
            except ApiError:
                raise
            except OSError:
                raise ApiError(500, "bundle_failed", "打包失败，请稍后重试") from None
        else:
            if body.output_id is None:
                raise ApiError(400, "missing_output", "要指定确认的是哪一个输出文件")
            path, _output = _artifact(job, body.output_id)
            size, digest = _sha256(path)
        if body.size != size or body.sha256.lower() != digest.lower():
            raise ApiError(409, "checksum_mismatch",
                           "保存的大小或 SHA-256 对不上，服务器文件已保留，请重新下载")
        _clean_after_ack(job)
        return {"ok": True, "deleted": True, "size": size, "sha256": digest}

    # 启动时把上次中断的任务标为可重试，避免界面永远停在转换中。
    sweep(startup=True)

    class ConvertService:
        pass

    ConvertService.sweep = staticmethod(sweep)
    return ConvertService()
