"""TTS 浏览器接口：挂在现有 owner API 基座下（内部路径 ``/v2/tts``）。

权限是 **admin 等级 + 指定登录名** 两条同时成立；等级依赖用的是项目现成的
``require_tier("admin")``，并作为本模块 guard 的嵌套依赖，启动时的路由覆盖检查
（tiers.unprotected_routes）仍能看见它。

浏览器只传名字与字节，不传任何服务端/Windows 路径；大文件上传/下载都走原始字节。
"""
from __future__ import annotations

from fastapi import Depends, Query, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field

from .errors import ApiError
from .tts import TtsError, TtsService
from .tts_db import make_tts_engine
from .tts_transfer import stage_body

_MAX_NAME = 255


class TaskBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # 空白与超长交给 TtsService.validate_task_name，保持与其他业务 422 相同的可读文案。
    name: str = Field(max_length=_MAX_NAME)


class JobBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: str = Field(min_length=1, max_length=16)
    input_ids: list[str] = Field(min_length=1, max_length=16)
    params: dict = Field(default_factory=dict)


class RegisterBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=64)


class AckBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    size: int = Field(ge=0)
    sha256: str = Field(min_length=64, max_length=64)


class RunBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target: str = Field(min_length=1, max_length=16)
    preset: str = Field(default="standard", max_length=16)
    input_ids: list[str] = Field(min_length=1, max_length=16)
    cover_input_id: str | None = Field(default=None, max_length=64)
    steps: list[str] | None = Field(default=None, max_length=12)
    skip_steps: list[str] = Field(default_factory=list, max_length=8)
    gate_enabled: bool = True
    gates: dict | None = None
    params: dict = Field(default_factory=dict)


class ArchiveBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    archived: bool


class ControlBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: str = Field(min_length=1, max_length=16)
    step_id: str | None = Field(default=None, max_length=64)
    params: dict | None = None


class DownloadBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: str = Field(min_length=1, max_length=16)
    key: str = Field(min_length=1, max_length=300)


