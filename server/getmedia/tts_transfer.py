"""Shared admission and temporary-file handling for TTS transfers."""
from __future__ import annotations

from contextlib import asynccontextmanager
import fcntl
import hashlib
import os
from pathlib import Path
import tempfile

from fastapi import Request
from sqlalchemy import text

from .tts import TtsError, TtsService


@asynccontextmanager
async def stage_body(service: TtsService, request: Request, *, declared_size: int | None = None):
    """Serialize incoming disk writes across the browser and worker processes."""
    service.prepare()
    maximum = service.s.tts_max_file_bytes
    try:
        content_length = int(request.headers.get("content-length", "-1"))
    except ValueError:
        raise TtsError(400, "invalid_size", "Content-Length 不合法") from None
    if max(content_length, declared_size or 0) > maximum:
        raise TtsError(413, "file_too_large", "文件超过单个上限")
    with (service.root / "transfer.lock").open("ab") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise TtsError(409, "staging_busy", "暂存正在接收另一项传输，请稍后重试") from None
        with service.engine.begin() as conn:
            used = conn.execute(text(
                "SELECT COALESCE(SUM(size),0) FROM tts_files WHERE staged=1"
            )).scalar_one()
        partials = sum(part.stat().st_size for part in service.staging.glob("incoming-*.part"))
        available = service.s.tts_staging_limit_bytes - used - partials
        if max(content_length, declared_size or 0) > available:
            raise TtsError(507, "staging_full", "服务器暂存空间不足，既有文件仍保留")
        fd, name = tempfile.mkstemp(prefix="incoming-", suffix=".part", dir=service.staging)
        path = Path(name)
        size = 0
        digest = hashlib.sha256()
        try:
            with os.fdopen(fd, "wb") as output:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > maximum:
                        raise TtsError(413, "file_too_large", "文件超过单个上限")
                    if size > available:
                        raise TtsError(507, "staging_full", "服务器暂存空间不足，既有文件仍保留")
                    if declared_size is not None and size > declared_size:
                        raise TtsError(409, "hash_mismatch", "文件长度与声明不一致")
                    output.write(chunk)
                    digest.update(chunk)
            if not size:
                raise TtsError(400, "empty_upload", "上传内容为空")
            if declared_size is not None and size != declared_size:
                raise TtsError(409, "hash_mismatch", "文件长度与声明不一致")
            yield path, size, digest.hexdigest()
        finally:
            path.unlink(missing_ok=True)
