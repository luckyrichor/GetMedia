"""网页端裁剪（trim）的 HTTP 层与任务执行（schema v25）。

为什么裁剪在服务端做：浏览器里剪 1 GB 视频只有 ffmpeg.wasm（core 约 30 MB、首次加载
十几秒、内存顶到 GB 级）或自己写 WebCodecs 封装两条路，都比服务端差；而服务端
ffmpeg 6.1 已在、``ensure_room`` 配额、异步任务 + 前端轮询这套模式都是现成的。

三条硬规则（都是用户明确要求的）：

1. **段是"保留"的**：``segments`` 是留下来拼成新文件的那几段，不是要删的。
2. **"仅元数据"的条目只能另存**：服务器上没有文件时，裁剪前要按 ``source_url``
   现解析、把原件下到**临时目录**——它既不是 cache 也不是 archive，不进配额账本，
   任务结束就删。既然没有"服务器那份"可以覆盖，覆盖模式对它就没有意义（提交时 409）。
3. **覆盖只改服务器这份**：手机端的 ``archiveState`` 变 DONE 后不再重传，所以覆盖后
   手机本地还是旧内容。这条写在界面上，不在这里偷偷处理。

任务表 ``trim_jobs`` 只记"谁、剪什么、怎么剪、结果如何"；文件本身仍走
``MediaStore`` 的配额与原子写盘，不另起一套存储。
"""
from __future__ import annotations

import hashlib
import json
import logging
import shutil
import threading
import uuid
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Request, BackgroundTasks, Depends, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from . import creator_formats as cf
from . import trim as ff
from .errors import ApiError
from .extractor import ResolveError, iter_source
from .media import MediaError, MediaStore
from .service import AuthCtx

log = logging.getLogger("getmedia.trim_api")

# ffmpeg 并发上限：一台 2 核机器同时跑 4 个重编码会把 API 拖到无响应。
# 单进程（uvicorn --workers 1），所以进程内信号量就够，不需要跨进程锁。
_SEM = threading.BoundedSemaphore(2)
# 派生数据（波形 / 雪碧图）缓存在这个子目录下，键里带文件大小与 mtime，文件一变自然失效
_DERIVED = "derived"
# 波形桶数上限：再多浏览器画不动，再少看不清形状
_BUCKETS_MAX = 4000

# 裁剪能产出的格式。音频只给音频格式；视频同时给音频——"剪一段顺便抽条音轨"
# 是最常见的用法，批量提取本来就是这么存的。`source` = 不转换，沿用切出来的容器。
_AUDIO_OUT = ("m4a", "mp3", "flac", "wav")
_VIDEO_OUT = ("mp4", "mkv", "webm")
# 一次最多产出几份：再多就是拿 ffmpeg 当转码农场了，不是剪辑
_MAX_FORMATS = 6


# ---------------------------------------------------------------- 请求 / 响应

