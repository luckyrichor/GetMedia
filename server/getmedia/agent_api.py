"""提取 Agent 的 HTTP 层（P2d/P2h）：会话、记忆、状态、动作闭环，以及用户自带的模型密钥。"""
from __future__ import annotations

from typing import Literal

from fastapi import Depends, Request, Response
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool

from pydantic import BaseModel, ConfigDict, Field

from .agent import MAX_DIAGNOSTIC, MAX_MESSAGE, AgentError, AgentService
from .agent_runtime import AgentRuntime
from .agent_keys import PROVIDERS, KeyInputError, ModelFetchError
from .errors import ApiError
from .service import AuthCtx


class ConversationBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field("", max_length=80)


class RenameConversationBody(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=80)


class ChatBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message: str = Field(min_length=1, max_length=MAX_MESSAGE)
    conversation_id: str | None = Field(None, max_length=40)
    session_id: str | None = Field(None, max_length=40)


class ModeBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["confirm_each", "autonomous", "full_access"]


class ConfirmationBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["allow", "allow_session", "deny"]
    reason: str = Field("", max_length=500)


class MemoryBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: str = Field(max_length=2000)


class ClaimBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["phone", "server"]


class ActionResultBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    success: bool
    track_id: int | None = Field(None, ge=0)
    title: str | None = Field(None, max_length=200)
    diagnostic: str = Field("", max_length=MAX_DIAGNOSTIC)


class ApiKeyBody(BaseModel):
    """添加/更新一个平台密钥。``models`` 留空时服务端会试着去平台拉一次列表。"""

    model_config = ConfigDict(extra="forbid")
    provider: str = Field(min_length=1, max_length=40)
    base_url: str = Field("", max_length=300)
    api_key: str = Field(min_length=1, max_length=400)
    label: str = Field("", max_length=60)
    models: list[str] = Field(default_factory=list, max_length=60)


class ModelsBody(BaseModel):
    """手动保存模型名（平台没有 /models 接口时用）。"""

    model_config = ConfigDict(extra="forbid")
    models: list[str] = Field(default_factory=list, max_length=60)


class ModelChoiceBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: Literal["server", "own"]
    key_id: int | None = None
    model: str = Field("", max_length=120)


