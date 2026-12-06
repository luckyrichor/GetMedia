"""HTTP 层（WP1：健康检查、协议、账号）。路径为服务端内部路径；对外前缀由 nginx 处理。"""
from __future__ import annotations

import ipaddress
import logging
import re
import time
from typing import Literal, Optional

from fastapi import Depends, FastAPI, File, Form, Request, Response, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator
from starlette.exceptions import HTTPException as StarletteHTTPException

from .alerts import AlertSink, MailAlertSink
from .ops import Ops
from .config import Settings
from .credentials import CredentialVault
from .db import make_engine, migrate
from .errors import ApiError
from .feedback import FeedbackService, MAX_IMAGE_BYTES
from .legal import LegalStore
from .limits import LimitsStore
from .release import ReleaseStore
from .runtime import RuntimeStore
from .tiers import FULL_TIERS, unprotected_routes
from .security import PasswordHasher
from .service import AccountService, AuthCtx

log = logging.getLogger("getmedia.api")

SESSION_HEADER = "X-GetMedia-Session"
CSRF_HEADER = "X-GetMedia-CSRF"
COOKIE_NAME = "__Secure-gm_session"
_CTRL = re.compile(r"[\x00-\x1f\x7f]")


def _clean(v, n):
    return _CTRL.sub("", v)[:n] if isinstance(v, str) else v


class ClientInfo(BaseModel):
    channel: Literal["android", "web"]
    app_version: str = ""
    os: str = ""
    device: str = ""

    @field_validator("app_version", mode="before")
    @classmethod
    def _v(cls, v): return _clean(v, 32)

    @field_validator("os", "device", mode="before")
    @classmethod
    def _o(cls, v): return _clean(v, 64)


class DocConsent(BaseModel):
    version: int
    sha256: str = Field(max_length=64)


class Consent(BaseModel):
    user_agreement: DocConsent
    privacy_policy: DocConsent


class RegisterReq(BaseModel):
    login_name: str = Field(max_length=128)
    password: str = Field(max_length=256)
    invite_code: Optional[str] = Field(default=None, max_length=64)
    consent: Consent
    client: ClientInfo


class LoginReq(BaseModel):
    login_name: str = Field(max_length=128)
    password: str = Field(max_length=256)
    client: ClientInfo
    evict_device_id: Optional[str] = Field(default=None, max_length=64)


class HeartbeatReq(BaseModel):
    client: ClientInfo


class PasswordReq(BaseModel):
    old_password: str = Field(max_length=256)
    new_password: str = Field(max_length=256)


class DeleteReq(BaseModel):
    password: str = Field(max_length=256)


class RecoverReq(BaseModel):
    login_name: str = Field(max_length=128)
    recovery_code: str = Field(max_length=64)
    new_password: str = Field(max_length=256)


class RedeemInviteReq(BaseModel):
    code: str = Field(min_length=1, max_length=64)


def client_ip(request: Request, trusted: tuple[str, ...]) -> str:
    peer = request.client.host if request.client else ""
    if peer in trusted:
        xff = request.headers.get("x-forwarded-for", "")
        last = xff.split(",")[-1].strip()
        try:
            return str(ipaddress.ip_address(last))
        except ValueError:
            pass
    return peer


