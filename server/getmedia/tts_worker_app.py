"""Windows TTS 私有工作机接口（``/worker/tts``）。

这是一个**独立**的 FastAPI 工厂：由部署侧用自己的 uvicorn 绑定 Tailscale 地址，
不挂进 ``getmedia.main``。鉴权只看 ``request.client.host``（精确匹配白名单）与
``Authorization: Bearer``，**不信任**任何 X-Forwarded-* 头。

绑定地址、TLS 与进程管理都在部署侧；本模块不读密钥、不写日志中的令牌。
"""
from __future__ import annotations

import hmac
import time

from fastapi import Depends, FastAPI, Header, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.engine import Engine
from starlette.exceptions import HTTPException as StarletteHTTPException

from .config import Settings, load_settings
from .tts_db import make_tts_engine
from .tts_transfer import stage_body
from .tts import TtsError, TtsService


class RunAck(BaseModel):
    model_config = ConfigDict(extra="ignore")
    run_id: str = Field(min_length=1, max_length=64)
    version: int = Field(ge=0)


class PollBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    boot_id: str = Field(min_length=1, max_length=128)
    gpu: dict | None = None
    capabilities: dict | None = None
    # 工作机落盘 Run 快照后的回报；旧工作机不发这个字段，服务端照常工作。
    run_acks: list[RunAck] | None = None


