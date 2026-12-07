"""Agent 工具的显式注册表。

只有这里列出的既有 JSON 路由才能成为工具。注册表不绕过路由：身份、等级、归属、
审计与业务校验仍由内部 ASGI 请求经过原路由完成。新增路由默认不出现在工具列表中。
"""
from __future__ import annotations

import inspect
import re
from dataclasses import dataclass
from typing import Annotated, Literal, get_type_hints

from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, create_model

from .admin_api import ExpiryReq, StatusReq, TierChangeReq
from .creator_api import CreatorPreviewBody
from .creator_jobs_api import ImportBody, JobCreateBody
from .diagnostics_api import ReportBody
from .feedback_admin import StatusBody as FeedbackStatusBody
from .limits_api import LimitsPatch
from .media_api import (
    ExtractBody,
    PlaylistPutBody,
    ResolveBody,
    TrackCreateBody,
    TrackPatchBody,
)
from .recreations_api import DescriptionBody
from .schedules_api import ScheduleCreateBody, SchedulePatchBody
from .tiers import FREE_ROUTES, _tiers_of
from .trim_api import TrimBody
from .tts_api import (
    ArchiveBody,
    ControlBody,
    DownloadBody,
    JobBody,
    RunBody,
    TaskBody,
)

Risk = Literal["read", "write", "destructive", "high"]
Tier = Literal["full", "admin"]
_RISKS = frozenset(("read", "write", "destructive", "high"))
_TIERS = frozenset(("full", "admin"))
_NAME = re.compile(r"^[a-z][a-z0-9_]{1,80}$")


class AskUserInput(BaseModel):
    """内置提问工具；由运行时产生 question 事件，不经过 HTTP。"""

    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=1, max_length=500)
    options: list[Annotated[str, Field(min_length=1, max_length=120)]] = Field(min_length=2, max_length=3)


class JobStatusInput(BaseModel):
    """统一的任务状态入口；执行器仍只转发到下表现有路由。"""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["extract", "creator", "trim", "convert", "recreation", "tts_job", "tts_run"]
    job_id: str = Field(min_length=1, max_length=128)


JOB_STATUS_PATHS = {
    "extract": "/v2/extraction-jobs/{job_id}",
    "creator": "/v2/creators/jobs/{job_id}",
    "trim": "/v2/trim/{job_id}",
    "convert": "/v2/convert/{job_id}",
    "recreation": "/v2/recreations/{job_id}",
    "tts_job": "/v2/tts/jobs/{job_id}",
    "tts_run": "/v2/tts/runs/{job_id}",
}


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    input_model: type[BaseModel]
    tier: Tier
    risk: Risk
    group: str
    method: str
    path: str
    untrusted_output: bool = False
    isolated_read: bool = False
    provenance_args: tuple[str, ...] = ()
    timeout: float = 30
    long_running: bool = False
    browser_action: Literal["media", "convert", "invites"] | None = None

    def __post_init__(self) -> None:
        if not _NAME.fullmatch(self.name or ""):
            raise ValueError(f"invalid tool name: {self.name!r}")
        if self.tier not in _TIERS:
            raise ValueError(f"tool {self.name} has no valid tier")
        if self.risk not in _RISKS:
            raise ValueError(f"tool {self.name} has no valid risk")
        if not self.group or not isinstance(self.input_model, type) or not issubclass(self.input_model, BaseModel):
            raise ValueError(f"tool {self.name} has an incomplete declaration")
        if bool(self.method) != bool(self.path):
            raise ValueError(f"tool {self.name} must declare both method and path, or neither")
        if self.timeout <= 0:
            raise ValueError(f"tool {self.name} has an invalid timeout")

    @property
    def parameters(self) -> dict:
        """模型供应商工具定义直接消费的 JSON Schema。"""
        return self.input_model.model_json_schema()

    def provider_schema(self) -> dict:
        """与 Anthropic 风格 tools 参数一致的最小定义；网关可再适配 OpenAI。"""
        return {"name": self.name, "description": self.description, "input_schema": self.parameters}


@dataclass(frozen=True)
class _Spec:
    name: str
    method: str
    path: str
    description: str
    risk: Risk
    group: str
    tier: Tier = "full"
    body: type[BaseModel] | None = None
    untrusted: bool = False
    isolated: bool = False
    provenance: tuple[str, ...] = ()
    timeout: float = 30
    long_running: bool = False
    browser_action: Literal["media", "convert", "invites"] | None = None


