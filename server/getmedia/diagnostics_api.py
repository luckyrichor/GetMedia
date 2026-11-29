"""失败上报的 HTTP 层（P2f）。"""
from __future__ import annotations

from fastapi import Depends, Query
from pydantic import BaseModel, ConfigDict, Field

from .diagnostics import DiagnosticsService, ReportError
from .errors import ApiError
from .service import AuthCtx


class ReportBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    platform: str = Field(max_length=32)
    video_id: str = Field(max_length=64)
    stage: str = Field("extract", max_length=32)
    error_code: str = Field(max_length=64)
    detail: str = Field("", max_length=2000)
    client_version: str = Field("", max_length=32)
    track_id: int | None = None


def register(app, guard, engine, clock, *, admin_guard=None) -> DiagnosticsService:
    """上报给完整版（手机端要能回传）；查询只给管理员，且是跨账号口径。

    查询侧传 ``user_id=None``：运营打开库维护页要看的是"全站失败长什么样"，
    只筛自己那份等于什么都看不见。普通账号根本进不来（403），所以不存在越权读。
    """
    service = DiagnosticsService(engine, app.state.settings, clock)
    admin = admin_guard or guard
    app.state.diagnostics = service

    @app.post("/v2/diagnostics/extractions", status_code=201)
    def report(body: ReportBody, ctx: AuthCtx = Depends(guard)):
        return service.record(ctx.user_id, platform=body.platform, video_id=body.video_id,
                              stage=body.stage, error_code=body.error_code, detail=body.detail,
                              client_version=body.client_version, track_id=body.track_id)

    @app.get("/v2/diagnostics/extractions")
    def list_reports(limit: int = Query(100, ge=1, le=500), platform: str | None = None,
                     _ctx: AuthCtx = Depends(admin)):
        return {"reports": service.list(None, limit=limit, platform=platform)}

    @app.get("/v2/diagnostics/extractions/{report_id}")
    def get_report(report_id: str, _ctx: AuthCtx = Depends(admin)):
        try:
            return service.get(None, int(report_id))
        except (ValueError, ReportError) as exc:
            if isinstance(exc, ReportError):
                raise ApiError(exc.status, exc.code, exc.detail) from exc
            raise ApiError(404, "report_not_found", "上报记录不存在") from None

    @app.get("/v2/diagnostics/summary")
    def summary(days: int = Query(7, ge=1, le=90), _ctx: AuthCtx = Depends(admin)):
        return {"days": days, "groups": service.summary(None, days)}

    return service


__all__ = ["register", "ReportBody"]