class TrackSource(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["track"]
    track_id: int = Field(gt=0)


class CreatorSource(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["creator"]
    job_id: int = Field(gt=0)
    video_id: str = Field(min_length=1, max_length=128)
    # 批量条目可能存了多个格式（mp4 / m4a …），剪哪一份由前端指定；不传就用主格式
    format: str | None = Field(default=None, max_length=8)


Source = Annotated[TrackSource | CreatorSource, Field(discriminator="kind")]


class TrimBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: Source
    segments: list[list[float]] = Field(min_length=1, max_length=ff.MAX_SEGMENTS)
    precise: bool = False
    mode: Literal["copy", "overwrite"] = "copy"
    title: str = Field(default="", max_length=200)
    # 产出格式，可多选（视频可以同时要 mp4 和 mp3）。空 = 不转换，沿用切出来的容器。
    formats: list[str] = Field(default_factory=list, max_length=_MAX_FORMATS)
    expected_seq: int | None = Field(None, gt=0)
    expected_file_revision: str | None = Field(None, pattern=r"^[a-f0-9]{64}$")


class TrimResult(BaseModel):
    track_id: int | None = None
    format: str = ""
    media_type: str = ""
    bytes: int = 0


class TrimOut(BaseModel):
    id: int
    status: str
    stage: str = ""
    mode: str
    media_type: str
    title: str
    bytes: int = 0
    duration_sec: float | None = None
    result_track_id: int | None = None
    results: list[TrimResult] = Field(default_factory=list)
    recovery_available: bool = False
    error_code: str | None = None
    error_detail: str | None = None
    created_at: int
    started_at: int | None = None
    finished_at: int | None = None


_COLS = ("id, user_id, source_kind, source_ref, media_type, segments_json, precise, mode, title,"
         " status, stage, bytes, duration_sec, result_track_id, results_json, error_code,"
         " error_detail, cancelled, created_at, started_at, finished_at")


def _row_to_dict(row) -> dict:
    m = row._mapping
    return {
        "id": m["id"],
        "source_kind": m["source_kind"],
        "source_ref": m["source_ref"],
        "media_type": m["media_type"],
        "segments": ff.loads(m["segments_json"]),
        "precise": bool(m["precise"]),
        "mode": m["mode"],
        "title": m["title"],
        "status": m["status"],
        "stage": m["stage"] or "",
        "bytes": int(m["bytes"] or 0),
        "duration_sec": m["duration_sec"],
        "result_track_id": m["result_track_id"],
        "results": json.loads(m["results_json"]) if m["results_json"] else [],
        "error_code": m["error_code"],
        "error_detail": m["error_detail"],
        "cancelled": bool(m["cancelled"]),
        "created_at": m["created_at"],
        "started_at": m["started_at"],
        "finished_at": m["finished_at"],
    }


class TrimStore:
    """``trim_jobs`` 的读写。刻意不塞进 ``MediaStore``：那张表跟曲库无关。"""

    def __init__(self, engine, clock):
        self.engine, self.now = engine, clock

    def create(self, user_id: str, *, source_kind: str, source_ref: str, media_type: str,
               segments, precise: bool, mode: str, title: str) -> dict:
        now = int(self.now())
        with self.engine.begin() as c:
            c.execute(text(
                "INSERT INTO trim_jobs(user_id, source_kind, source_ref, media_type, segments_json,"
                " precise, mode, title, status, created_at)"
                " VALUES(:u,:k,:r,:mt,:seg,:p,:m,:t,'queued',:n)"),
                {"u": user_id, "k": source_kind, "r": source_ref, "mt": media_type,
                 "seg": ff.dumps(segments), "p": 1 if precise else 0, "m": mode,
                 "t": title, "n": now})
            job_id = int(c.execute(text("SELECT last_insert_rowid()")).scalar_one())
            row = c.execute(text(f"SELECT {_COLS} FROM trim_jobs WHERE id=:i"), {"i": job_id}).first()
        return _row_to_dict(row)

    def get(self, user_id: str, job_id: int) -> dict:
        with self.engine.begin() as c:
            row = c.execute(text(f"SELECT {_COLS} FROM trim_jobs WHERE id=:i AND user_id=:u"),
                            {"i": job_id, "u": user_id}).first()
        if row is None:
            raise ApiError(404, "trim_not_found", "没有这个裁剪任务")
        return _row_to_dict(row)

    def get_any(self, job_id: int) -> dict:
        """后台任务用：不按账号过滤（任务自己就是按账号建的，执行时只认 id）。"""
        with self.engine.begin() as c:
            row = c.execute(text(f"SELECT {_COLS} FROM trim_jobs WHERE id=:i"), {"i": job_id}).first()
        if row is None:
            raise ApiError(404, "trim_not_found", "没有这个裁剪任务")
        return _row_to_dict(row)

    def list(self, user_id: str, limit: int) -> list[dict]:
        with self.engine.begin() as c:
            rows = c.execute(text(f"SELECT {_COLS} FROM trim_jobs WHERE user_id=:u"
                                  " ORDER BY id DESC LIMIT :n"), {"u": user_id, "n": limit}).fetchall()
        return [_row_to_dict(r) for r in rows]

    def update(self, job_id: int, **fields) -> None:
        if not fields:
            return
        sets = ", ".join(f"{k}=:{k}" for k in fields)
        with self.engine.begin() as c:
            c.execute(text(f"UPDATE trim_jobs SET {sets} WHERE id=:i"), {**fields, "i": job_id})

    def cancel(self, user_id: str, job_id: int) -> dict:
        job = self.get(user_id, job_id)
        if job["status"] in ("done", "failed", "cancelled"):
            return job
        # 只置标志，不在这里改状态：执行线程会在段与段之间看到它并收尾，
        # 直接改状态会让"文件还在写"和"任务已取消"同时成立。
        self.update(job_id, cancelled=1)
        return self.get(user_id, job_id)

    def is_cancelled(self, job_id: int) -> bool:
        with self.engine.begin() as c:
            value = c.execute(text("SELECT cancelled FROM trim_jobs WHERE id=:i"),
                              {"i": job_id}).scalar_one_or_none()
        return bool(value)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _derived_key(path: Path, tag: str) -> str:
    """派生数据的缓存键：文件名 + 大小 + mtime。文件被覆盖（裁剪/重下）后自动失效。"""
    try:
        st = path.stat()
        return f"{tag}-{st.st_size}-{st.st_mtime_ns}"
    except OSError:
        return f"{tag}-missing"


def register(app, guard, engine, clock, *, store: MediaStore, items=None, resolver=None):
    """挂载裁剪相关路由；返回 ``TrimStore``（测试里直接读任务行用）。"""
    ts = TrimStore(engine, clock)
    settings = store.s
    derived_root = Path(getattr(settings, "derived_dir", None) or (settings.data_dir / _DERIVED))
    tmp_root = Path(settings.cache_dir) / "trim-tmp"
    recovery_root = Path(settings.cache_dir) / "trim-recovery"
    recovery_lock = threading.RLock()

    def recovery_dir(user_id: str, job_id: int) -> Path:
        return recovery_root / user_id / str(job_id)

    def public_job(user_id: str, job: dict) -> TrimOut:
        directory = recovery_dir(user_id, job["id"])
        available = (
            job["error_code"] == "track_version_conflict"
            and int(clock()) < (job["finished_at"] or 0) + 7 * 86400
            and (directory / "files.json").is_file()
        )
        return TrimOut(**job, recovery_available=available)

    def retain_conflict(user_id: str, job_id: int, outputs: list[dict], duration: float) -> bool:
        with recovery_lock:
            target = recovery_dir(user_id, job_id)
            try:
                size = sum(out["path"].stat().st_size for out in outputs)
                store.replacement_room("cache", size)
                target.mkdir(parents=True, exist_ok=False, mode=0o700)
                staged = []
                for index, out in enumerate(outputs):
                    name = f"{index}.{out['ext']}"
                    shutil.move(str(out["path"]), str(target / name))
                    staged.append({**out, "path": name})
                (target / "files.json").write_text(json.dumps(
                    {"items": staged, "duration": duration, "expires": int(clock()) + 7 * 86400}
                ), encoding="utf-8")
                return True
            except (OSError, MediaError):
                shutil.rmtree(target, ignore_errors=True)
                return False

    # ------------------------------------------------------------ 来源解析

    def _track_source(user_id: str, source: TrackSource) -> dict:
        try:
            track = store.get(user_id, source.track_id)
        except MediaError as exc:
            raise ApiError(exc.status, exc.code, exc.detail) from None
        tf = store.file_for(user_id, source.track_id)
        return {"track": track, "file": tf.path if tf else None,
                "media_type": track["media_type"], "title": track["title"],
                "duration": track["duration_sec"], "storage": track["storage"]}

    def _creator_source(user_id: str, source: CreatorSource) -> dict:
        if items is None:
            raise ApiError(503, "trim_unavailable", "批量任务不可用")
        try:
            job = items.get(user_id, source.job_id)
            item = items.item(user_id, source.job_id, source.video_id)
        except Exception as exc:  # noqa: BLE001 - JobError 带 status/code，统一翻译
            status = getattr(exc, "status", 404)
            raise ApiError(status, getattr(exc, "code", "item_not_found"),
                           getattr(exc, "detail", "任务里没有这条作品")) from None
        files = item.get("files") or {}
        fmt = _pick_format(files, source.format, job)
        meta = files.get(fmt) if fmt else None
        path = None
        if meta and meta.get("path"):
            candidate = store.dir_for(job["storage"]) / meta["path"]
            if candidate.is_file():
                path = candidate
        return {"job": job, "item": item, "format": fmt, "file": path,
                "media_type": job.get("media_type") or "video",
                "title": item.get("title") or "", "duration": item.get("duration_sec"),
                "storage": job["storage"]}

    def _resolve_source(user_id: str, source) -> dict:
        if isinstance(source, TrackSource):
            return _track_source(user_id, source)
        return _creator_source(user_id, source)

    def _pick_format(files: dict, requested: str | None, job: dict) -> str | None:
        if not files:
            return None
        if requested and requested in files:
            return requested
        for candidate in (job.get("formats") or []):
            if candidate in files:
                return candidate
        return next(iter(files))

    def _materialize(user_id: str, source, info: dict, tmpdir: Path) -> tuple[Path, Path]:
        """确保拿到一个本地可读文件；返回（文件, 需要清理的临时目录）。

        服务器上已有文件就直接用；没有就现取一份到 ``tmpdir``（**不进配额账本**，
        任务结束由调用方删掉）。
        """
        if info["file"] is not None:
            return info["file"], tmpdir
        if isinstance(source, TrackSource):
            track = info["track"]
            if not track.get("source_url"):
                raise ApiError(409, "media_unavailable", "这条没有可用的来源地址，无法裁剪")
            if resolver is None:
                raise ApiError(503, "trim_unavailable", "媒体解析器不可用")
            try:
                media = resolver.resolve(track["source_url"], media_type=info["media_type"],
                                         user_id=user_id)
            except Exception as exc:  # noqa: BLE001 - 上游问题统一说人话
                raise ApiError(502, "media_upstream_failed", _upstream_hint(exc)) from None
            if not media.sources:
                raise ApiError(409, "media_unavailable", "平台没有返回可播放地址")
            ext = (media.ext or ("m4a" if info["media_type"] == "audio" else "mp4")).lstrip(".")
            path, size, _sha = store.write_atomic(tmpdir, f"src.{ext}",
                                                  iter_source(resolver, media.sources[0]))
            if size <= 0:
                raise ApiError(502, "download_failed", "取回的文件是空的，请稍后重试")
            return path, tmpdir
        # 批量条目：走批量服务自己的取流逻辑（含地址过期重扫的兜底）
        if items is None:
            raise ApiError(503, "trim_unavailable", "批量任务不可用")
        try:
            src, _ext = items.fetch_source_to(user_id, source.job_id, source.video_id, tmpdir)
        except Exception as exc:  # noqa: BLE001
            raise ApiError(409, "media_link_expired", _upstream_hint(exc)) from None
        return src, tmpdir

    def _upstream_hint(exc: Exception) -> str:
        detail = getattr(exc, "detail", None)
        if isinstance(exc, ResolveError):
            return detail or "取流失败，请稍后重试"
        return detail or "这条的地址可能已过期，请稍后重试"

    # ------------------------------------------------------------ 格式与产出

    def _out_media_type(fmt: str, source_type: str) -> str:
        if fmt in _AUDIO_OUT:
            return "audio"
        if fmt in _VIDEO_OUT:
            return "video"
        return source_type                      # source：跟着源文件走

    def _normalize_formats(raw: list[str], media_type: str) -> list[str]:
        """校验勾选的格式；空就是"不转换"。音频不给视频容器，视频两种都给。"""
        allowed = {"source", *_AUDIO_OUT}
        if media_type == "video":
            allowed |= set(_VIDEO_OUT)
        picked: list[str] = []
        for item in raw:
            fmt = (item or "").strip().lower()
            if not fmt:
                continue
            if fmt not in allowed:
                label = "音频" if media_type == "audio" else "视频"
                raise ApiError(400, "bad_format", f"{fmt.upper()} 不能作为{label}的输出格式")
            if fmt not in picked:
                picked.append(fmt)
        return (picked or ["source"])[:_MAX_FORMATS]

    def _produce_outputs(cut: Path, out_dir: Path, info: dict, formats: list[str]) -> list[dict]:
        """把切好的那一份按勾选的格式产成一到多份；同类型的那份排最前。

        ``ext`` 与切出来的容器一致时直接复用，不白跑一次 ffmpeg（``-c copy`` 也是要读写的）。
        """
        src_type = info["media_type"]
        cut_ext = (cut.suffix.lstrip(".") or ("m4a" if src_type == "audio" else "mp4")).lower()
        outs: list[dict] = []
        reused = False
        for fmt in formats:
            ext = cut_ext if fmt == "source" else (cf.FORMATS.get(fmt) or cut_ext)
            if ext == cut_ext:
                if not reused:
                    path, reused = cut, True
                else:
                    path = out_dir / f"{fmt}-{uuid.uuid4().hex[:8]}.{ext}"
                    shutil.copy2(cut, path)
            else:
                path = out_dir / f"{fmt}-{uuid.uuid4().hex[:8]}.{ext}"
                try:
                    cf.convert(cut, path, fmt)
                except cf.FormatError as exc:
                    raise ApiError(500, "format_failed", str(exc)) from None
            outs.append({"format": fmt, "path": path, "ext": ext,
                         "media_type": _out_media_type(fmt, src_type)})
        # 同类型排最前：覆盖时它就是"写回原条目"的那一份，另存时它拿不带后缀的名字
        outs.sort(key=lambda o: 0 if o["media_type"] == src_type else 1)
        return outs

    # ------------------------------------------------------------ 保存

    def _store_track(user_id: str, info: dict, out: dict, title: str,
                     duration: float, *, video_id: str | None = None) -> dict:
        """把一份产出落成一条新条目（archive）。"""
        size = out["path"].stat().st_size
        video_id = video_id or f"local-{int(clock() * 1000)}-{uuid.uuid4().hex[:8]}"
        try:
            track, _created = store.create_metadata(
                user_id, media_type=out["media_type"], platform="local", video_id=video_id,
                page=1, title=title[:200], duration_sec=duration)
        except MediaError as exc:
            raise ApiError(exc.status, exc.code, exc.detail) from None
        if track["has_file"]:
            return {"track_id": track["id"], "format": out["format"],
                    "media_type": out["media_type"], "bytes": track["bytes"]}
        store.ensure_room("archive", size)
        filename = f"{track['id']}-{uuid.uuid4().hex}.{out['ext']}"
        dest_dir = store.dir_for("archive")
        dest_dir.mkdir(parents=True, exist_ok=True)
        target = dest_dir / filename
        store.stage_edit_file(out["path"], target)
        try:
            store.attach_file(user_id, track["id"], storage="archive", filename=filename,
                              nbytes=size, sha256=_sha256(target), expected_seq=track["updated_seq"])
        except Exception:
            target.unlink(missing_ok=True)
            raise
        return {"track_id": track["id"], "format": out["format"],
                "media_type": out["media_type"], "bytes": size}

    def _save_copy(user_id: str, info: dict, outputs: list[dict], duration: float,
                   title: str, *, suffix_all: bool = False) -> list[dict]:
        """另存：每份产出各一条条目。多份时用「名称（mp3）」区分，第一份用原名。"""
        base = (title or "").strip() or f"{info['title']}（剪辑）"
        saved = []
        for index, out in enumerate(outputs):
            name = base if (index == 0 and not suffix_all) else f"{base}（{out['ext']}）"
            saved.append(_store_track(user_id, info, out, name, duration))
        return saved

    def _replace_track_file(user_id: str, info: dict, out: dict, title: str,
                            duration: float) -> dict:
        track = info["track"]
        size = out["path"].stat().st_size
        store.replace_track_file(
            user_id, track["id"], out["path"], storage="archive", extension=out["ext"],
            size=size, digest=_sha256(out["path"]), expected_seq=track["updated_seq"],
            duration_sec=duration, title=title.strip()[:200] or None,
        )
        return {"track_id": track["id"], "format": out["format"],
                "media_type": out["media_type"], "bytes": size}

    def _primary_output(outputs: list[dict], same_type: str,
                        src_ext: str) -> dict | None:
        """覆盖时选哪一份写回原条目。

        优先**和源文件同容器**的那份（覆盖不该顺手把条目换个格式：源是 mkv 就还是 mkv），
        没勾源容器才退回「第一个同类型」。
        """
        same = [o for o in outputs if o["media_type"] == same_type]
        if not same:
            return None
        if src_ext:
            for out in same:
                if out["ext"] == src_ext:
                    return out
        return same[0]

    def _save_overwrite_track(user_id: str, info: dict, outputs: list[dict], title: str,
                              duration: float) -> list[dict]:
        """覆盖曲库条目：同类型那份写回，其它格式（比如顺带要的 mp3）另存为新条目。"""
        src_ext = info["file"].suffix.lstrip(".").lower() if info["file"] else ""
        primary = _primary_output(outputs, info["track"]["media_type"], src_ext)
        if primary is None:
            raise ApiError(409, "no_matching_format",
                           "覆盖需要一个和原条目同类型的格式；只想要别的格式请用「另存为新文件」")
        saved = [_replace_track_file(user_id, info, primary, title, duration)]
        rest = [o for o in outputs if o is not primary]
        if rest:
            # 原名已经被覆盖的那条占用，多出来的都带后缀
            saved += _save_copy(user_id, info, rest, duration, title, suffix_all=True)
        return saved

    def _save_overwrite_creator(user_id: str, info: dict, outputs: list[dict], title: str,
                                duration: float) -> list[dict]:
        """覆盖批量条目：``files`` 本来就按格式存多份，勾了几个就写几个进去。"""
        item, job, fmt = info["item"], info["job"], info["format"]
        if info["file"] is None or not fmt:
            raise ApiError(409, "overwrite_needs_file", "这条在服务器上没有文件，只能另存为新文件")
        if items is None:
            raise ApiError(503, "trim_unavailable", "批量任务不可用")
        files = {k: dict(v) for k, v in (item.get("files") or {}).items()}
        old = info["file"]
        storage = job["storage"]
        sizes = [o["path"].stat().st_size for o in outputs]
        store.replacement_room(storage, sum(sizes))
        dest_dir = store.dir_for(storage)
        dest_dir.mkdir(parents=True, exist_ok=True)
        primary = _primary_output(outputs, info["media_type"], old.suffix.lstrip(".").lower())
        saved, primary_key = [], None
        new_paths, retained = [], []
        previous = {v["path"] for v in files.values()}
        try:
            for out, size in zip(outputs, sizes):
                filename = f"c{item['id']}-{item['video_id']}-{uuid.uuid4().hex[:8]}.{out['ext']}"
                target = dest_dir / filename
                new_paths.append(target)
                store.stage_edit_file(out["path"], target)
                key = fmt if out["format"] == "source" else out["format"]
                files[key] = {"path": filename, "bytes": size}
                if primary_key is None and out is primary:
                    primary_key = key
                saved.append({"track_id": None, "format": out["format"],
                              "media_type": out["media_type"], "bytes": size})
            replaced = previous - {v["path"] for v in files.values()}
            for name in replaced:
                path = dest_dir / name
                if path.is_file():
                    retained.append(store.preserve_edit_file(storage, path, owner=user_id))
            total = sum(int(v.get("bytes") or 0) for v in files.values())
            items.attach_files(item["id"], job["id"], storage, files, total,
                               primary_key or fmt, duration, expected_revision=item["file_revision"])
        except Exception:
            for path in new_paths + retained:
                path.unlink(missing_ok=True)
            raise
        for name in replaced:
            store._unlink(dest_dir, name)
        return saved

    def _check_overwrite(body: TrimBody, info: dict) -> None:
        if body.mode != "overwrite":
            return
        if isinstance(body.source, TrackSource):
            if body.expected_seq is not None and info["track"]["updated_seq"] != body.expected_seq:
                raise ApiError(412, "track_version_conflict", "云端条目已变化，请重新打开剪辑")
        elif body.expected_file_revision is not None and info["item"]["file_revision"] != body.expected_file_revision:
            raise ApiError(412, "track_version_conflict", "批量作品的文件已变化，请重新打开剪辑")

    # ------------------------------------------------------------ 后台执行

    def _run_job(job_id: int, user_id: str, body: TrimBody) -> None:
        ts.update(job_id, status="running", started_at=int(clock()), stage="fetch")
        tmpdir = tmp_root / uuid.uuid4().hex
        outputs = []
        out_duration = 0.0
        try:
            info = _resolve_source(user_id, body.source)
            _check_overwrite(body, info)
            src, tmpdir = _materialize(user_id, body.source, info, tmpdir)
            if isinstance(body.source, TrackSource):
                store.touch(body.source.track_id)   # 标记刚用过，避免被 ensure_room 当成最旧的淘汰
            duration = ff.probe_duration(src) or info.get("duration")
            duration_ms = int(round(duration * 1000)) if duration else None
            segments = ff.normalize_segments(body.segments, duration_ms)
            ts.update(job_id, stage="trim")
            formats = _normalize_formats(body.formats, info["media_type"])
            with _SEM:
                if ts.is_cancelled(job_id):
                    raise ff.TrimError("cancelled", "已取消", 409)
                out, out_duration = ff.run(
                    src, tmpdir, segments, info["media_type"], precise=body.precise,
                    cancelled=lambda: ts.is_cancelled(job_id),
                )
                # 转格式也是 ffmpeg 活，跟着同一个信号量走；只有勾了别的容器才会真跑
                ts.update(job_id, stage="convert")
                outputs = _produce_outputs(out, tmpdir, info, formats)
            ts.update(job_id, stage="save")
            if body.mode == "overwrite":
                if isinstance(body.source, TrackSource):
                    saved = _save_overwrite_track(user_id, info, outputs, body.title, out_duration)
                else:
                    saved = _save_overwrite_creator(user_id, info, outputs, body.title, out_duration)
            else:
                saved = _save_copy(user_id, info, outputs, out_duration, body.title)
            total_bytes = sum(int(s["bytes"]) for s in saved)
            primary = next((s for s in saved if s.get("track_id")), None)
            ts.update(job_id, status="done", stage="", bytes=total_bytes,
                      duration_sec=out_duration,
                      result_track_id=primary["track_id"] if primary else None,
                      results_json=json.dumps(saved, ensure_ascii=False),
                      finished_at=int(clock()))
        except ff.TrimError as exc:
            status = "cancelled" if exc.code == "cancelled" else "failed"
            ts.update(job_id, status=status, stage="", error_code=exc.code,
                      error_detail=exc.detail, finished_at=int(clock()))
        except ApiError as exc:
            ts.update(job_id, status="failed", stage="", error_code=exc.code,
                      error_detail=exc.detail, finished_at=int(clock()))
        except MediaError as exc:
            detail = exc.detail
            if exc.code == "track_version_conflict" and outputs:
                if retain_conflict(user_id, job_id, outputs, out_duration):
                    detail += "。剪辑结果已暂存，可另存为副本"
                else:
                    detail += "。暂存空间不足，需重新剪辑"
            ts.update(job_id, status="failed", stage="", error_code=exc.code,
                      error_detail=detail, finished_at=int(clock()))
        except Exception as exc:  # noqa: BLE001 - 任务失败不能把线程带崩
            log.warning("裁剪任务 %s 异常：%s", job_id, type(exc).__name__)
            ts.update(job_id, status="failed", stage="", error_code="trim_failed",
                      error_detail="裁剪失败，请稍后重试", finished_at=int(clock()))
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)

    # ------------------------------------------------------------ 路由

    @app.post("/v2/trim", response_model=TrimOut, status_code=202)
    def create_trim(body: TrimBody, background: BackgroundTasks, request: Request, ctx: AuthCtx = Depends(guard)):
        """提交一次裁剪。校验放在这里（而不是任务里），错的做法能立刻拿到 4xx。"""
        info = _resolve_source(ctx.user_id, body.source)
        if body.mode == "overwrite":
            is_track = isinstance(body.source, TrackSource)
            supplied = body.expected_seq if is_track else body.expected_file_revision
            if supplied is None and request.headers.get("X-GetMedia-Via") == "agent":
                raise ApiError(428, "version_required", "请先读取条目并提供当前文件版本")
            _check_overwrite(body, info)
            body = body.model_copy(update=(
                {"expected_seq": info["track"]["updated_seq"]} if is_track
                else {"expected_file_revision": info["item"]["file_revision"]}
            ))
        if body.mode == "overwrite" and info["file"] is None and (
            not isinstance(body.source, TrackSource) or not info["track"].get("source_url")
        ):
            raise ApiError(409, "overwrite_needs_file", "这条在服务器上没有可剪辑的文件")
        try:
            segments = ff.normalize_segments(body.segments)
        except ff.TrimError as exc:
            raise ApiError(exc.status, exc.code, exc.detail) from None
        formats = _normalize_formats(body.formats, info["media_type"])
        # 覆盖必须有一份和原条目同类型的产物，否则"覆盖"落不到任何东西上
        if (body.mode == "overwrite" and isinstance(body.source, TrackSource)
                and not any(_out_media_type(f, info["media_type"]) == info["media_type"]
                            for f in formats)):
            raise ApiError(409, "no_matching_format",
                           "覆盖需要一个和原条目同类型的格式；只想要别的格式请用「另存为新文件」")
        source_ref = (f"track:{body.source.track_id}" if isinstance(body.source, TrackSource)
                      else f"creator:{body.source.job_id}:{body.source.video_id}:{info['format'] or ''}")
        job = ts.create(ctx.user_id, source_kind=body.source.kind, source_ref=source_ref,
                        media_type=info["media_type"], segments=segments, precise=body.precise,
                        mode=body.mode, title=(body.title or "").strip()[:200])
        background.add_task(_run_job, job["id"], ctx.user_id, body)
        return TrimOut(**job)

    @app.get("/v2/trim")
    def list_trims(limit: int = Query(20, ge=1, le=100), ctx: AuthCtx = Depends(guard)):
        return {"items": [public_job(ctx.user_id, j) for j in ts.list(ctx.user_id, limit)]}

    # ---- 时间轴派生数据：波形与缩略图 -------------------------------------
    #
    # 只用"服务器上已经有文件"的来源。仅元数据的条目**不在这里现取**：取一次 1 GB
    # 只为了画个波形，代价比裁剪本身还大；前端在这种情况下画一条等宽的静默轨道，
    # 时间输入与拖拽照样能用。

    def _existing(user_id: str, track_id: int | None, job_id: int | None, video_id: str | None,
                  fmt: str | None) -> tuple[Path | None, str, float | None, str]:
        if track_id is not None:
            source = TrackSource(kind="track", track_id=track_id)
        elif job_id is not None and video_id:
            source = CreatorSource(kind="creator", job_id=job_id, video_id=video_id, format=fmt)
        else:
            raise ApiError(400, "bad_source", "要指定 track_id，或者 job_id + video_id")
        info = _resolve_source(user_id, source)
        key = _derived_key(info["file"], f"t{track_id}") if info["file"] else "missing"
        return info["file"], info["media_type"], info["duration"], key

    @app.get("/v2/trim/waveform")
    def trim_waveform(track_id: int | None = Query(None, gt=0),
                      job_id: int | None = Query(None, gt=0),
                      video_id: str | None = Query(None, max_length=128),
                      format: str | None = Query(None, max_length=8),
                      buckets: int = Query(1200, ge=32, le=_BUCKETS_MAX),
                      ctx: AuthCtx = Depends(guard)):
        path, _media_type, duration, key = _existing(ctx.user_id, track_id, job_id, video_id, format)
        # 源文件的实际容器：前端拿它当"默认输出格式"（和原文件一样）
        src_format = (path.suffix.lstrip(".").lower() or None) if path else None
        if path is None:
            return {"available": False, "buckets": [], "duration_sec": duration,
                    "cached": False, "format": None}
        cache = derived_root / "wave" / f"{key}-{buckets}.json"
        if cache.is_file():
            try:
                data = json.loads(cache.read_text(encoding="utf-8"))
                return {**data, "cached": True, "format": src_format}
            except (OSError, ValueError):
                cache.unlink(missing_ok=True)
        try:
            peaks = ff.waveform_peaks(path, buckets)
        except ff.TrimError as exc:
            raise ApiError(exc.status, exc.code, exc.detail) from None
        payload = {"available": bool(peaks), "buckets": peaks, "duration_sec": duration}
        try:
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps(payload), encoding="utf-8")
        except OSError:
            pass                                  # 缓存写不进去不影响这次返回
        return {**payload, "cached": False, "format": src_format}

    @app.get("/v2/trim/thumbs")
    def trim_thumbs(track_id: int | None = Query(None, gt=0),
                    job_id: int | None = Query(None, gt=0),
                    video_id: str | None = Query(None, max_length=128),
                    format: str | None = Query(None, max_length=8),
                    count: int = Query(20, ge=1, le=60),
                    ctx: AuthCtx = Depends(guard)):
        path, media_type, _duration, key = _existing(ctx.user_id, track_id, job_id, video_id, format)
        if path is None or media_type != "video":
            raise ApiError(409, "no_file", "服务器上没有这个视频的文件，无法生成缩略图")
        cache = derived_root / "thumbs" / f"{key}-{count}.jpg"
        if not cache.is_file():
            try:
                ff.thumbs_sprite(path, count, cache)
            except ff.TrimError as exc:
                raise ApiError(exc.status, exc.code, exc.detail) from None
        return FileResponse(cache, media_type="image/jpeg",
                            headers={"Cache-Control": "private, max-age=3600",
                                     "X-Frame-Count": str(count)})

    @app.get("/v2/trim/{job_id}", response_model=TrimOut)
    def get_trim(job_id: int, ctx: AuthCtx = Depends(guard)):
        return public_job(ctx.user_id, ts.get(ctx.user_id, job_id))

    @app.post("/v2/trim/{job_id}/save-copy", response_model=TrimOut)
    def save_conflict_copy(job_id: int, ctx: AuthCtx = Depends(guard)):
        with recovery_lock:
            job = ts.get(ctx.user_id, job_id)
            if job["status"] == "done" and job["error_code"] is None:
                return public_job(ctx.user_id, job)
            directory = recovery_dir(ctx.user_id, job_id)
            if not public_job(ctx.user_id, job).recovery_available:
                raise ApiError(404, "trim_copy_expired", "暂存的剪辑结果已过期或不可用")
            try:
                info = json.loads((directory / "files.json").read_text(encoding="utf-8"))
                results = []
                title = (job["title"] or "剪辑").strip()
                for index, item in enumerate(info["items"]):
                    output = {**item, "path": directory / item["path"]}
                    name = f"{title}（副本）" if index == 0 else f"{title}（副本 {item['ext']}）"
                    results.append(_store_track(ctx.user_id, {}, output, name, info["duration"],
                                                video_id=f"local-trim-{job_id}-{index}"))
            except FileNotFoundError:
                raise ApiError(404, "trim_copy_expired", "暂存的剪辑结果已过期或不可用") from None
            except MediaError as exc:
                raise ApiError(exc.status, exc.code, exc.detail) from None
            ts.update(job_id, mode="copy", status="done", error_code=None, error_detail=None,
                      results_json=json.dumps(results), result_track_id=results[0]["track_id"],
                      bytes=sum(r["bytes"] for r in results), duration_sec=info["duration"])
            shutil.rmtree(directory, ignore_errors=True)
            return public_job(ctx.user_id, ts.get(ctx.user_id, job_id))

    @app.post("/v2/trim/{job_id}/cancel")
    def cancel_trim(job_id: int, ctx: AuthCtx = Depends(guard)):
        return {"ok": True, "job": TrimOut(**ts.cancel(ctx.user_id, job_id))}

    return ts