def register(app, guard, clock) -> TtsService:
    settings = app.state.settings
    engine = make_tts_engine(settings) if settings.tts_enabled else None
    service = TtsService(engine, settings, clock)
    app.state.tts = service

    def tts_guard(ctx=Depends(guard)):
        if (ctx.login_name or "").strip().lower() != "luckyrichor":
            raise ApiError(403, "forbidden", "当前账号无权使用该功能")
        return ctx

    tts_guard._required_tiers = ("admin",)  # type: ignore[attr-defined]

    def configured(ctx=Depends(tts_guard)):
        if not service.enabled:
            raise ApiError(503, "tts_disabled", "语音功能尚未启用")
        return ctx

    configured._required_tiers = ("admin",)  # type: ignore[attr-defined]

    def _err(exc: TtsError) -> None:
        raise ApiError(exc.status, exc.code, exc.detail) from exc

    # ---------- 页面鉴权 / 状态 ----------
    @app.get("/v2/tts/access", status_code=204)
    def access(_ctx=Depends(tts_guard)):
        """仅供 nginx 页面鉴权：功能未启用也返回 204，账号不对则 401/403。"""
        return Response(status_code=204)

    @app.get("/v2/tts/state")
    def state(_ctx=Depends(configured)):
        try:
            return service.state()
        except TtsError as exc:
            _err(exc)

    # ---------- 模型下载队列 ----------
    @app.get("/v2/tts/downloads")
    def downloads(_ctx=Depends(configured)):
        try:
            return service.list_downloads()
        except TtsError as exc:
            _err(exc)

    @app.post("/v2/tts/downloads", status_code=201)
    def create_download(body: DownloadBody, _ctx=Depends(configured)):
        try:
            return service.create_download(body.kind, body.key)
        except TtsError as exc:
            _err(exc)

    # ---------- 任务 ----------
    @app.post("/v2/tts/tasks", status_code=201)
    def create_task(body: TaskBody, _ctx=Depends(configured)):
        try:
            return service.create_task(body.name)
        except TtsError as exc:
            _err(exc)

    @app.put("/v2/tts/tasks/{task_id}/files", status_code=201)
    async def upload_input(task_id: str, request: Request, name: str = Query(default="", max_length=_MAX_NAME),
                           _ctx=Depends(configured)):
        try:
            async with stage_body(service, request) as (tmp, size, sha):
                return service.stage_input(task_id, name, tmp, size, sha)
        except TtsError as exc:
            _err(exc)

    @app.delete("/v2/tts/tasks/{task_id}", status_code=202)
    def delete_task(task_id: str, _ctx=Depends(configured), confirm: bool = Query(default=False)):
        if not confirm:
            raise ApiError(422, "confirm_required", "请确认删除")
        try:
            return service.delete_task(task_id)
        except TtsError as exc:
            _err(exc)

    # ---------- 作业 ----------
    @app.post("/v2/tts/tasks/{task_id}/jobs", status_code=201)
    def create_job(task_id: str, body: JobBody, _ctx=Depends(configured)):
        try:
            return service.create_job(task_id, body.kind, body.input_ids, body.params)
        except TtsError as exc:
            _err(exc)

    @app.get("/v2/tts/jobs/{job_id}")
    def get_job(job_id: str, _ctx=Depends(configured)):
        try:
            return service.get_job(job_id)
        except TtsError as exc:
            _err(exc)

    @app.post("/v2/tts/jobs/{job_id}/cancel", status_code=202)
    def cancel_job(job_id: str, _ctx=Depends(configured)):
        try:
            return service.cancel_job(job_id)
        except TtsError as exc:
            _err(exc)

    @app.post("/v2/tts/jobs/{job_id}/register", status_code=202)
    def register_job(job_id: str, body: RegisterBody, _ctx=Depends(configured)):
        try:
            return service.register_model(job_id, body.name)
        except TtsError as exc:
            _err(exc)

    # ---------- 目标流水线 ----------
    @app.get("/v2/tts/pipeline")
    def pipeline(_ctx=Depends(configured)):
        try:
            return service.pipeline()
        except TtsError as exc:
            _err(exc)

    @app.get("/v2/tts/runs/{run_id}")
    def get_run(run_id: str, _ctx=Depends(configured)):
        try:
            return service.get_run(run_id)
        except TtsError as exc:
            _err(exc)

    @app.post("/v2/tts/tasks/{task_id}/runs", status_code=201)
    def create_run(task_id: str, body: RunBody, _ctx=Depends(configured)):
        try:
            return service.create_run(task_id, body.model_dump())
        except TtsError as exc:
            _err(exc)

    @app.post("/v2/tts/tasks/{task_id}/archive")
    def archive_task(task_id: str, body: ArchiveBody, _ctx=Depends(configured)):
        try:
            return service.archive_task(task_id, body.archived)
        except TtsError as exc:
            _err(exc)

    @app.post("/v2/tts/runs/{run_id}/control")
    def control_run(run_id: str, body: ControlBody, _ctx=Depends(configured)):
        try:
            return service.control_run(run_id, body.action, body.step_id, body.params)
        except TtsError as exc:
            _err(exc)

    @app.get("/v2/tts/files/{file_id}/preview")
    def preview_file(file_id: str, _ctx=Depends(configured)):
        try:
            path, info, media_type = service.preview_path(file_id)
        except TtsError as exc:
            _err(exc)
        except FileNotFoundError:
            raise ApiError(409, "file_not_staged", "文件尚未同步到服务器") from None
        return FileResponse(path, media_type=media_type, filename=info["name"] or info["id"],
                            content_disposition_type="inline",
                            headers={"Accept-Ranges": "bytes", "Cache-Control": "no-store"})

    # ---------- 文件 ----------
    @app.post("/v2/tts/files/{file_id}/restore", status_code=202)
    def restore_file(file_id: str, _ctx=Depends(configured)):
        try:
            return service.restore_file(file_id)
        except TtsError as exc:
            _err(exc)

    @app.get("/v2/tts/files/{file_id}/download")
    def download_file(file_id: str, _ctx=Depends(configured)):
        try:
            path, info = service.download_path(file_id)
        except TtsError as exc:
            _err(exc)
        except FileNotFoundError:
            raise ApiError(409, "file_not_staged", "文件尚未同步到服务器") from None
        headers = {"X-TTS-Size": str(info["size"]), "X-TTS-Sha256": info["sha256"] or "",
                   "X-TTS-File-Id": info["id"]}
        return FileResponse(path, media_type="application/octet-stream",
                            filename=info["name"] or info["id"], headers=headers)

    @app.post("/v2/tts/files/{file_id}/ack")
    def ack_file(file_id: str, body: AckBody, _ctx=Depends(configured)):
        try:
            return service.ack_file(file_id, body.size, body.sha256)
        except TtsError as exc:
            _err(exc)

    @app.delete("/v2/tts/files/{file_id}", status_code=202)
    def delete_file(file_id: str, _ctx=Depends(configured), confirm: bool = Query(default=False)):
        if not confirm:
            raise ApiError(422, "confirm_required", "请确认删除")
        try:
            return service.delete_file(file_id)
        except TtsError as exc:
            _err(exc)

    return service


__all__ = ["register", "TaskBody", "JobBody", "RegisterBody", "AckBody",
           "RunBody", "ArchiveBody", "ControlBody", "DownloadBody"]
