"""Agent 工具模式、污点与来源校验。

本模块只做确定性判定，不读取模型文字来推断批准。等级由运行时逐次重新检查，
路由自身的 require_tier 仍是最终防线。
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterable, Mapping
from typing import Literal

from pydantic import BaseModel

from .agent_tools import Tool

Decision = Literal["allow", "deny", "ask"]
_MODES = frozenset(("confirm_each", "autonomous", "full_access"))
_RISKS = frozenset(("read", "write", "destructive", "high"))
_RISK_ORDER = {"read": 0, "write": 1, "destructive": 2, "high": 3}
_LOGIN = re.compile(r"^[a-z0-9_-]{3,32}$")


def contains_whole_word(corpus: str, login_name: str) -> bool:
    """按系统登录名的大小写/NFKC 规则匹配，两侧不得紧挨 ASCII 字母数字。"""
    login = unicodedata.normalize("NFKC", login_name or "").strip().casefold()
    if not _LOGIN.fullmatch(login):
        return False
    text = unicodedata.normalize("NFKC", corpus or "").casefold()
    return re.search(rf"(?<![a-z0-9]){re.escape(login)}(?![a-z0-9])", text) is not None


def _argument(args: Mapping, dotted: str):
    current = args
    for part in dotted.split("."):
        if not isinstance(current, Mapping) or part not in current:
            return None
        current = current[part]
    return current


def _user_text(message) -> str | None:
    if isinstance(message, str):
        return message
    if isinstance(message, Mapping):
        if message.get("role", "user") != "user" or message.get("tainted"):
            return None
        value = message.get("text", message.get("content", ""))
        return value if isinstance(value, str) else None
    if getattr(message, "role", "user") != "user" or getattr(message, "tainted", False):
        return None
    value = getattr(message, "text", getattr(message, "content", ""))
    return value if isinstance(value, str) else None


def validate_provenance(
    tool: Tool,
    args: Mapping,
    *,
    user_messages: Iterable,
    resolve_login: Callable[[str], str | None] | None = None,
) -> bool:
    """校验目标登录名出现在用户自己的、未污染的消息里。

    ``path.uid`` 等内部 ID 必须通过调用方提供的只读查询 resolver 先解析为登录名；
    没有 resolver 时安全地返回 False。参数名本身为 login/login_name 时才直接视为登录名。
    """
    if not tool.provenance_args:
        return True
    if isinstance(args, BaseModel):
        args = args.model_dump(exclude_unset=True)
    corpus = "\n".join(text for text in (_user_text(m) for m in user_messages) if text is not None)
    for argument_name in tool.provenance_args:
        target = _argument(args, argument_name)
        if not isinstance(target, (str, int)) or isinstance(target, bool):
            return False
        leaf = argument_name.rsplit(".", 1)[-1]
        if leaf in ("login", "login_name"):
            login = str(target)
        else:
            if resolve_login is None:
                return False
            try:
                login = resolve_login(str(target))
            except Exception:  # noqa: BLE001 - 查询失败不能变成批准
                return False
        if not isinstance(login, str) or not contains_whole_word(corpus, login):
            return False
    return True


def _denied_route(tool: Tool) -> bool:
    path = (tool.path or "").lower()
    return (
        path.startswith("/v2/agent/")
        or path.startswith("/v2/memories")
        or path in ("/account/login", "/account/register", "/account/recover")
        or path.endswith("/password")
        or path in ("/account/platform-auth/cookie", "/account/platform-auth/complete")
    )


def decide(
    tool: Tool,
    *,
    mode: str,
    tainted: bool,
    allowed_groups: Iterable[str],
    provenance_ok: bool,
    risk: str | None = None,
) -> tuple[Decision, list[str]]:
    """返回 ``(allow|deny|ask, reasons)``；所有模式都先执行 deny 与来源校验。"""
    if tool is None or not getattr(tool, "tier", None) or not getattr(tool, "risk", None):
        return "deny", ["invalid_tool"]
    if _denied_route(tool):
        return "deny", ["deny_listed"]
    selected = risk or tool.risk
    if selected == "deny":
        return "deny", ["deny_listed"]
    if selected not in _RISKS or tool.risk not in _RISKS:
        return "deny", ["invalid_risk"]
    if _RISK_ORDER[selected] < _RISK_ORDER[tool.risk]:
        selected = tool.risk
    if mode not in _MODES:
        return "deny", ["invalid_mode"]
    if tool.provenance_args and not provenance_ok:
        return "ask", ["target_from_untrusted"]
    if mode == "full_access":
        return "allow", []
    if selected == "high":
        return "ask", ["high_risk"]
    if tainted and selected in ("write", "destructive"):
        return "ask", ["tainted"]
    if selected == "read":
        return "allow", []
    if mode == "autonomous":
        return "allow", []
    groups = set(allowed_groups or ())
    if f"{tool.group}:{selected}" in groups and not tainted:
        return "allow", []
    return "ask", ["confirmation_required"]


__all__ = ["Decision", "contains_whole_word", "validate_provenance", "decide"]
