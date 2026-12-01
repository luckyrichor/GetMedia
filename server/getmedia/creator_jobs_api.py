"""博主批量任务的 HTTP 层（P2b）。"""
from __future__ import annotations

import json
import logging
import shutil
import tempfile
import threading
from pathlib import Path
from typing import Literal

import httpx
from fastapi import BackgroundTasks, Depends, Header, Query
from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask
from pydantic import BaseModel, ConfigDict, Field

from . import creator_formats
from .creator_jobs import CreatorJobService, JobError, Selection, StoreError, parse_day
from .creator_links import LinkError, require_id_or_link
from .errors import ApiError
from .media_api import _file_response, attachment_disposition, attachment_name
from .service import AuthCtx

log = logging.getLogger("getmedia.creator_jobs_api")

# 取流用的 UA：与平台网页端一致，抖音 CDN 会看这个
_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/139.0.0.0 Safari/537.36")
_REFERER = {"douyin": "https://www.douyin.com/", "bilibili": "https://www.bilibili.com/"}


class JobCreateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = Field(min_length=1, max_length=2000)
    platform: Literal["bilibili", "douyin"] | None = None
    mode: Literal["all", "date_range", "latest_n", "from_start"] = "latest_n"
    since: str | None = Field(None, description="YYYY-MM-DD（北京时间）")
    until: str | None = Field(None, description="YYYY-MM-DD（北京时间，含当日）")
    n: int | None = Field(None, ge=1, le=100000)
    start_n: int | None = Field(None, ge=1, le=500, description="from_start 的起点（普通作品序号，1=最新）")
    direction: Literal["newer", "older"] | None = Field(None, description="from_start 的方向")
    include_pinned: bool = True
    storage: Literal["phone", "metadata", "archive", "cache"] = "metadata"
    media_type: Literal["audio", "video"] = "video"
    # 要产出哪些格式（视频：source/mp4/mkv/webm；音频：m4a/mp3/flac/wav）。空 = 按媒体类型给默认值。
    formats: list[str] | None = Field(None, max_length=4)
    # 用户当初填的原始内容（抖音号 / B 站号 / 主页链接）；任务卡上用来交代「抓的是谁」。
    # 不传则退回用 url（老客户端没有这个字段）。
    source_input: str | None = Field(None, max_length=500)


class ItemStateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    state: Literal["pending", "downloading", "done", "failed", "skipped"]
    error: str | None = Field(None, max_length=500)
    track_id: int | None = None


class ImportItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    video_id: str = Field(min_length=1, max_length=64)
    title: str = Field("", max_length=200)
    platform: str = Field("unknown", max_length=16)
    duration_sec: float | None = None
    published_at: int | None = None
    is_pinned: bool = False
    cover_url: str | None = None
    source_url: str = Field("", max_length=500)


class ImportBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[ImportItem] = Field(min_length=1, max_length=2000)


def _spawn(fn, /, *args, **kwargs) -> None:
    """把长任务丢到后台线程。

    这里不能用 BackgroundTasks：我们在同一个请求里要 ``raise ApiError``，而异常响应
    是异常处理器新造的，注册在正常响应上的 background 任务会被丢掉——重扫就永远不会发生。
    """

    def runner():
        try:
            fn(*args, **kwargs)
        except Exception:  # noqa: BLE001 - 后台线程里没人接，只能记日志
            log.exception("后台重扫任务失败")

    threading.Thread(target=runner, name="gm-creator-refresh", daemon=True).start()