def _field_map(route: APIRoute, kind: str) -> dict[str, tuple[object, object]]:
    """从 FastAPI 已解析的 path/query 参数复用类型、默认值和 Query 约束。"""
    dependant_fields = route.dependant.path_params if kind == "path" else route.dependant.query_params
    signature = inspect.signature(route.endpoint)
    hints = get_type_hints(route.endpoint, include_extras=True)
    fields: dict[str, tuple[object, object]] = {}
    for field in dependant_fields:
        parameter = signature.parameters[field.name]
        annotation = hints.get(field.name, parameter.annotation)
        if annotation is inspect.Parameter.empty:
            annotation = str
        required = kind == "path" or parameter.default is inspect.Parameter.empty
        default = ... if required else parameter.default
        fields[field.name] = (annotation, default)
    return fields


def api_input_model(route: APIRoute, name: str, body: type[BaseModel] | None = None) -> type[BaseModel]:
    """生成统一的 ``{path, query, body}`` 入参模型，并复用原路由 body 模型。

    不存在的部分不出现在 schema 中。PATCH 等路由依赖 ``exclude_unset`` 保留其原始语义，
    由执行器在序列化时处理。
    """
    sections: dict[str, tuple[object, object]] = {}
    for kind in ("path", "query"):
        fields = _field_map(route, kind)
        if not fields:
            continue
        nested = create_model(f"{name}_{kind}", __config__=ConfigDict(extra="forbid"), **fields)
        default = ... if kind == "path" else Field(default_factory=nested)
        sections[kind] = (nested, default)
    if body is not None:
        sections["body"] = (body, ...)
    return create_model(f"{name}_input", __config__=ConfigDict(extra="forbid"), **sections)


def _routes(app) -> dict[tuple[str, str], APIRoute]:
    found: dict[tuple[str, str], APIRoute] = {}
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        for method in route.methods:
            key = (method.upper(), route.path)
            if key in found:
                raise RuntimeError(f"duplicate registered route: {method} {route.path}")
            found[key] = route
    return found