def create_app(settings: Settings, *, clock=time.time, alerts: AlertSink | None = None,
               start_workers: bool = False, media_resolver=None, creator_lister=None,
               creator_resolver=None, creator_cookies=None, creator_pinned=None,
               qr_login=None) -> FastAPI:
    engine = make_engine(settings.database_path)
    # 管理台改过的 5 项运行上限：先落到 settings 上，各服务随后拿到的就是"当前值"。
    # 之后网页再改时由 /v2/admin/limits 就地更新同一个实例（见 limits.apply_live）。
    limits = LimitsStore(settings.limits_file)
    settings = limits.apply(settings)
    alerts = alerts or MailAlertSink(engine, settings, clock)
    migrate(engine, settings.database_path, settings.backup_dir, clock())
    legal = LegalStore(engine, settings.legal_dir, alerts, clock)
    legal.load_initial()  # 协议文件缺失/首部无法解析 → 抛错，拒绝启动
    hasher = PasswordHasher(settings.argon_memory_kib, settings.argon_iterations, settings.hash_concurrency)
    runtime = RuntimeStore(settings.runtime_file)
    release = ReleaseStore(settings.release_file)
    svc = AccountService(engine, settings, hasher, legal, runtime, clock)
    vault = CredentialVault(settings.credential_key, clock=clock)

    fb = FeedbackService(engine, settings, alerts, svc.audit, clock)
    app = FastAPI(title="GetMedia", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings, app.state.engine, app.state.svc = settings, engine, svc
    app.state.fb = fb
    app.state.legal, app.state.runtime, app.state.alerts, app.state.release = legal, runtime, alerts, release
    app.state.limits = limits
    app.state.vault = vault

    # ---------- 错误与通用头 ----------
    @app.exception_handler(ApiError)
    async def _api_error(_r, e: ApiError):
        return JSONResponse({"detail": e.detail, "code": e.code, **e.extra}, status_code=e.status, headers=e.headers)

    @app.exception_handler(RequestValidationError)
    async def _validation(_r, _e):
        return JSONResponse({"detail": "提交的内容格式不正确", "code": "validation_error"}, status_code=422)

    @app.exception_handler(StarletteHTTPException)
    async def _http(_r, e: StarletteHTTPException):
        text = {404: "未找到", 405: "不支持的请求方法"}.get(e.status_code, "请求失败")
        return JSONResponse({"detail": text, "code": f"http_{e.status_code}"}, status_code=e.status_code)

    @app.middleware("http")
    async def _headers(request: Request, call_next):
        resp = await call_next(request)
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        return resp

    # ---------- 依赖 ----------
    def ip_of(request: Request) -> str:
        return client_ip(request, settings.trusted_proxies)

    def auth(request: Request) -> AuthCtx:
        token = request.headers.get(SESSION_HEADER)
        via_cookie = False
        if not token:
            token, via_cookie = request.cookies.get(COOKIE_NAME), True
        if not token:
            raise ApiError(401, "unauthenticated", "请先登录")
        if via_cookie and request.method not in ("GET", "HEAD", "OPTIONS"):
            origin = request.headers.get("origin", "")
            host = request.headers.get("host", "")
            if not request.headers.get(CSRF_HEADER) or origin != f"https://{host}":
                raise ApiError(403, "csrf", "请求来源校验失败")
        ctx = svc.authenticate(token, ip_of(request))
        if ctx is None:
            raise ApiError(401, "unauthenticated", "登录已失效，请重新登录")
        return ctx

    def require_tier(*tiers: str):
        """路由级依赖：账号等级不在 tiers 内 → 403 并写审计。"""
        def dep(request: Request, ctx: AuthCtx = Depends(auth)) -> AuthCtx:
            if ctx.tier not in tiers:
                svc._audit_own("forbidden_tier", ctx.user_id, ip_of(request), request.url.path, f"need={'|'.join(tiers)}")
                raise ApiError(403, "forbidden_tier", "当前账号无权使用该功能")
            return ctx
        dep._required_tiers = tuple(tiers)  # type: ignore[attr-defined]
        return dep
    app.state.require_tier = require_tier

    def with_session(resp_body: dict, channel: str, response: Response) -> dict:
        """App 在响应体拿令牌；网页只通过 HttpOnly Cookie 持有，响应体不含令牌。"""
        sess = resp_body["session"]
        if channel == "web":
            response.set_cookie(COOKIE_NAME, sess.pop("token"), max_age=sess["expires_at"] - svc.now(), path=settings.cookie_path,
                                secure=True, httponly=True, samesite="strict")
        return resp_body

    # ---------- 路由 ----------
    @app.get("/health")
    def health():
        return {"ok": True}

    @app.get("/v2/config")
    def config():
        rt, rel = runtime.get(), release.get()
        # cache_ttl/quota 对公众可见：隐私说明与网页都要"读配置"，不能写死文案
        return {"registration_open": rt.registration_open, "invite_required": rt.invite_required,
                "maintenance": rt.maintenance, "min_version": rel["min_version"], "latest": rel["latest"],
                "server_time": svc.now(),
                "cache_ttl_seconds": settings.cache_ttl_seconds,
                "cache_quota_bytes": settings.cache_quota_bytes}

    @app.get("/v2/config/owner")
    def config_owner(_ctx: AuthCtx = Depends(require_tier(*FULL_TIERS))):
        """完整版/owner 网页专用：不放进公开 config，避免免费产物里出现这些字段。"""
        return {"cache_ttl_seconds": settings.cache_ttl_seconds,
                "cache_quota_bytes": settings.cache_quota_bytes,
                "archive_quota_bytes": settings.archive_quota_bytes,
                "creator": {"max_items": settings.creator_max_items, "max_start": settings.creator_max_start},
                "credential_vault": vault.available}

    @app.post("/v2/heartbeat", status_code=204)
    def heartbeat(req: HeartbeatReq, ctx: AuthCtx = Depends(auth)):
        svc.heartbeat(ctx, req.client)
        return Response(status_code=204)

    @app.post("/v2/feedback", status_code=201)
    async def feedback(request: Request, ctx: AuthCtx = Depends(auth), text: str = Form("", max_length=4000),
                       category: str = Form("other", max_length=32), contact: str = Form("", max_length=400),
                       diagnostics: str | None = Form(None, max_length=4000),
                       idempotency_key: str = Form("", max_length=128), images: list[UploadFile] = File(default=[])):
        blobs = []
        for up in images[:4]:  # 多读一张以便判定"超过 3 张"
            blobs.append(await up.read(MAX_IMAGE_BYTES + 1))
        import anyio
        fid = await anyio.to_thread.run_sync(lambda: fb.submit(
            ctx, ip_of(request), text_=text, category=category, contact=contact, diagnostics=diagnostics,
            idempotency_key=idempotency_key, images=blobs))
        return {"id": fid}

    @app.get("/v2/legal")
    def get_legal():
        return {"documents": legal.public()}

    @app.post("/account/register", status_code=201)
    def register(req: RegisterReq, request: Request, response: Response):
        out = svc.register(req, ip_of(request))
        return with_session(out, req.client.channel, response)

    @app.post("/account/login")
    def login(req: LoginReq, request: Request, response: Response):
        out = svc.login(req, ip_of(request))
        return with_session(out, req.client.channel, response)

    @app.post("/account/logout", status_code=204)
    def logout(request: Request, ctx: AuthCtx = Depends(auth)):
        svc.logout(ctx, ip_of(request), request.url.path)
        resp = Response(status_code=204)
        if ctx.channel == "web":
            resp.delete_cookie(COOKIE_NAME, path=settings.cookie_path, secure=True, httponly=True, samesite="strict")
        return resp

    @app.get("/account/me")
    def me(ctx: AuthCtx = Depends(auth)):
        return svc.me(ctx)

    @app.delete("/account/me")
    def delete_me(req: DeleteReq, request: Request, ctx: AuthCtx = Depends(auth)):
        at = svc.delete_account(ctx, req.password, ip_of(request), request.url.path)
        resp = JSONResponse({"delete_at": at})
        if ctx.channel == "web":
            resp.delete_cookie(COOKIE_NAME, path=settings.cookie_path, secure=True, httponly=True, samesite="strict")
        return resp

    @app.post("/account/consent", status_code=204)
    def consent(c: Consent, request: Request, ctx: AuthCtx = Depends(auth)):
        svc.consent(ctx, c, ip_of(request), request.url.path)
        return Response(status_code=204)

    @app.post("/account/recovery/ack", status_code=204)
    def recovery_ack(request: Request, ctx: AuthCtx = Depends(auth)):
        svc.recovery_ack(ctx, ip_of(request), request.url.path)
        return Response(status_code=204)

    @app.get("/account/devices")
    def devices(ctx: AuthCtx = Depends(auth)):
        return {"devices": svc.list_devices(ctx)}

    @app.post("/account/devices/revoke-others")
    def revoke_others(request: Request, ctx: AuthCtx = Depends(auth)):
        return {"revoked": svc.revoke_others(ctx, ip_of(request), request.url.path)}

    @app.delete("/account/devices/{device_id}", status_code=204)
    def revoke_device(device_id: str, request: Request, ctx: AuthCtx = Depends(auth)):
        svc.revoke_device(ctx, device_id, ip_of(request), request.url.path)
        return Response(status_code=204)

    @app.post("/account/password", status_code=204)
    def password(req: PasswordReq, request: Request, ctx: AuthCtx = Depends(auth)):
        svc.change_password(ctx, req.old_password, req.new_password, ip_of(request), request.url.path)
        return Response(status_code=204)

    @app.post("/account/recover")
    def recover(req: RecoverReq, request: Request):
        return svc.recover(req.login_name, req.recovery_code, req.new_password, ip_of(request))

    @app.post("/account/redeem-invite")
    def redeem_invite(req: RedeemInviteReq, request: Request, ctx: AuthCtx = Depends(auth)):
        return svc.redeem_invite(ctx, req.code, ip_of(request), request.url.path)

    # 曲库清单备份：走免费通道 + 登录态，所以只依赖 auth，不挂 owner 依赖（design §3.2）
    from .metadata_backup_api import register as register_metadata_backup
    register_metadata_backup(app, auth, engine, clock)

    # 媒体库 / 提取 / 媒体流（P2a）：全部 owner 级。
    # 先注册它：批量任务落盘要用这里的配额账本与媒体解析器（app.state.media/extractor）。
    from .media_api import register as register_media_routes
    media_store = register_media_routes(app, require_tier(*FULL_TIERS), engine, clock, resolver=media_resolver,
                                        admin_guard=require_tier("admin"))

    # 博主批量：只取列表，媒体仍由手机端提取，因此不需要任务表
    from . import creator_rt
    from .creator_api import register as register_creator_routes

    creator_rt.configure(settings)
    from .creator_jobs_api import register as register_creator_jobs
    # 批量任务先注册（预览要用它的扫描能力），再注册预览/上限
    creator_jobs = register_creator_jobs(app, require_tier(*FULL_TIERS), engine, clock,
                                        lister=creator_lister, resolver=creator_resolver,
                                        cookies=creator_cookies, pinned=creator_pinned,
                                        store=media_store, media_resolver=app.state.extractor)
    register_creator_routes(app, require_tier(*FULL_TIERS), engine, clock, jobs=creator_jobs)

    # 网页端裁剪（schema v25）：源可以是曲库条目，也可以是批量任务里的某一条；
    # 结果另存为 local 条目，或者覆盖源文件。放在批量之后注册——它复用批量的
    # 取流兜底（fetch_source_to），不另写一份"地址过期怎么办"。
    from .trim_api import register as register_trim_routes
    register_trim_routes(app, require_tier(*FULL_TIERS), engine, clock,
                         store=media_store, items=creator_jobs, resolver=app.state.extractor)

    # 网页端格式转换（schema v29）：本地上传 → 固定编码白名单 → 独立暂存目录。
    # 不建曲库条目、不碰配额账本；确认保存或 cache_ttl_seconds 到期即删。
    from .format_convert_api import register as register_convert_routes
    convert = register_convert_routes(app, require_tier(*FULL_TIERS), engine, clock,
                                      settings=settings)
    app.state.convert = convert

    # 反馈邮件箱（P5c）：唯一一条"跨账号读"的通道，只给管理员
    from .feedback_admin import register as register_feedback_admin
    register_feedback_admin(app, require_tier("admin"), engine, clock, audit=svc.audit)

    # 管理员后台（权限管理 / 邀请码）：全站唯一 admin 才能进
    from .admin_api import register as register_admin_routes
    register_admin_routes(app, require_tier("admin"), engine, svc, clock)

    # 概览页的 5 项运行上限：admin 且 login_name=luckyrichor 才能改，改完立即生效并落盘
    from .limits_api import register as register_limits_routes
    register_limits_routes(app, require_tier("admin"), engine, svc, limits, settings, clock)

    # 定时抓取（P2c）：每次触发只是建一个批量任务
    from .schedules_api import register as register_schedule_routes
    schedules = register_schedule_routes(app, require_tier(*FULL_TIERS), engine, clock, jobs=creator_jobs)

    # Agent（P2d）：没有模型时用确定性规则应答
    from .agent_api import register as register_agent_routes
    from .agent_keys import AgentKeyStore
    from .agent_model import ModelBrain
    # 模型是可选件：服务端没有 GETMEDIA_LLM_API_KEY / GETMEDIA_LLM_MODELS 时仍会构造客户端，
    # 但 ready=False——此时只有"用户自己的密钥"这条路线可用，服务端不发任何外网请求。
    agent_keys = AgentKeyStore(engine, vault, clock)
    agent_model = ModelBrain(settings, engine, clock, keys=agent_keys)
    register_agent_routes(app, require_tier(*FULL_TIERS), engine, clock, media=media_store,
                          creator_jobs=creator_jobs, brain=agent_model, model=agent_model,
                          keys=agent_keys, ip_of=ip_of)

    # 平台授权（P2e）：Cookie 加密入库 + Netscape 文件供平台适配器使用；扫码走平台登录二维码
    from .platform_auth_api import register as register_platform_auth
    register_platform_auth(app, require_tier(*FULL_TIERS), engine, clock, vault=vault, qr=qr_login)

    # 失败上报（P2f）：上报给所有登录账号（免费版也会提取失败），查询只给管理员（库维护页看板）
    from .diagnostics_api import register as register_diagnostics
    register_diagnostics(app, require_tier(*FULL_TIERS), engine, clock,
                         admin_guard=require_tier("admin"), report_guard=auth)

    # AI 重建（P2g）：只入队，执行在 getmedia-ai-worker
    from .recreations_api import register as register_recreations
    register_recreations(app, require_tier(*FULL_TIERS), engine, clock, media=media_store, audit=svc.audit)

    # Windows TTS：等级仍是 admin，另加登录名白名单；工作机接口不挂在这里（独立工厂）。
    from .tts_api import register as register_tts
    tts = register_tts(app, require_tier("admin"), clock)

    ops = Ops(engine, settings, fb, alerts, clock, media=media_store)
    app.state.ops = ops
    from .agent_tools import build_registry

    app.state.agent_runtime.registry = build_registry(app)
    bad = unprotected_routes(app)
    if bad:  # 默认拒绝：有未登记的路由则拒绝启动
        raise RuntimeError(f"以下路由既不在免费白名单、也未挂 owner 级依赖：{bad}")
    if start_workers:
        fb.start_worker()
        import threading

        def _ops_loop():
            while True:
                try:
                    ops.tick()
                except Exception as e:  # noqa: BLE001
                    log.error("ops tick error: %s", type(e).__name__)
                try:
                    schedules.tick()
                except Exception as e:  # noqa: BLE001
                    log.error("schedules tick error: %s", type(e).__name__)
                try:
                    # 缓存到期就该消失：不等到"空间不够"才清（曲库 1 天、批量暂存 7 天）
                    media_store.prune_cache()
                except Exception as e:  # noqa: BLE001
                    log.error("prune cache error: %s", type(e).__name__)
                try:
                    # 到期降级与邀请码清理：让库里账实一致（读路径本来就即时降级）
                    svc.sweep_expired_tiers()
                    svc.sweep_invites()
                except Exception as e:  # noqa: BLE001
                    log.error("tier sweep error: %s", type(e).__name__)
                try:
                    # TTS：租约超时和到期暂存
                    tts.sweep()
                except Exception as e:  # noqa: BLE001
                    log.error("tts sweep error: %s", type(e).__name__)
                time.sleep(3600)
        threading.Thread(target=_ops_loop, name="ops", daemon=True).start()

        def _convert_cleanup_loop():
            while True:
                time.sleep(60)
                try:
                    convert.sweep()
                except Exception:
                    log.exception("Format conversion cache sweep failed")
        threading.Thread(target=_convert_cleanup_loop, name="convert-cleanup", daemon=True).start()

    return app
