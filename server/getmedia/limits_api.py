"""概览页那 5 项运行上限的读写接口（内部路径 ``/v2/admin/limits``）。

权限是 **admin 等级 + 指定登录名**（与语音合成同一条规则）：``require_tier("admin")``
作为嵌套依赖，登录名在 guard 里再核一次。等级不是 admin 的账号连 403 的文案都拿不到
更多信息——与其它管理接口一致。

写操作是**部分更新**：请求里只带要改的字段，没带的保持原值。校验失败回 422 + 一句
能直接显示的中文（区间口径由 ``limits.SPECS`` 提供，前端不另写一套）。
保存成功后：先落 ``limits.json``（重启仍然有效），再就地改共享的 ``Settings``，
所以配额、缓存时长、批量上限在下一个请求就按新值算。
"""
from __future__ import annotations

from fastapi import Depends, FastAPI, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy.engine import Engine

from .errors import ApiError
from .limits import SPECS, LimitsStore, apply_live, current_values, ranges
from .service import AccountService

#: 与语音合成一致：唯一管理员账号。等级另由 require_tier("admin") 保证。
LIMITS_LOGIN = "luckyrichor"


class LimitsPatch(BaseModel):
    """只认这几项；`None` = 这次不改这一项。"""

    model_config = ConfigDict(extra="forbid")
    cache_ttl_seconds: int | None = None
    cache_quota_bytes: int | None = None
    archive_quota_bytes: int | None = None
    creator_max_items: int | None = None
    creator_max_start: int | None = None
    llm_daily_cap: int | None = None


def register(app: FastAPI, guard, engine: Engine, svc: AccountService,
             store: LimitsStore, settings, clock=None) -> None:
    def limits_guard(ctx=Depends(guard)):
        if (ctx.login_name or "").strip().lower() != LIMITS_LOGIN:
            raise ApiError(403, "forbidden", "当前账号无权修改这些设置")
        return ctx

    limits_guard._required_tiers = ("admin",)  # type: ignore[attr-defined]

    def snapshot() -> dict:
        return {"values": current_values(settings), "ranges": ranges(),
                # 哪些项是网页改过的（其余来自环境变量）；界面上用来提示"以网页为准"
                "overrides": sorted(store.load())}

    @app.get("/v2/admin/limits")
    def get_limits(_ctx=Depends(limits_guard)):
        return snapshot()

    @app.put("/v2/admin/limits")
    def put_limits(req: LimitsPatch, request: Request, ctx=Depends(limits_guard)):
        patch = {k: v for k, v in req.model_dump().items() if v is not None}
        if not patch:
            raise ApiError(422, "empty_patch", "没有要修改的项")
        for spec in SPECS:
            if spec.field not in patch:
                continue
            problem = spec.problem(patch[spec.field])
            if problem:
                raise ApiError(422, "invalid_limit", problem)
        try:
            store.save(patch, updated_by=ctx.login_name)
        except OSError as exc:  # 磁盘只读/满：不要假装改成功了
            raise ApiError(503, "limits_unwritable", "服务器无法写入设置文件，本次修改没有生效") from exc
        apply_live(settings, patch)
        with engine.begin() as c:
            svc.audit(c, "admin_limits_update", ctx.user_id, request.client.host if request.client else "",
                      request.url.path, ",".join(f"{k}={v}" for k, v in sorted(patch.items())))
        return snapshot()