def register(app, guard, engine, clock, *, service: CreatorJobService | None = None,
             lister=None, resolver=None, pinned=None, cookies=None,
             store=None, media_resolver=None) -> CreatorJobService:
    service = service or CreatorJobService(engine, app.state.settings, clock,
                                          resolve_fn=resolver, window_fn=lister, pinned_fn=pinned,
                                          cookie_fn=cookies, store=store,
                                          media_resolver=media_resolver)
    app.state.creator_jobs = service

    def _id(raw: str) -> int:
        try:
            return int(raw)
        except (TypeError, ValueError):
            raise ApiError(404, "job_not_found", "任务不存在") from None

    def _job_error(exc: JobError) -> None:
        raise ApiError(exc.status, exc.code, exc.detail) from exc

    @app.post("/v2/creators/jobs", status_code=202)
    def create_job(body: JobCreateBody, background: BackgroundTasks, ctx: AuthCtx = Depends(guard)):
        try:
            require_id_or_link(body.platform, body.url)
            selection = Selection(
                mode=body.mode,
                since=parse_day(body.since) if body.since else None,
                until=parse_day(body.until, end=True) if body.until else None,
                n=body.n,
                include_pinned=body.include_pinned,
                start=body.start_n,
                direction=body.direction,
            )
            job = service.create(ctx.user_id, url=body.url, selection=selection, storage=body.storage,
                                 media_type=body.media_type, platform=body.platform,
                                 formats=body.formats, source_input=body.source_input or body.url)
        except JobError as exc:
            _job_error(exc)
        except LinkError as exc:
            raise ApiError(400, "creator_input", str(exc)) from exc
        background.add_task(service.run, job["id"])
        return job

    @app.get("/v2/creators/jobs")
    def list_jobs(status: str | None = None, limit: int = Query(50, ge=1, le=200),
                  ctx: AuthCtx = Depends(guard)):
        return {"jobs": service.list_jobs(ctx.user_id, status=status, limit=limit)}

    @app.get("/v2/creators/jobs/{job_id}")
    def get_job(job_id: str, ctx: AuthCtx = Depends(guard)):
        try:
            return service.get(ctx.user_id, _id(job_id))
        except JobError as exc:
            _job_error(exc)

    @app.get("/v2/creators/jobs/{job_id}/items")
    def job_items(job_id: str, state: str | None = None, limit: int = Query(100, ge=1, le=500),
                  offset: int = Query(0, ge=0), grouped: bool = False, ctx: AuthCtx = Depends(guard)):
        try:
            return service.items(ctx.user_id, _id(job_id), state=state, limit=limit, offset=offset, grouped=grouped)
        except JobError as exc:
            _job_error(exc)

    @app.post("/v2/creators/jobs/{job_id}/cancel")
    def cancel(job_id: str, ctx: AuthCtx = Depends(guard)):
        try:
            return service.cancel(ctx.user_id, _id(job_id))
        except JobError as exc:
            _job_error(exc)

    @app.post("/v2/creators/jobs/{job_id}/pause")
    def pause(job_id: str, ctx: AuthCtx = Depends(guard)):
        try:
            return service.pause(ctx.user_id, _id(job_id))
        except JobError as exc:
            _job_error(exc)

    @app.post("/v2/creators/jobs/{job_id}/resume")
    def resume(job_id: str, background: BackgroundTasks, ctx: AuthCtx = Depends(guard)):
        try:
            job = service.resume(ctx.user_id, _id(job_id))
        except JobError as exc:
            _job_error(exc)
        except LinkError as exc:
            raise ApiError(400, "creator_input", str(exc)) from exc
        background.add_task(service.run, job["id"])
        return job

    @app.post("/v2/creators/jobs/{job_id}/retry")
    def retry(job_id: str, background: BackgroundTasks, ctx: AuthCtx = Depends(guard)):
        try:
            out = service.retry(ctx.user_id, _id(job_id))
        except JobError as exc:
            _job_error(exc)
        background.add_task(service.run, out["job"]["id"], refresh=out.get("rescan", False))
        return out

    @app.post("/v2/creators/jobs/{job_id}/items/{video_id}/restore")
    def restore_item(job_id: str, video_id: str, background: BackgroundTasks,
                     page: int = Query(1, ge=1), ctx: AuthCtx = Depends(guard)):
        """把一条被清理掉的产物重新存回服务器（单条）。

        只对「服务器缓存/存储」类任务有意义；先校验配额余量，再丢后台真正下载。
        响应立刻返回条目本身（此时还没下完，``stored`` 仍为 false），前端刷新看结果。
        """
        try:
            item = service.restore_item(ctx.user_id, _id(job_id), video_id, page=page)
        except JobError as exc:
            _job_error(exc)
        background.add_task(service.store_one, ctx.user_id, _id(job_id), video_id, page=page)
        return item

    def _forward(urls: list[str], *, platform: str, range_header: str | None,
                 disposition: str, media_type: str):
        """按顺序试候选播放地址，第一个能出流的转给浏览器；全失败返回 None。

        用服务端转发而不是 302：直链是带签名的 CDN 地址，浏览器直接跟随没有
        Referer/UA 常被判 403，也拿不到「标题.mp4」这个文件名。转发多耗一次出网带宽，
        但换来能下、文件名对。
        """
        headers = {"User-Agent": _UA, "Referer": _REFERER.get(platform, _REFERER["douyin"])}
        for url in urls:
            client = httpx.Client(timeout=30.0, follow_redirects=True)
            try:
                h = dict(headers)
                if range_header:
                    h["Range"] = range_header
                resp = client.send(client.build_request("GET", url, headers=h), stream=True)
            except Exception as exc:  # noqa: BLE001 - 换个域名再试
                client.close()
                log.info("直链取流失败（%s）：%s", url.split("?")[0], type(exc).__name__)
                continue
            ctype = (resp.headers.get("content-type") or "").lower()
            if resp.status_code not in (200, 206) or not (
                    ctype.startswith(("video/", "audio/")) or ctype == "application/octet-stream"):
                # 候选中可能有网页地址，返回的是 HTML，别当媒体转发出去
                log.info("直链不可用：%s %s", resp.status_code, url.split("?")[0])
                resp.close()
                client.close()
                continue

            def body(resp=resp, client=client):
                try:
                    yield from resp.iter_bytes()
                finally:
                    resp.close()
                    client.close()

            out = {"Accept-Ranges": "bytes", "Content-Disposition": disposition}
            for k in ("Content-Range", "Content-Length", "Content-Type"):
                if k in resp.headers:
                    out[k] = resp.headers[k]
            out.setdefault("Content-Type", "video/mp4" if media_type == "video" else "audio/mp4")
            return StreamingResponse(body(), status_code=resp.status_code, headers=out)
        return None

    @app.get("/v2/creators/jobs/{job_id}/items/{video_id}/file")
    def download_item(job_id: str, video_id: str, fmt: str | None = Query(None, max_length=8),
                      range_header: str | None = Header(default=None, alias="Range"),
                      ctx: AuthCtx = Depends(guard)):
        """把任务里的某条作品按指定格式下载到打开网页的设备。

        三种来源，按顺序：服务器上已有这个格式的文件 → 直接读本地；要的是原始文件 → 转发上游流；
        要的是别的格式 → 先在服务器上转一份（临时文件，响应结束就删）。
        """
        jid = _id(job_id)
        try:
            job = service.get(ctx.user_id, jid)
            item = service.item(ctx.user_id, jid, video_id)
        except JobError as exc:
            _job_error(exc)

        urls: list[str] = []
        if item.get("play_urls"):
            try:
                urls = [u for u in json.loads(item["play_urls"])
                        if isinstance(u, str) and u.startswith("http")]
            except (TypeError, ValueError):
                urls = []

        media_type = job.get("media_type") or "video"
        job_formats = job.get("formats") or creator_formats.defaults_for(media_type)
        target = (fmt or "").strip().lower() or job_formats[0]
        if target not in creator_formats.FORMATS or target not in (
                creator_formats.AUDIO_FORMATS if media_type == "audio" else creator_formats.VIDEO_FORMATS):
            raise ApiError(400, "bad_format", "这个格式不适用于该任务")

        def disposition_for(ext: str) -> str:
            return attachment_disposition(attachment_name(item["title"], jid, ext), jid, ext)

        # 1) 服务器上已经有这个格式：直接读本地，秒开、也不用担心地址过期
        files = item.get("files") or {}
        stored_meta = files.get(target)
        if stored_meta is None and target == "source" and item.get("media_path"):
            stored_meta = {"path": item["media_path"]}          # v14 的老条目只有一份原始文件
        if stored_meta:
            stored = service.store.dir_for(job["storage"]) / stored_meta["path"]
            if stored.is_file():
                stored_ext = stored.suffix.lstrip(".") or "mp4"
                return _file_response(stored, range_header, media_type, disposition_for(stored_ext))

        # 2) 要原始文件：沿用原来的流式转发（服务器不落盘、边收边发）
        if target == "source":
            ext = "m4a" if media_type == "audio" else "mp4"
            forwarded = _forward(urls, platform=item["platform"], range_header=range_header,
                                 disposition=disposition_for(ext), media_type=media_type)
            if forwarded is not None:
                return forwarded

            if item["platform"] == "bilibili" and item.get("source_url"):
                # 注意：本函数签名里的 resolver 是「博主链接 → CreatorRef」，不是媒体解析器。
                # 媒体解析器挂在 app.state.extractor 上（与 /v2/media 共用同一个实例）。
                media_resolver = getattr(app.state, "extractor", None)
                if media_resolver is not None:
                    try:
                        media = media_resolver.resolve(item["source_url"], media_type=media_type,
                                                       user_id=ctx.user_id)
                        resp = media_resolver.open_stream(media.sources[0], range_header=range_header)
                    except Exception as exc:  # noqa: BLE001 - 上游问题统一报可重试
                        raise ApiError(502, "media_upstream_failed", "解析作品地址失败，请稍后重试") from exc
                    if resp.status_code not in (200, 206):
                        resp.close()
                        raise ApiError(502, "media_upstream_failed", "平台拒绝取流，请稍后重试")
                    disposition = disposition_for(media.ext)
                    headers = {"Accept-Ranges": "bytes", "Content-Disposition": disposition}
                    for k in ("Content-Range", "Content-Length", "Content-Type"):
                        if k in resp.headers:
                            headers[k] = resp.headers[k]

                    def body(resp=resp):
                        try:
                            yield from resp.iter_bytes()
                        finally:
                            resp.close()

                    return StreamingResponse(body(), status_code=resp.status_code, headers=headers)

            # 走到这里说明候选直链全取不到流。抖音没有「拿作品页现解析」的路子（要开浏览器，
            # 一条几十秒），所以顺手给任务排一次重扫换地址，前端等一分钟重试即可。
            state = service.request_refresh(ctx.user_id, jid)
            if state == "started":
                _spawn(service.run, jid, refresh=True)
                raise ApiError(409, "media_link_expired", "该链接已失效，请 1 分钟后重试。")
            if state == "busy":
                raise ApiError(409, "media_link_expired", "该链接已失效，正在重新生成。")
            raise ApiError(409, "media_link_expired", "该链接已失效，请输入新地址。")

        # 3) 要的是别的格式：临时转一份，响应发完把临时目录删掉
        cache_root = Path(service.s.cache_dir)
        cache_root.mkdir(parents=True, exist_ok=True)
        tmpdir = tempfile.mkdtemp(prefix="fmt-", dir=str(cache_root))
        try:
            out, real_ext = service.render_format(ctx.user_id, jid, video_id, target, tmpdir)
        except creator_formats.FormatError as exc:
            shutil.rmtree(tmpdir, ignore_errors=True)
            raise ApiError(502, "format_failed", str(exc)) from exc
        except StoreError as exc:
            shutil.rmtree(tmpdir, ignore_errors=True)
            state = service.request_refresh(ctx.user_id, jid)
            if state == "started":
                _spawn(service.run, jid, refresh=True)
                raise ApiError(409, "media_link_expired", "该链接已失效，请 1 分钟后重试。") from exc
            raise ApiError(409, "media_link_expired", "该链接已失效，请输入新地址。") from exc
        resp = _file_response(out, range_header, media_type, disposition_for(real_ext))
        resp.background = BackgroundTask(shutil.rmtree, tmpdir, True)
        return resp

    @app.post("/v2/creators/jobs/{job_id}/items/{video_id}/state")
    def item_state(job_id: str, video_id: str, body: ItemStateBody, ctx: AuthCtx = Depends(guard)):
        try:
            return service.set_item_state(ctx.user_id, _id(job_id), video_id, state=body.state,
                                          error=body.error, track_id=body.track_id)
        except JobError as exc:
            _job_error(exc)

    @app.post("/v2/creators/jobs/{job_id}/items:import")
    def items_import(job_id: str, body: ImportBody, ctx: AuthCtx = Depends(guard)):
        try:
            return service.import_items(ctx.user_id, _id(job_id), [i.model_dump() for i in body.items])
        except JobError as exc:
            _job_error(exc)

    return service


__all__ = ["register", "JobCreateBody", "ItemStateBody", "ImportBody"]