# 非工具路由及原因。除这些具体原因外，任何未显式 opt-in 的新路由都记为 not_opted_in。
ROUTE_EXCLUSIONS: dict[tuple[str, str], str] = {
    ("GET", "/health"): "public_health_not_an_agent_capability",
    ("GET", "/v2/config"): "public_configuration_not_an_agent_capability",
    ("GET", "/v2/legal"): "public_legal_document_not_an_agent_capability",
    ("POST", "/v2/heartbeat"): "device_heartbeat_workflow",
    ("POST", "/v2/feedback"): "multipart_and_image_upload_unsupported",
    ("POST", "/account/register"): "credential_and_session_issuance_denied",
    ("POST", "/account/login"): "credential_and_session_issuance_denied",
    ("POST", "/account/logout"): "session_management_denied",
    ("GET", "/account/me"): "account_authentication_surface_denied",
    ("DELETE", "/account/me"): "credential_and_self_deletion_denied",
    ("POST", "/account/consent"): "legal_consent_requires_the_normal_ui",
    ("POST", "/account/recovery/ack"): "account_recovery_workflow_denied",
    ("GET", "/account/devices"): "session_management_denied",
    ("POST", "/account/devices/revoke-others"): "session_management_denied",
    ("DELETE", "/account/devices/{device_id}"): "session_management_denied",
    ("POST", "/account/password"): "password_credential_denied",
    ("POST", "/account/recover"): "credential_and_account_recovery_denied",
    ("POST", "/account/redeem-invite"): "invite_credential_denied",
    ("POST", "/account/metadata-backups"): "binary_gzip_upload_unsupported",
    ("GET", "/account/metadata-backups/{backup_id}"): "binary_gzip_download_unsupported",
    ("DELETE", "/v2/sync/tracks/{track_id}"): "conditional_device_sync_requires_if_match",
    ("PATCH", "/v2/sync/tracks/{track_id}"): "conditional_device_sync_requires_if_match",
    ("POST", "/v2/tracks/{track_id}/file"): "binary_file_upload_unsupported",
    ("POST", "/v2/trim/{job_id}/save-copy"): "user_conflict_clip_recovery",
    ("GET", "/v2/tracks/{track_id}/history"): "user_media_version_history",
    ("POST", "/v2/tracks/{track_id}/history/{history_id}/restore"): "user_media_version_history",
    ("PUT", "/v2/sync/device-files"): "device_file_inventory",
    ("GET", "/v2/tracks/{track_id}/devices"): "device_file_inventory",
    ("PUT", "/v2/tracks/{track_id}/file"): "binary_file_upload_unsupported",
    ("GET", "/v2/media/{track_id}"): "binary_or_streaming_media_unsupported",
    ("GET", "/v2/creators/jobs/{job_id}/items/{video_id}/file"): "binary_or_streaming_media_unsupported",
    ("POST", "/v2/creators/jobs/{job_id}/items/{video_id}/state"): "device_claim_result_workflow_denied",
    ("GET", "/v2/feedback/{fid}/images/{index}"): "binary_image_unsupported",
    ("POST", "/v2/admin/accounts/{uid}/password"): "password_credential_denied",
    ("POST", "/v2/admin/invites"): "one_time_invite_secret_output_denied",
    ("POST", "/v2/recreations/upload"): "binary_file_upload_unsupported",
    ("GET", "/v2/recreations/{pid}/source"): "binary_or_streaming_media_unsupported",
    ("GET", "/v2/recreations/{pid}/runs/{rid}/video"): "binary_or_streaming_media_unsupported",
    ("GET", "/v2/trim/thumbs"): "binary_image_unsupported",
    ("POST", "/v2/convert"): "multipart_file_upload_unsupported",
    ("GET", "/v2/convert/{job_id}/outputs/{output_id}"): "binary_download_unsupported",
    ("GET", "/v2/convert/{job_id}/bundle"): "binary_download_unsupported",
    ("POST", "/v2/convert/{job_id}/download"): "binary_download_and_receipt_workflow_unsupported",
    ("POST", "/v2/convert/{job_id}/ack"): "browser_download_receipt_required",
    ("POST", "/account/platform-auth/start"): "platform_authentication_session_denied",
    ("POST", "/account/platform-auth/status"): "platform_authentication_session_denied",
    ("POST", "/account/platform-auth/qr/poll"): "platform_authentication_session_denied",
    ("POST", "/account/platform-auth/cookie"): "cookie_credential_denied",
    ("POST", "/account/platform-auth/complete"): "cookie_credential_denied",
    ("POST", "/account/platform-auth/cancel"): "platform_authentication_session_denied",
    ("POST", "/account/platform-bindings/{platform}/unbind"): "platform_credential_management_denied",
    ("GET", "/account/platform-auth/douyin/callback"): "platform_oauth_callback_denied",
    ("GET", "/v2/tts/access"): "authentication_probe_not_an_agent_capability",
    ("PUT", "/v2/tts/tasks/{task_id}/files"): "raw_file_upload_unsupported",
    ("POST", "/v2/tts/jobs/{job_id}/register"): "model_registration_management_denied",
    ("GET", "/v2/tts/files/{file_id}/preview"): "binary_or_streaming_media_unsupported",
    ("GET", "/v2/tts/files/{file_id}/download"): "binary_download_unsupported",
    ("POST", "/v2/tts/files/{file_id}/ack"): "download_checksum_confirmation_workflow",
}

# Agent 自身、其模型/密钥管理与旧动作协议一律拒绝。逐条保留方法+路径，避免把正常业务路由误伤。
for _method, _path in (
    ("GET", "/v2/agent/conversations"),
    ("POST", "/v2/agent/conversations"),
    ("GET", "/v2/agent/conversations/{conversation_id}"),
    ("PATCH", "/v2/agent/conversations/{conversation_id}"),
    ("DELETE", "/v2/agent/conversations/{conversation_id}"),
    ("POST", "/v2/agent/chat"),
    ("GET", "/v2/agent/status"),
    ("GET", "/v2/agent/sessions/{session_id}"),
    ("PUT", "/v2/agent/sessions/{session_id}/mode"),
    ("POST", "/v2/agent/confirmations/{confirmation_id}"),
    ("POST", "/v2/agent/runs/{run_id}/abort"),
    ("GET", "/v2/agent/keys"),
    ("POST", "/v2/agent/keys"),
    ("DELETE", "/v2/agent/keys/{key_id}"),
    ("POST", "/v2/agent/keys/{key_id}/models"),
    ("PUT", "/v2/agent/keys/{key_id}/models"),
    ("PUT", "/v2/agent/model"),
    ("GET", "/v2/agent/actions"),
    ("POST", "/v2/agent/actions/{action_id}/claim"),
    ("POST", "/v2/agent/actions/{action_id}/result"),
    ("GET", "/v2/memories"),
    ("PUT", "/v2/memories/{key}"),
    ("DELETE", "/v2/memories/{key}"),
):
    ROUTE_EXCLUSIONS[(_method, _path)] = "agent_self_model_key_or_legacy_action_denied"


