"""Agent 工具的本地 ASGI 执行器。

网络边界只有 ``httpx.ASGITransport``：不建立 socket、不跟随重定向，也不接受模型传入的
会话、Cookie、CSRF、Host 或转发头。当前会话头由服务端调用方绑定。
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import string
from collections.abc import Mapping
from typing import Any
from urllib.parse import quote

import httpx
from pydantic import BaseModel, ValidationError

from .agent_tools import JOB_STATUS_PATHS, Tool

MAX_OUTPUT_CHARS = 8000
_BACKGROUND_POSTS = frozenset({
    "/v2/extract", "/v2/trim", "/v2/creators/jobs",
    "/v2/creators/jobs/{job_id}/retry", "/v2/creators/jobs/{job_id}/resume",
    "/v2/creators/jobs/{job_id}/items/{video_id}/restore", "/v2/convert/{job_id}/retry",
})
log = logging.getLogger(__name__)
_CTRL = re.compile(r"[\x00-\x1f\x7f]")
_PRIVATE_KEY = re.compile(r"-----BEGIN [^-]*PRIVATE KEY-----[\s\S]*?-----END [^-]*PRIVATE KEY-----")
_BEARER = re.compile(r"(?i)\bbearer\s+[a-z0-9._~+/=-]+")
_NAMED_SECRET = re.compile(
    r"(?i)\b(cookie|authorization|api[_-]?key|access[_-]?token|refresh[_-]?token|password|sessdata|bili_jct)"
    r"(\s*[:=]\s*)([^\s,;&]+)"
)
_SECRET_KEYS = {
    "password", "old_password", "new_password", "api_key", "apikey", "cookie",
    "authorization", "token", "access_token", "refresh_token", "session_token",
    "secret", "secret_key", "receipt", "codes", "private_key", "play_urls", "download_url",
    "sid_guard", "sessionid", "ttwid", "sessdata", "bili_jct",
    "media_path", "log_file", "cookie_file", "signed_url", "session", "session_id",
    "x_getmedia_session", "x_getmedia_csrf", "set_cookie",
}
_MISSING = object()


def _safe_text(value: object, limit: int = 500) -> str:
    text = value if isinstance(value, str) else str(value or "")
    text = _PRIVATE_KEY.sub("[redacted]", text)
    text = _BEARER.sub("Bearer [redacted]", text)
    text = _NAMED_SECRET.sub(lambda m: m.group(1) + m.group(2) + "[redacted]", text)
    return text[:limit]


def _secret_field(key: str) -> bool:
    key = key.lower().replace("-", "_")
    return key in _SECRET_KEYS or key.endswith(("_api_key", "_password", "_token"))


def _json_safe(value: Any, *, depth: int = 0) -> Any:
    """只保留可安全序列化的 JSON 值，并按字段名与内容清除可能的凭据。"""
    if depth > 50:
        return "[depth_limited]"
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, str):
        return _safe_text(value, limit=len(value))
    if isinstance(value, Mapping):
        return {str(k): _json_safe(v, depth=depth + 1) for k, v in value.items()
                if not _secret_field(str(k))}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v, depth=depth + 1) for v in value]
    return _safe_text(value, limit=1000)


def _compact(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _next_cursor(data: Any) -> Any:
    if not isinstance(data, dict):
        return None
    for key in ("next_cursor", "next_seq"):
        if data.get(key) is not None:
            return _json_safe(data[key])
    if not data.get("has_more"):
        return None
    items = data.get("items")
    count = len(items) if isinstance(items, list) else 0
    try:
        offset = int(data.get("offset") or 0) + count
    except (TypeError, ValueError):
        return None
    return {"offset": offset}


def _wrap(tool: Tool, payload: Any) -> str:
    trust = "untrusted" if tool.untrusted_output else "trusted"
    # 工具名在 Tool 构造时已限制为安全 ASCII；不在这里拼接任何模型自由文本作为标记属性。
    return f'<tool_result tool="{tool.name}" trust="{trust}">{_compact(payload)}</tool_result>'


def _bounded_payload(tool: Tool, data: Any) -> tuple[Any, str]:
    """超过上限时只回传安全 partial_json 字符串与真实分页提示，不返回残缺 JSON 对象。"""
    data = _json_safe(data)
    if len(_wrap(tool, data)) <= MAX_OUTPUT_CHARS - 256:
        return data, _wrap(tool, data)
    raw = _compact(data)
    cursor = _next_cursor(data)
    if isinstance(cursor, str):
        cursor = cursor[:200]
    size = min(len(raw), 6500)
    while True:
        bounded = {
            "truncated": True,
            "partial_json": raw[:size],
            "next_cursor": cursor,
            "hint": "结果已截断；有 next_cursor 时用它继续分页，否则缩小查询范围。",
        }
        wrapped = _wrap(tool, bounded)
        if len(wrapped) <= MAX_OUTPUT_CHARS - 256:
            return bounded, wrapped
        size = max(0, size - max(64, len(wrapped) - MAX_OUTPUT_CHARS + 272))


def _result(status: int, code: str, message: str, data: Any = None, *, ok: bool | None = None) -> dict:
    return {
        "ok": (200 <= status < 300) if ok is None else ok,
        "status": int(status),
        "code": code,
        "message": message,
        "data": data,
    }


def _validation_result(exc: ValidationError) -> dict:
    # pydantic 原始 errors 含 input，可能把密码或令牌原样回灌；只保留位置与稳定错误类型。
    errors = [
        {"loc": [str(part)[:40] for part in error.get("loc", ())[:12]],
         "type": str(error.get("type") or "validation_error")[:60],
         "message": _safe_text(error.get("msg"), 120)}
        for error in exc.errors()[:12]
    ]
    return _result(422, "validation_error", "工具参数校验失败", {"errors": errors})


def _path(tool_path: str, args: Mapping[str, Any]) -> str:
    if not tool_path.startswith("/") or tool_path.startswith("//") or "?" in tool_path or "#" in tool_path:
        raise ValueError("invalid_tool_path")
    consumed: set[str] = set()
    output: list[str] = []
    for literal, field, format_spec, conversion in string.Formatter().parse(tool_path):
        output.append(literal)
        if field is None:
            continue
        if not field or format_spec or conversion or field in consumed:
            raise ValueError("invalid_path_template")
        consumed.add(field)
        value = args.get(field, _MISSING)
        if value is _MISSING or isinstance(value, (dict, list, tuple, bool)) or value is None:
            raise ValueError("invalid_path_argument")
        text = str(value)
        if not text or text in (".", "..") or any(ch in text for ch in "/\\%") or _CTRL.search(text):
            raise ValueError("invalid_path_argument")
        # ASGI 解码路径后才进行匹配。含分隔符的参数在此提前拒绝。
        output.append(quote(text, safe=""))
    if set(args) != consumed:
        raise ValueError("unexpected_path_argument")
    return "".join(output)


def _query(values: Mapping[str, Any]) -> dict[str, Any]:
    # None 表示未提供；列表仍交给 httpx 编成重复 query 参数，bool 由 httpx 规范成小写。
    return {key: value for key, value in values.items() if value is not None}


def _job_id(data: Any) -> Any:
    if not isinstance(data, dict):
        return None
    for key in ("id", "job_id", "run_id", "action_id"):
        if data.get(key) is not None:
            return data[key]
    for key in ("job", "run", "action"):
        nested = data.get(key)
        if isinstance(nested, dict):
            found = _job_id(nested)
            if found is not None:
                return found
    return None


def _response_result(tool: Tool, response: httpx.Response, path_args: Mapping[str, Any]) -> dict:
    status = response.status_code
    if status == 204 or not response.content:
        payload: Any = None
    else:
        content_type = (response.headers.get("content-type") or "").lower()
        if not (content_type.startswith("application/json") or "+json" in content_type):
            return _result(status if status >= 400 else 502, "unsupported_response", "路由返回了不支持的二进制或非 JSON 内容", ok=False)
        try:
            payload = response.json()
        except (ValueError, UnicodeError):
            return _result(status if status >= 400 else 502, "invalid_json_response", "路由没有返回有效 JSON", ok=False)

    ok = 200 <= status < 300
    if ok and tool.long_running:
        job_id = path_args.get("job_id") if tool.name == "creator_item_restore" else _job_id(payload)
        payload = {"job_id": job_id}
    payload = _json_safe(payload)
    body = payload if isinstance(payload, dict) else {}
    code = body.get("code") if isinstance(body.get("code"), str) else None
    code = (code or ("ok" if ok else f"http_{status}"))[:100]
    if ok:
        bounded, _wrapped = _bounded_payload(tool, payload)
        return _result(status, code, "任务已提交" if tool.long_running else "已完成", bounded)
    detail = body.get("detail") if isinstance(body.get("detail"), str) else "请求未完成"
    bounded, _wrapped = _bounded_payload(tool, payload)
    return _result(status, code, _safe_text(detail), bounded)


async def call_route(app, tool: Tool, args: dict | BaseModel, request_headers: Mapping[str, str]) -> dict:
    """校验参数并经本地 ASGI 调用既有路由，返回统一的 JSON-safe 工具结果。

    ``request_headers`` 必须来自服务端当前已认证请求；这里只挑选会话所需头，绝不转发
    Cookie 或模型可控的任意 HTTP 头。401/403 是普通工具结果，不重试。
    """
    if tool.name == "ask_user" or (not tool.path and tool.name != "job_status"):
        return _result(400, "unsupported_tool", "这个内置工具由运行时处理，不能直接调用路由")
    try:
        validated = tool.input_model.model_validate(args)
    except ValidationError as exc:
        return _validation_result(exc)
    except (TypeError, ValueError):
        return _result(422, "validation_error", "工具参数必须是符合 schema 的对象")

    data = validated.model_dump(mode="json", exclude_unset=True)
    method = tool.method or "GET"
    if tool.name == "job_status":
        kind = data["kind"]
        path_template = JOB_STATUS_PATHS[kind]
        path_args: Mapping[str, Any] = {"job_id": data["job_id"]}
        query: dict[str, Any] = {}
        body: Any = _MISSING
    else:
        path_template = tool.path
        path_args = data.get("path") or {}
        query = _query(data.get("query") or {})
        body = data.get("body", _MISSING)
    try:
        path = _path(path_template, path_args)
    except (KeyError, TypeError, ValueError):
        return _result(422, "invalid_path", "路径参数不完整或格式不正确")

    headers = {"X-GetMedia-Via": "agent"}
    for key, value in request_headers.items():
        if key.lower() == "x-getmedia-session" and isinstance(value, str) and value:
            headers[key] = value
    kwargs: dict[str, Any] = {"headers": headers, "params": query}
    if body is not _MISSING:
        kwargs["json"] = body

    if method == "POST" and path_template in _BACKGROUND_POSTS:
        # ASGITransport normally waits for the whole app lifespan of a request.
        # Here the original route has sent the job ID before its BackgroundTasks finish.
        async def dispatch(scope, receive, send):
            await _respond_before_background(app, scope, receive, send)
    else:
        dispatch = app
    ip = request_headers.get("_agent_ip") or "127.0.0.1"
    transport = httpx.ASGITransport(app=dispatch, raise_app_exceptions=False, client=(ip, 0))
    try:
        async with httpx.AsyncClient(
            transport=transport, base_url="http://internal",
            follow_redirects=False, timeout=tool.timeout,
        ) as client:
            response = await asyncio.wait_for(
                client.request(method, path, **kwargs), timeout=tool.timeout,
            )
    except TimeoutError:
        return _result(504, "tool_timeout", "工具执行超时")
    except Exception:  # noqa: BLE001 - 不向模型回显异常文本、URL、请求头或堆栈
        return _result(502, "internal_request_failed", "本地工具请求失败")
    return _response_result(tool, response, path_args)


async def _respond_before_background(app, scope, receive, send):
    sent = asyncio.Event()

    async def send_and_signal(message):
        await send(message)
        if message["type"] == "http.response.body" and not message.get("more_body", False):
            sent.set()

    task = asyncio.create_task(app(scope, receive, send_and_signal))
    pending = getattr(app.state, "agent_background", None)
    if pending is None:
        pending = app.state.agent_background = set()
    pending.add(task)

    def finished(job):
        pending.discard(job)
        if not job.cancelled() and (failure := job.exception()):
            log.warning("Agent background route failed: %s", type(failure).__name__)

    task.add_done_callback(finished)
    signal = asyncio.create_task(sent.wait())
    try:
        await asyncio.wait((signal, task), return_when=asyncio.FIRST_COMPLETED)
        if task.done():
            await task
    except asyncio.CancelledError:
        if not sent.is_set():
            task.cancel()
        raise
    finally:
        signal.cancel()


__all__ = ["MAX_OUTPUT_CHARS", "call_route"]