def register(app, guard, engine, clock, *, media=None, creator_jobs=None, brain=None,
             model=None, keys=None, ip_of=None) -> AgentService:
    service = AgentService(engine, app.state.settings, clock, brain=brain, media=media,
                           creator_jobs=creator_jobs, model=model, keys=keys)
    app.state.agent = service
    runtime = AgentRuntime(app, service)
    app.state.agent_runtime = runtime

    def stream(request, rid):
        headers = {"X-GetMedia-Session": request.headers.get("X-GetMedia-Session") or
                   request.cookies["__Secure-gm_session"], "_agent_ip": ip_of(request) if ip_of else ""}
        return StreamingResponse(runtime.events(rid, headers), media_type="text/event-stream",
                                 headers={"X-Accel-Buffering": "no"})

    def _err(exc: AgentError) -> None:
        raise ApiError(exc.status, exc.code, exc.detail) from exc

    @app.get("/v2/agent/conversations")
    def list_conversations(ctx: AuthCtx = Depends(guard)):
        return {"conversations": service.list_conversations(ctx.user_id)}

    @app.post("/v2/agent/conversations", status_code=201)
    def create_conversation(body: ConversationBody, ctx: AuthCtx = Depends(guard)):
        return service.create_conversation(ctx.user_id, body.title)

    @app.get("/v2/agent/conversations/{conversation_id}")
    def get_conversation(conversation_id: str, ctx: AuthCtx = Depends(guard)):
        try:
            return service.get_conversation(ctx.user_id, conversation_id)
        except AgentError as exc:
            _err(exc)

    @app.patch("/v2/agent/conversations/{conversation_id}")
    def rename_conversation(conversation_id: str, body: RenameConversationBody, ctx: AuthCtx = Depends(guard)):
        try:
            return service.rename_conversation(ctx.user_id, conversation_id, body.title)
        except AgentError as exc:
            _err(exc)

    @app.delete("/v2/agent/conversations/{conversation_id}", status_code=204)
    def delete_conversation(conversation_id: str, ctx: AuthCtx = Depends(guard)):
        runtime.drop(ctx.user_id, conversation_id)
        return Response(status_code=204)

    @app.post("/v2/agent/chat")
    async def chat(body: ChatBody, request: Request, ctx: AuthCtx = Depends(guard)):
        try:
            sid = body.session_id or body.conversation_id
            if body.session_id or "text/event-stream" in request.headers.get("accept", ""):
                rid = runtime.start(ctx.user_id, sid, body.message)
                return stream(request, rid)
            return await run_in_threadpool(service.chat, ctx.user_id, body.message,
                                           conversation_id=sid, tier=ctx.tier)
        except AgentError as exc:
            _err(exc)

    @app.get("/v2/agent/sessions/{session_id}")
    def agent_session(session_id: str, ctx: AuthCtx = Depends(guard)):
        return runtime.session(ctx.user_id, session_id)

    @app.put("/v2/agent/sessions/{session_id}/mode")
    def agent_mode(session_id: str, body: ModeBody, ctx: AuthCtx = Depends(guard)):
        return runtime.mode(ctx.user_id, session_id, body.mode)

    @app.post("/v2/agent/confirmations/{confirmation_id}")
    async def agent_confirmation(confirmation_id: str, body: ConfirmationBody, request: Request,
                                 ctx: AuthCtx = Depends(guard)):
        try:
            rid = runtime.confirm(ctx.user_id, confirmation_id, body.decision, body.reason)
            return stream(request, rid)
        except AgentError as exc:
            _err(exc)

    @app.post("/v2/agent/runs/{run_id}/abort")
    def agent_abort(run_id: str, ctx: AuthCtx = Depends(guard)):
        return runtime.abort(ctx.user_id, run_id)

    @app.get("/v2/agent/status")
    def agent_status(ctx: AuthCtx = Depends(guard)):
        """模型是否生效、今天用了几次、额度口径与当前选择——不含密钥、不含模型原文。"""
        return {**service.status(ctx.user_id, ctx.tier), "streaming": True}

    # ---------- 用户自带的模型密钥 ----------
    def _key_store():
        if service.keys is None:
            raise ApiError(503, "keys_unavailable", "服务器暂不支持保存 API Key")
        return service.keys

    def _key_failed(exc: Exception) -> None:
        if isinstance(exc, KeyInputError):
            raise ApiError(422, "key_invalid", str(exc)) from exc
        if isinstance(exc, ModelFetchError):
            raise ApiError(502, "model_fetch_failed", str(exc)) from exc
        raise exc

    @app.get("/v2/agent/keys")
    def list_keys(ctx: AuthCtx = Depends(guard)):
        store = _key_store()
        return {"keys": store.list(ctx.user_id), "providers": list(PROVIDERS),
                "selection": store.prefs(ctx.user_id)}

    @app.post("/v2/agent/keys", status_code=201)
    def add_key(body: ApiKeyBody, ctx: AuthCtx = Depends(guard)):
        store = _key_store()
        warning = ""
        models = list(body.models)
        try:
            saved = store.add(ctx.user_id, provider=body.provider, base_url=body.base_url,
                              api_key=body.api_key, label=body.label, models=models)
        except (KeyInputError, ModelFetchError) as exc:
            _key_failed(exc)
        # 没填模型就试着去平台拉一次；拉不到不算失败（用户可以稍后手动填）
        if not models:
            try:
                models = store.refresh_models(ctx.user_id, saved["id"])
                saved = store.get(ctx.user_id, saved["id"]) or saved
            except (KeyInputError, ModelFetchError) as exc:
                warning = str(exc)
        return {"key": saved, "warning": warning}

    @app.delete("/v2/agent/keys/{key_id}", status_code=204)
    def delete_key(key_id: int, ctx: AuthCtx = Depends(guard)):
        _key_store().delete(ctx.user_id, key_id)
        return Response(status_code=204)

    @app.post("/v2/agent/keys/{key_id}/models")
    def refresh_key_models(key_id: int, ctx: AuthCtx = Depends(guard)):
        try:
            models = _key_store().refresh_models(ctx.user_id, key_id)
        except (KeyInputError, ModelFetchError) as exc:
            _key_failed(exc)
        return {"models": models, "key": _key_store().get(ctx.user_id, key_id)}

    @app.put("/v2/agent/keys/{key_id}/models")
    def save_key_models(key_id: int, body: ModelsBody, ctx: AuthCtx = Depends(guard)):
        try:
            key = _key_store().save_models(ctx.user_id, key_id, body.models)
        except (KeyInputError, ModelFetchError) as exc:
            _key_failed(exc)
        return {"key": key}

    @app.put("/v2/agent/model")
    def choose_model(body: ModelChoiceBody, ctx: AuthCtx = Depends(guard)):
        try:
            selection = _key_store().set_prefs(ctx.user_id, body.source, body.key_id, body.model)
        except (KeyInputError, ModelFetchError) as exc:
            _key_failed(exc)
        return {"selection": selection}

    @app.get("/v2/agent/actions")
    def list_actions(conversation_id: str | None = None, ctx: AuthCtx = Depends(guard)):
        return {"actions": service.list_actions(ctx.user_id, conversation_id)}

    @app.post("/v2/agent/actions/{action_id}/claim")
    def claim_action(action_id: str, body: ClaimBody, ctx: AuthCtx = Depends(guard)):
        try:
            return service.claim_action(ctx.user_id, action_id, body.mode)
        except AgentError as exc:
            _err(exc)

    @app.post("/v2/agent/actions/{action_id}/result")
    def action_result(action_id: str, body: ActionResultBody, ctx: AuthCtx = Depends(guard)):
        try:
            return service.result_action(ctx.user_id, action_id, success=body.success,
                                         track_id=body.track_id, title=body.title,
                                         diagnostic=body.diagnostic)
        except AgentError as exc:
            _err(exc)

    @app.get("/v2/memories")
    def list_memories(ctx: AuthCtx = Depends(guard)):
        return {"memories": service.list_memories(ctx.user_id)}

    @app.put("/v2/memories/{key}")
    def put_memory(key: str, body: MemoryBody, ctx: AuthCtx = Depends(guard)):
        try:
            return service.put_memory(ctx.user_id, key, body.value)
        except AgentError as exc:
            _err(exc)

    @app.delete("/v2/memories/{key}", status_code=204)
    def delete_memory(key: str, ctx: AuthCtx = Depends(guard)):
        try:
            service.delete_memory(ctx.user_id, key)
        except AgentError as exc:
            _err(exc)
        return Response(status_code=204)

    return service


__all__ = ["register", "ConversationBody", "ChatBody", "MemoryBody", "ClaimBody", "ActionResultBody",
           "ApiKeyBody", "ModelsBody", "ModelChoiceBody"]