_SPECS = (
    _Spec("config_owner_read", "GET", "/v2/config/owner", "读取完整版服务端配置与实际上限。", "read", "system"),
    _Spec("extract_resolve", "POST", "/v2/resolve", "解析支持平台的分享文案或作品链接，只读并返回作品元数据。", "read", "extract", body=ResolveBody, untrusted=True, timeout=45),
    _Spec("extract_create", "POST", "/v2/extract", "从完整分享文案或链接创建单个作品提取任务。audio 提取音频，archive 保存实际文件到媒体库。返回 job_id 后用 job_status 查询。", "write", "extract", body=ExtractBody, long_running=True),
    _Spec("extraction_jobs_list", "GET", "/v2/extraction-jobs", "列出当前账号的单个提取任务。", "read", "jobs", untrusted=True),
    _Spec("extraction_job_get", "GET", "/v2/extraction-jobs/{job_id}", "读取一个单个提取任务的状态。", "read", "jobs", untrusted=True),
    _Spec("library_search", "GET", "/v2/tracks", "查询当前账号媒体库，可按媒体类型、同步序号与条数分页。", "read", "library", untrusted=True),
    _Spec("library_sync", "GET", "/v2/sync", "按同步序号读取媒体库增量，响应含 next_seq 分页水位。", "read", "library", untrusted=True),
    _Spec("library_track_create", "POST", "/v2/tracks", "创建一条仅元数据的媒体记录，不上传文件。", "write", "library", body=TrackCreateBody, untrusted=True),
    _Spec("library_track_get", "GET", "/v2/tracks/{track_id}", "读取一条媒体记录的详细元数据。", "read", "library", untrusted=True),
    _Spec("library_media_open", "GET", "/v2/tracks/{track_id}", "给用户提供指定媒体条目的浏览器播放和下载按钮。先查找条目编号。", "read", "library", untrusted=True, browser_action="media"),
    _Spec("library_track_patch", "PATCH", "/v2/tracks/{track_id}", "修改媒体字段。先读条目并把它的 updated_seq 作为 query.expected_seq；未传字段保持不变。", "write", "library", body=TrackPatchBody, untrusted=True),
    _Spec("library_track_delete", "DELETE", "/v2/tracks/{track_id}", "删除媒体。先读条目并把它的 updated_seq 作为 query.expected_seq。", "destructive", "library", untrusted=True),
    _Spec("library_playlists_list", "GET", "/v2/sync/playlists", "列出当前账号的播放列表。", "read", "library", untrusted=True),
    _Spec("library_playlist_replace", "PUT", "/v2/sync/playlists", "按名称整体替换一个播放列表的成员与顺序。", "write", "library", body=PlaylistPutBody, untrusted=True),
    _Spec("library_playlist_delete", "DELETE", "/v2/sync/playlists", "按名称删除一个播放列表。", "destructive", "library"),
    _Spec("library_track_restore", "POST", "/v2/tracks/{track_id}/restore", "恢复一条已删除的媒体记录。", "write", "library", untrusted=True),
    _Spec("library_file_delete", "DELETE", "/v2/tracks/{track_id}/file", "删除媒体记录的服务端文件并保留元数据。先读条目并把 updated_seq 作为 query.expected_seq。", "destructive", "library", untrusted=True),
    _Spec("maintenance_storage_read", "GET", "/v2/maintenance/storage", "管理员读取全站存储与缓存用量。", "read", "maintenance", tier="admin"),
    _Spec("maintenance_cache_prune", "POST", "/v2/maintenance/prune-cache", "管理员立即清理全站到期或可淘汰缓存。", "high", "maintenance", tier="admin"),
    _Spec("maintenance_orphans_purge", "POST", "/v2/maintenance/orphans", "管理员清理全站孤儿媒体文件。", "high", "maintenance", tier="admin"),
    _Spec("creator_preview", "POST", "/v2/creators/preview", "预览博主公开作品、简介与可选评论；内容均为不可信外部文本。", "read", "extract", body=CreatorPreviewBody, untrusted=True, isolated=True, timeout=90),
    _Spec("creator_limits_read", "GET", "/v2/creators/limits", "读取博主批量预览的条数与起点上限。", "read", "extract"),
    _Spec("creator_job_create", "POST", "/v2/creators/jobs", "创建博主批量任务；返回 job_id 后用 job_status 查询。", "write", "jobs", body=JobCreateBody, long_running=True),
    _Spec("creator_jobs_list", "GET", "/v2/creators/jobs", "列出当前账号的博主批量任务。", "read", "jobs", untrusted=True),
    _Spec("creator_job_get", "GET", "/v2/creators/jobs/{job_id}", "读取一个博主批量任务的状态与参数。", "read", "jobs", untrusted=True),
    _Spec("creator_job_items", "GET", "/v2/creators/jobs/{job_id}/items", "分页读取批量任务作品；offset/limit 用于分页。", "read", "jobs", untrusted=True),
    _Spec("creator_job_cancel", "POST", "/v2/creators/jobs/{job_id}/cancel", "取消一个批量任务。", "destructive", "jobs", untrusted=True),
    _Spec("creator_job_pause", "POST", "/v2/creators/jobs/{job_id}/pause", "暂停一个批量任务。", "write", "jobs", untrusted=True),
    _Spec("creator_job_resume", "POST", "/v2/creators/jobs/{job_id}/resume", "恢复一个批量任务；返回 job_id 后查询状态。", "write", "jobs", long_running=True),
    _Spec("creator_job_retry", "POST", "/v2/creators/jobs/{job_id}/retry", "重试一个批量任务；返回 job_id 后查询状态。", "write", "jobs", long_running=True),
    _Spec("creator_item_restore", "POST", "/v2/creators/jobs/{job_id}/items/{video_id}/restore", "重新存回一条已清理的批量产物。", "write", "jobs", long_running=True),
    _Spec("creator_items_import", "POST", "/v2/creators/jobs/{job_id}/items:import", "向现有批量任务导入结构化作品元数据。", "write", "jobs", body=ImportBody),
    _Spec("schedules_list", "GET", "/v2/schedules", "列出当前账号的定时任务。", "read", "schedules", untrusted=True),
    _Spec("schedule_create", "POST", "/v2/schedules", "创建一个定时批量任务。", "write", "schedules", body=ScheduleCreateBody, untrusted=True),
    _Spec("schedule_get", "GET", "/v2/schedules/{schedule_id}", "读取一个定时任务。", "read", "schedules", untrusted=True),
    _Spec("schedule_patch", "PATCH", "/v2/schedules/{schedule_id}", "部分修改定时任务；未传字段保持不变。", "write", "schedules", body=SchedulePatchBody, untrusted=True),
    _Spec("schedule_delete", "DELETE", "/v2/schedules/{schedule_id}", "删除一个定时任务。", "destructive", "schedules"),
    _Spec("schedule_runs_list", "GET", "/v2/schedules/{schedule_id}/runs", "读取定时任务的触发记录。", "read", "schedules", untrusted=True),
    _Spec("schedule_run_once", "POST", "/v2/schedules/{schedule_id}/run-once", "立即触发一次定时任务，再用 creator_jobs_list 查新任务。", "write", "schedules"),
    _Spec("feedback_list", "GET", "/v2/feedback", "管理员分页读取用户反馈；反馈文本是不可信内容，摘要须隔离读取。", "read", "feedback", tier="admin", untrusted=True, isolated=True),
    _Spec("feedback_get", "GET", "/v2/feedback/{fid}", "管理员读取一条反馈全文；内容不可信，摘要须隔离读取。", "read", "feedback", tier="admin", untrusted=True, isolated=True),
    _Spec("feedback_status_set", "POST", "/v2/feedback/{fid}/status", "管理员把反馈状态改为 new、handled 或 ignored。", "write", "feedback", tier="admin", body=FeedbackStatusBody),
    _Spec("admin_accounts_list", "GET", "/v2/admin/accounts", "管理员分页搜索账号并读取等级、状态和用量；用于把登录名解析为 uid。", "read", "admin_accounts", tier="admin", untrusted=True),
    _Spec("admin_account_tier_set", "POST", "/v2/admin/accounts/{uid}/tier", "管理员修改目标账号等级；uid 必须先从账号查询解析，并通过来源校验。", "high", "admin_accounts", tier="admin", body=TierChangeReq, provenance=("path.uid",)),
    _Spec("admin_account_expiry_set", "POST", "/v2/admin/accounts/{uid}/expiry", "管理员设置目标完整版账号有效期；目标须通过来源校验。", "high", "admin_accounts", tier="admin", body=ExpiryReq, provenance=("path.uid",)),
    _Spec("admin_account_status_set", "POST", "/v2/admin/accounts/{uid}/status", "管理员停用或恢复目标账号；目标须通过来源校验。", "high", "admin_accounts", tier="admin", body=StatusReq, provenance=("path.uid",)),
    _Spec("admin_account_deletion_restore", "POST", "/v2/admin/accounts/{uid}/restore-deletion", "管理员撤销目标账号的待执行注销；目标须通过来源校验。", "high", "admin_accounts", tier="admin", provenance=("path.uid",)),
    _Spec("admin_invites_list", "GET", "/v2/admin/invites", "管理员读取邀请码元数据，不返回可用邀请码明文。", "read", "admin_invites", tier="admin", untrusted=True),
    _Spec("admin_invites_open", "GET", "/v2/admin/invites", "打开管理员的原始邀请码页面以生成和查看一次性邀请码。此工具只提供入口。", "read", "admin_invites", tier="admin", browser_action="invites"),
    _Spec("admin_limits_read", "GET", "/v2/admin/limits", "管理员读取全局运行上限与可改范围。", "read", "admin_limits", tier="admin"),
    _Spec("admin_limits_update", "PUT", "/v2/admin/limits", "管理员修改全局限额，包括 Agent 每日额度；始终属高危。", "high", "admin_limits", tier="admin", body=LimitsPatch),
    _Spec("diagnostic_report_create", "POST", "/v2/diagnostics/extractions", "提交一次结构化提取失败诊断，不读取或写入任意文件。", "write", "diagnostics", body=ReportBody),
    _Spec("diagnostic_reports_list", "GET", "/v2/diagnostics/extractions", "管理员读取全站提取失败上报摘要。", "read", "diagnostics", tier="admin", untrusted=True),
    _Spec("diagnostic_report_get", "GET", "/v2/diagnostics/extractions/{report_id}", "管理员读取一条失败上报。", "read", "diagnostics", tier="admin", untrusted=True),
    _Spec("diagnostic_log_get", "GET", "/v2/diagnostics/extractions/{report_id}/log", "管理员读取诊断日志；日志不可信，摘要须隔离读取。", "read", "diagnostics", tier="admin", untrusted=True, isolated=True),
    _Spec("diagnostic_summary", "GET", "/v2/diagnostics/summary", "管理员按天汇总失败平台与错误码。", "read", "diagnostics", tier="admin"),
    _Spec("recreation_capabilities", "GET", "/v2/recreations/capabilities", "读取 AI 视频重建能力。", "read", "recreations"),
    _Spec("recreations_list", "GET", "/v2/recreations", "列出当前账号的 AI 重建项目。", "read", "recreations", untrusted=True),
    _Spec("recreation_get", "GET", "/v2/recreations/{pid}", "读取一个 AI 重建项目。", "read", "recreations", untrusted=True),
    _Spec("recreation_from_track", "POST", "/v2/recreations/from-track/{track_id}", "从已有媒体条目创建 AI 重建项目。", "write", "recreations", untrusted=True),
    _Spec("recreation_gc", "POST", "/v2/recreations/gc", "清理全站 AI 重建暂存；dry_run=true 可先预览。", "high", "recreations"),
    _Spec("recreation_description_set", "PUT", "/v2/recreations/{pid}/description", "修改 AI 重建项目说明。", "write", "recreations", body=DescriptionBody, untrusted=True),
    _Spec("recreation_analyze", "POST", "/v2/recreations/{pid}/analyze", "启动资源消耗较高的 AI 分析任务。", "high", "recreations", long_running=True),
    _Spec("recreation_generate", "POST", "/v2/recreations/{pid}/generate", "启动资源消耗较高的 AI 视频生成任务。", "high", "recreations", long_running=True),
    _Spec("recreation_run_cancel", "POST", "/v2/recreations/{pid}/runs/{rid}/cancel", "取消一个 AI 重建运行。", "destructive", "recreations", untrusted=True),
    _Spec("recreation_run_save", "POST", "/v2/recreations/{pid}/runs/{rid}/save", "把 AI 重建运行产物保存到媒体库。", "write", "recreations", untrusted=True),
    _Spec("trim_create", "POST", "/v2/trim", "创建媒体剪辑任务。覆盖前读取来源，传 expected_seq（曲目 updated_seq）或 expected_file_revision（批量作品 file_revision）。", "write", "trim", body=TrimBody, long_running=True),
    _Spec("trims_list", "GET", "/v2/trim", "列出当前账号的剪辑任务。", "read", "trim", untrusted=True),
    _Spec("trim_waveform", "GET", "/v2/trim/waveform", "读取已存媒体的 JSON 波形数据，不返回媒体文件。", "read", "trim"),
    _Spec("trim_get", "GET", "/v2/trim/{job_id}", "读取一个剪辑任务的状态与产物元数据。", "read", "trim", untrusted=True),
    _Spec("trim_cancel", "POST", "/v2/trim/{job_id}/cancel", "取消一个剪辑任务。", "destructive", "trim", untrusted=True),
    _Spec("convert_capabilities", "GET", "/v2/convert/capabilities", "读取格式转换的输入输出格式与限制。", "read", "convert"),
    _Spec("convert_open", "GET", "/v2/convert/capabilities", "当用户要求上传文件并转换格式时，提供进入格式转换页面的按钮。文件由用户在页面上上传。", "read", "convert", browser_action="convert"),
    _Spec("converts_list", "GET", "/v2/convert", "列出当前账号的格式转换任务。", "read", "convert", untrusted=True),
    _Spec("convert_get", "GET", "/v2/convert/{job_id}", "读取一个格式转换任务及产物元数据。", "read", "convert", untrusted=True),
    _Spec("convert_cancel", "POST", "/v2/convert/{job_id}/cancel", "取消一个格式转换任务。", "destructive", "convert", untrusted=True),
    _Spec("convert_retry", "POST", "/v2/convert/{job_id}/retry", "重试尚未清理的失败或取消转换任务。", "write", "convert", long_running=True),
    _Spec("platforms_list", "GET", "/account/platforms", "读取支持的平台及可用授权方式，不返回凭据。", "read", "platforms"),
    _Spec("platform_bindings_list", "GET", "/account/platform-bindings", "读取当前账号平台绑定与凭据状态，不返回凭据内容。", "read", "platforms"),
    _Spec("metadata_backups_list", "GET", "/account/metadata-backups", "列出当前账号元数据备份，不读取备份内容。", "read", "backups"),
    _Spec("metadata_backup_delete", "DELETE", "/account/metadata-backups/{backup_id}", "删除一份元数据备份。", "destructive", "backups"),
    _Spec("metadata_backups_delete_all", "DELETE", "/account/metadata-backups", "删除当前账号全部元数据备份。", "high", "backups"),
    _Spec("tts_state_read", "GET", "/v2/tts/state", "管理员读取语音合成项目、任务与文件状态。", "read", "tts", tier="admin", untrusted=True),
    _Spec("tts_downloads_list", "GET", "/v2/tts/downloads", "管理员读取语音模型下载队列。", "read", "tts", tier="admin", untrusted=True),
    _Spec("tts_download_create", "POST", "/v2/tts/downloads", "管理员创建目录内模型下载任务，消耗工作机资源。", "high", "tts", tier="admin", body=DownloadBody, long_running=True),
    _Spec("tts_task_create", "POST", "/v2/tts/tasks", "管理员创建语音合成项目。", "write", "tts", tier="admin", body=TaskBody, untrusted=True),
    _Spec("tts_task_delete", "DELETE", "/v2/tts/tasks/{task_id}", "管理员删除语音项目及其关联内容；query.confirm 必须为 true。", "high", "tts", tier="admin"),
    _Spec("tts_job_create", "POST", "/v2/tts/tasks/{task_id}/jobs", "管理员创建高资源消耗的语音处理作业。", "high", "tts", tier="admin", body=JobBody, long_running=True),
    _Spec("tts_job_get", "GET", "/v2/tts/jobs/{job_id}", "管理员读取语音处理作业状态。", "read", "tts", tier="admin", untrusted=True),
    _Spec("tts_job_cancel", "POST", "/v2/tts/jobs/{job_id}/cancel", "管理员取消语音处理作业。", "destructive", "tts", tier="admin", untrusted=True),
    _Spec("tts_pipeline_read", "GET", "/v2/tts/pipeline", "管理员读取语音目标流水线能力与目录。", "read", "tts", tier="admin", untrusted=True),
    _Spec("tts_run_get", "GET", "/v2/tts/runs/{run_id}", "管理员读取语音流水线运行状态。", "read", "tts", tier="admin", untrusted=True),
    _Spec("tts_run_create", "POST", "/v2/tts/tasks/{task_id}/runs", "管理员启动高资源消耗的语音目标流水线。", "high", "tts", tier="admin", body=RunBody, long_running=True),
    _Spec("tts_task_archive", "POST", "/v2/tts/tasks/{task_id}/archive", "管理员归档或取消归档语音项目。", "write", "tts", tier="admin", body=ArchiveBody, untrusted=True),
    _Spec("tts_run_control", "POST", "/v2/tts/runs/{run_id}/control", "管理员控制语音流水线运行或步骤。", "high", "tts", tier="admin", body=ControlBody),
    _Spec("tts_file_restore", "POST", "/v2/tts/files/{file_id}/restore", "管理员请求工作机恢复一份语音文件。", "high", "tts", tier="admin"),
    _Spec("tts_file_delete", "DELETE", "/v2/tts/files/{file_id}", "管理员删除语音暂存文件；query.confirm 必须为 true。", "high", "tts", tier="admin"),
)