class EventOutput(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str
    name: str = ""
    path: str | None = None
    size: int = 0
    duration_seconds: float | None = Field(default=None, gt=0, le=86400)
    sha256: str = ""
    ready: bool | None = None
    kind: str = "output"
    job_id: str | None = None


class EventBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    boot_id: str = Field(min_length=1, max_length=128)
    status: str | None = None
    progress: int | None = None
    phase: str | None = None
    log: str | None = None
    outputs: list[EventOutput] = Field(default_factory=list)
    error: str | None = None
    # 模型下载：工作机实测字节数；total 缺失表示服务器没有给 Content-Length。
    downloaded_bytes: int | None = Field(default=None, ge=0, le=1 << 52)
    total_bytes: int | None = Field(default=None, ge=0, le=1 << 52)


class FinishBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    boot_id: str = Field(min_length=1, max_length=128)
    status: str
    error: str | None = None
    disk_bytes: int | None = Field(default=None, ge=0, le=1 << 52)
    outputs: list[EventOutput] = Field(default_factory=list)
    path: str | None = None
    downloaded_bytes: int | None = Field(default=None, ge=0, le=1 << 52)
    total_bytes: int | None = Field(default=None, ge=0, le=1 << 52)


class InventoryBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    boot_id: str = Field(min_length=1, max_length=128)
    tasks: list[dict] = Field(default_factory=list)


def create(settings: Settings | None = None, *, clock=time.time, engine: Engine | None = None) -> FastAPI:
    """构造私有工作机应用；缺少令牌/来源白名单时拒绝启动（fail closed）。"""
    settings = settings or load_settings()
    if not settings.tts_enabled:
        raise RuntimeError("TTS 未启用，工作机接口不应启动")
    if not settings.tts_worker_token:
        raise RuntimeError("GETMEDIA_TTS_WORKER_TOKEN 未配置")
    if not settings.tts_worker_hosts:
        raise RuntimeError("GETMEDIA_TTS_WORKER_HOSTS 未配置")

    if engine is None:
        engine = make_tts_engine(settings)
    service = TtsService(engine, settings, clock)

    app = FastAPI(title="GetMedia TTS Worker", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings, app.state.engine, app.state.tts = settings, engine, service

    @app.exception_handler(TtsError)
    async def _tts_error(_r, exc: TtsError):
        return JSONResponse({"detail": exc.detail, "code": exc.code}, status_code=exc.status)

    @app.exception_handler(RequestValidationError)
    async def _validation(_r, _e):
        return JSONResponse({"detail": "提交的内容格式不正确", "code": "validation_error"}, status_code=422)

    @app.exception_handler(StarletteHTTPException)
    async def _http(_r, exc: StarletteHTTPException):
        text = {404: "未找到", 405: "不支持的请求方法"}.get(exc.status_code, "请求失败")
        return JSONResponse({"detail": text, "code": f"http_{exc.status_code}"}, status_code=exc.status_code)

    @app.middleware("http")
    async def _headers(request: Request, call_next):
        resp = await call_next(request)
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        return resp

    expected = f"Bearer {settings.tts_worker_token}"

    def worker_auth(request: Request) -> None:
        host = request.client.host if request.client else ""
        if not host or host not in settings.tts_worker_hosts:
            raise TtsError(403, "forbidden_host", "来源地址不允许")
        supplied = request.headers.get("authorization", "")
        if not hmac.compare_digest(supplied, expected):
            raise TtsError(401, "unauthorized", "工作机令牌不正确")

    auth = [Depends(worker_auth)]

    def _outputs(items: list[EventOutput]) -> list[dict]:
        return [i.model_dump() for i in items]

    # ---------- 领取 / 心跳 ----------
    @app.post("/worker/tts/poll", dependencies=auth)
    def poll(body: PollBody):
        acks = [item.model_dump() for item in body.run_acks] if body.run_acks else None
        return service.poll(body.boot_id, body.gpu, body.capabilities, acks)

    @app.post("/worker/tts/heartbeat", dependencies=auth)
    def heartbeat(body: PollBody):
        acks = [item.model_dump() for item in body.run_acks] if body.run_acks else None
        return service.heartbeat(body.boot_id, body.gpu, body.capabilities, acks)

    # ---------- 输入下载 ----------
    @app.get("/worker/tts/actions/{action_id}/input", dependencies=auth)
    def action_input(action_id: str, boot: str = Header(alias="X-TTS-Boot"),
                     file_id: str | None = None):
        path, info = service.action_input(action_id, boot, file_id)
        return FileResponse(path, media_type="application/octet-stream",
                            headers={"X-TTS-Size": str(info["size"]),
                                     "X-TTS-Sha256": info["sha256"] or "",
                                     "X-TTS-File-Id": info["id"]})

    # ---------- 产物上传 ----------
    @app.put("/worker/tts/actions/{action_id}/output", dependencies=auth)
    async def put_output(action_id: str, request: Request, boot: str = Header(alias="X-TTS-Boot"),
                         sha256: str = Header(default="", alias="X-TTS-Sha256"),
                         size: str = Header(default="-1", alias="X-TTS-Size"),
                         file_id: str = ""):
        try:
            declared = int(size)
        except (TypeError, ValueError):
            raise TtsError(422, "invalid_size", "X-TTS-Size 必须是整数") from None
        if declared < 0:
            raise TtsError(422, "invalid_size", "X-TTS-Size 不合法")
        try:
            async with stage_body(service, request, declared_size=declared) as (tmp, _, digest):
                if digest != sha256:
                    raise TtsError(409, "hash_mismatch", "文件摘要与声明不一致")
                return service.put_output(action_id, boot, file_id, tmp, declared, sha256)
        except TtsError as exc:
            if exc.code == "staging_full":
                service.record_stage_failure(action_id, boot, file_id, exc.detail)
            raise

    # ---------- 事件 / 结束 ----------
    @app.post("/worker/tts/actions/{action_id}/event", dependencies=auth)
    def event(action_id: str, body: EventBody):
        payload = body.model_dump()
        payload["outputs"] = _outputs(body.outputs)
        return service.event(action_id, body.boot_id, payload)

    @app.post("/worker/tts/actions/{action_id}/finish", dependencies=auth)
    def finish(action_id: str, body: FinishBody):
        payload = body.model_dump()
        payload["outputs"] = _outputs(body.outputs)
        return service.finish(action_id, body.boot_id, payload)

    # ---------- 清单恢复 ----------
    @app.post("/worker/tts/inventory", dependencies=auth)
    def inventory(body: InventoryBody):
        if len(body.tasks) > 1000:
            raise TtsError(413, "inventory_too_large", "清单条目过多")
        return service.inventory(body.boot_id, body.tasks)

    return app


__all__ = ["create", "PollBody", "EventBody", "FinishBody", "InventoryBody"]