def build_registry(app) -> dict[str, Tool]:
    """构造当前 app 的工具表；声明不完整或路由漂移立即失败。"""
    routes = _routes(app)
    registry: dict[str, Tool] = {}
    for spec in _SPECS:
        key = (spec.method, spec.path)
        route = routes.get(key)
        if route is None:
            raise RuntimeError(f"agent tool route is not registered: {spec.method} {spec.path}")
        if key in ROUTE_EXCLUSIONS:
            raise RuntimeError(f"agent tool is also deny-listed: {spec.method} {spec.path}")
        actual = _tiers_of(route)
        expected = {"admin"} if spec.tier == "admin" else {"full", "admin"}
        if actual != expected and not (spec.tier == "full" and key in FREE_ROUTES and actual is None):
            raise RuntimeError(f"agent tool has incompatible route tiers: {spec.name}")
        if spec.name in registry:
            raise RuntimeError(f"duplicate agent tool: {spec.name}")
        model = api_input_model(route, spec.name, spec.body)
        model.model_json_schema()  # fail startup if the provider schema cannot be produced
        registry[spec.name] = Tool(
            name=spec.name, description=spec.description, input_model=model,
            tier=spec.tier, risk=spec.risk, group=spec.group,
            method=spec.method, path=spec.path, untrusted_output=spec.untrusted,
            isolated_read=spec.isolated, provenance_args=spec.provenance,
            timeout=spec.timeout, long_running=spec.long_running, browser_action=spec.browser_action,
        )
    registry["ask_user"] = Tool(
        "ask_user", "缺少必要参数时向用户提问，给出 2–3 个选项；前端会追加“其他”。",
        AskUserInput, "full", "read", "interaction", "", "",
    )
    registry["job_status"] = Tool(
        "job_status", "按任务类型与 ID 查询既有任务状态；kind 可选 extract/creator/trim/convert/recreation；管理员另可查 tts_job/tts_run。",
        JobStatusInput, "full", "read", "jobs", "", "", untrusted_output=True,
    )
    # 内置 job_status 是唯一允许空 path 的路由型工具，由执行器映射到 JOB_STATUS_PATHS。
    return registry


def skipped_routes(app) -> dict[str, str]:
    """返回真实注册但未暴露的路由及原因，供启动检查与权限矩阵使用。"""
    exposed = {(spec.method, spec.path) for spec in _SPECS}
    return {
        f"{method} {path}": ROUTE_EXCLUSIONS.get((method, path), "not_opted_in")
        for method, path in _routes(app)
        if (method, path) not in exposed
    }


def effective_risk(tool: Tool, args: dict | BaseModel | None) -> Risk:
    """按已结构化参数提升大范围或覆盖操作的风险，不降低工具声明风险。"""
    if isinstance(args, BaseModel):
        data = args.model_dump(exclude_unset=True)
    else:
        data = args or {}
    body = data.get("body") or {}
    risk = tool.risk
    if tool.name == "trim_create" and body.get("mode") == "overwrite":
        risk = "destructive"
    elif tool.name in ("creator_preview", "creator_job_create"):
        large = body.get("mode") == "all" or bool(body.get("include_comments"))
        try:
            large = large or int(body.get("n") or body.get("count") or 0) > 100
        except (TypeError, ValueError):
            large = True
        if large:
            risk = "high"
    elif tool.name == "creator_items_import" and len(body.get("items") or ()) > 100:
        risk = "high"
    elif tool.name == "library_playlist_replace" and len(body.get("items") or ()) > 200:
        risk = "high"
    order = {"read": 0, "write": 1, "destructive": 2, "high": 3}
    return risk if order[risk] >= order[tool.risk] else tool.risk


__all__ = [
    "Tool", "Risk", "Tier", "AskUserInput", "JobStatusInput", "JOB_STATUS_PATHS",
    "ROUTE_EXCLUSIONS", "api_input_model", "build_registry", "skipped_routes", "effective_risk",
]
