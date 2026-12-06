"""Agent 的「自带密钥」：用户自己填的 OpenAI 兼容 API Key。

为什么要有这一层：服务端没配 ``GETMEDIA_LLM_API_KEY`` 时 Agent 只能走规则应答。与其让每个
用户去找运维加环境变量，不如让他在页面上填自己的密钥——**只影响他自己的对话**，服务端不
替他付费，也不占用服务端那份配额。

硬约束（与平台 Cookie 同一套）：

1. 密钥只以密文入库（``CredentialVault.seal``），接口只回后 4 位（``key_hint``）；
2. 日志里只记平台与异常类型，不记密钥、不记请求体；
3. 只接受 https 的 OpenAI 兼容地址，且只走 ``Bearer`` 头（Azure 那种 ``api-key`` 头不在此列）；
   **地址还必须指向公网**——本机、内网、云元数据一律拒（见 :mod:`.netguard`，防 SSRF）。

平台预设只是"把 base_url 填好"，用户仍可以改成自定义地址；``custom`` 必须自己填。
"""
from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass
from typing import Callable

import httpx
from sqlalchemy import text
from sqlalchemy.engine import Engine

from .credentials import CredentialError, CredentialVault
from . import netguard

log = logging.getLogger("getmedia.agent.keys")

MAX_KEYS_PER_USER = 8
MAX_MODELS = 60
MAX_MODEL_LEN = 120
MAX_BASE_URL = 300
MIN_KEY_LEN = 8
MAX_KEY_LEN = 400

#: 常见 OpenAI 兼容服务。``base_url`` 留空 = 必须自己填（custom）。
PROVIDERS: tuple[dict, ...] = (
    {"id": "volcengine", "label": "火山方舟（豆包）", "base_url": "https://ark.cn-beijing.volces.com/api/v3",
     "hint": "模型名填接入点 ID（ep-…）或模型名"},
    {"id": "openai", "label": "OpenAI", "base_url": "https://api.openai.com/v1", "hint": ""},
    {"id": "deepseek", "label": "DeepSeek", "base_url": "https://api.deepseek.com/v1", "hint": ""},
    {"id": "moonshot", "label": "月之暗面 Kimi", "base_url": "https://api.moonshot.cn/v1", "hint": ""},
    {"id": "dashscope", "label": "阿里云百炼（通义）", "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
     "hint": ""},
    {"id": "zhipu", "label": "智谱 GLM", "base_url": "https://open.bigmodel.cn/api/paas/v4", "hint": ""},
    {"id": "siliconflow", "label": "硅基流动", "base_url": "https://api.siliconflow.cn/v1", "hint": ""},
    {"id": "openrouter", "label": "OpenRouter", "base_url": "https://openrouter.ai/api/v1", "hint": ""},
    {"id": "custom", "label": "自定义（OpenAI 兼容）", "base_url": "", "hint": "填写以 /v1 结尾的地址"},
)
PROVIDER_BY_ID = {p["id"]: p for p in PROVIDERS}

_WS = re.compile(r"\s")


class KeyInputError(ValueError):
    """校验失败：``message`` 可直接展示给用户。"""


@dataclass(frozen=True)
class Route:
    """一次调用要用哪把钥匙、哪个地址、哪个模型。"""
    source: str          # "own" | "server"
    base_url: str
    api_key: str
    model: str
    key_id: int | None = None


def _clean_models(values) -> list[str]:
    out: list[str] = []
    for raw in values or ():
        name = str(raw).strip()
        if not name or len(name) > MAX_MODEL_LEN:
            continue
        if name not in out:
            out.append(name)
        if len(out) >= MAX_MODELS:
            break
    return out


def normalize_base_url(raw: str, provider: str) -> str:
    url = (raw or "").strip().rstrip("/")
    if not url:
        preset = PROVIDER_BY_ID.get(provider, {}).get("base_url", "")
        url = preset
    if not url:
        raise KeyInputError("请填写接口地址（Base URL）")
    if len(url) > MAX_BASE_URL:
        raise KeyInputError("接口地址太长")
    # 地址是用户自己填的，服务端会拿它去发请求 → 必须挡掉本机 / 内网 / 云元数据（见 netguard）。
    # 这里连 DNS 一起查，用户填完当场就能收到"不能指向内网"，不用等第一次调用才发现。
    try:
        netguard.assert_public(url)
    except netguard.DnsLookupFailed:
        # 解析不了可能是临时故障，不在保存这一步拦；真正发请求前会再查一次，那时才报错
        pass
    except netguard.UnsafeUrl as exc:
        raise KeyInputError(str(exc)) from None
    return url


def validate_key(raw: str) -> str:
    key = (raw or "").strip()
    if len(key) < MIN_KEY_LEN:
        raise KeyInputError("密钥太短，至少 8 个字符")
    if len(key) > MAX_KEY_LEN:
        raise KeyInputError("密钥太长")
    if _WS.search(key):
        raise KeyInputError("密钥里不能有空格或换行，请重新复制")
    return key


def hint_of(key: str) -> str:
    """给人认的掩码：留首尾各 4 位，中间省略（既不回显完整密钥，也够区分是哪一把）。"""
    if len(key) >= 12:
        return f"{key[:4]}…{key[-4:]}"
    if len(key) >= 6:
        return f"{key[:2]}…{key[-2:]}"
    return "…"


class ModelFetchError(RuntimeError):
    """拉模型列表失败；消息可直接展示。"""


def fetch_models(base_url: str, api_key: str, *, timeout: float = 12.0,
                 client_factory: Callable[[], httpx.Client] | None = None) -> list[str]:
    """``GET {base_url}/models``（OpenAI 兼容）。失败抛 :class:`ModelFetchError`。"""
    factory = client_factory or (lambda: httpx.Client(timeout=timeout, trust_env=False, follow_redirects=False))
    url = base_url.rstrip("/") + "/models"
    # 发请求前再查一次：密钥可能是先存下来、地址之后被 DNS 重绑定到内网的
    headers = {"Authorization": f"Bearer {api_key}"}
    options = {}
    try:
        if client_factory is None:
            url, host, extensions = netguard.pinned_target(url)
            headers.update(host)
            options["extensions"] = extensions
        else:
            netguard.assert_public(base_url)
    except (netguard.UnsafeUrl, netguard.DnsLookupFailed) as exc:
        raise ModelFetchError(str(exc)) from None
    try:
        with factory() as client:
            r = client.get(url, headers=headers, **options)
    except Exception as exc:  # noqa: BLE001 - 网络错误统一成一句人话
        log.warning("拉取模型列表失败 error=%s", type(exc).__name__)
        raise ModelFetchError("连不上这个地址，请检查网络或接口地址") from None
    if r.status_code in (401, 403):
        raise ModelFetchError("密钥被平台拒绝，请确认复制完整、且有该模型的权限")
    if r.status_code == 404:
        raise ModelFetchError("这个地址没有 /models 接口，请手动填写模型名")
    if r.status_code != 200:
        raise ModelFetchError(f"平台返回 HTTP {r.status_code}，请稍后再试或手动填写模型名")
    try:
        data = r.json()
    except ValueError:
        raise ModelFetchError("平台返回的不是 JSON，请手动填写模型名") from None
    rows = data.get("data") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise ModelFetchError("平台返回里没有模型列表，请手动填写模型名")
    models = _clean_models([row.get("id") for row in rows if isinstance(row, dict)])
    if not models:
        raise ModelFetchError("平台返回的模型列表是空的，请手动填写模型名")
    return models


class AgentKeyStore:
    """``agent_api_keys`` / ``agent_prefs`` 的读写。密钥本体只在 :meth:`route` 里解出来。"""

    def __init__(self, engine: Engine, vault: CredentialVault | None, clock: Callable[[], float],
                 *, client_factory: Callable[[], httpx.Client] | None = None):
        self.engine, self.vault, self.clock = engine, vault, clock
        self._factory = client_factory

    # ---------- 读 ----------
    def list(self, user_id: str) -> list[dict]:
        with self.engine.begin() as c:
            rows = c.execute(text(
                "SELECT id, provider, base_url, label, key_hint, models_json, created_at, updated_at,"
                " last_used_at, last_error FROM agent_api_keys WHERE user_id=:u ORDER BY id"),
                {"u": user_id}).all()
        out = []
        for r in rows:
            row = dict(r._mapping)
            try:
                row["models"] = _clean_models(json.loads(row.pop("models_json") or "[]"))
            except ValueError:
                row["models"] = []
            out.append(row)
        return out

    def get(self, user_id: str, key_id: int) -> dict | None:
        return next((k for k in self.list(user_id) if k["id"] == key_id), None)

    def prefs(self, user_id: str) -> dict:
        with self.engine.begin() as c:
            row = c.execute(text("SELECT source, key_id, model, updated_at FROM agent_prefs"
                                 " WHERE user_id=:u"), {"u": user_id}).first()
        if row is None:
            return {"source": "server", "key_id": None, "model": "", "updated_at": 0}
        return dict(row._mapping)

    def route(self, user_id: str) -> Route | None:
        """当前选择是"自己的密钥"时解出调用所需的一切；否则 ``None``（走服务端密钥）。"""
        prefs = self.prefs(user_id)
        if prefs.get("source") != "own" or not prefs.get("key_id"):
            return None
        keys = self.list(user_id)
        key = next((k for k in keys if k["id"] == prefs["key_id"]), None)
        if key is None:
            return None
        if not self.vault or not self.vault.available:
            return None
        try:
            with self.engine.begin() as c:
                blob = c.execute(text("SELECT key_cipher FROM agent_api_keys WHERE id=:i AND user_id=:u"),
                                 {"i": key["id"], "u": user_id}).scalar()
            secret = self.vault.open(blob)
        except CredentialError:
            log.warning("agent 密钥无法解密 key_id=%s", key["id"])
            return None
        model = prefs.get("model") or (key["models"][0] if key["models"] else "")
        if not model:
            return None
        return Route(source="own", base_url=key["base_url"], api_key=secret, model=model, key_id=key["id"])

    # ---------- 写 ----------
    def add(self, user_id: str, *, provider: str, base_url: str, api_key: str, label: str = "",
            models: list[str] | None = None) -> dict:
        if not self.vault or not self.vault.available:
            raise KeyInputError("服务器没有配置凭据密钥，暂时不能保存 API Key")
        if provider not in PROVIDER_BY_ID:
            raise KeyInputError("未知的平台")
        key = validate_key(api_key)
        url = normalize_base_url(base_url, provider)
        keys = self.list(user_id)
        if len(keys) >= MAX_KEYS_PER_USER and not any(k["provider"] == provider for k in keys):
            raise KeyInputError(f"最多保存 {MAX_KEYS_PER_USER} 个平台密钥，请先删掉不用的")
        sealed = self.vault.seal(key)
        now = int(self.clock())
        clean = _clean_models(models)
        with self.engine.begin() as c:
            existing = c.execute(text("SELECT id FROM agent_api_keys WHERE user_id=:u AND provider=:p"),
                                 {"u": user_id, "p": provider}).scalar()
            if existing:
                c.execute(text("UPDATE agent_api_keys SET base_url=:b, label=:l, key_cipher=:k, key_hint=:h,"
                               " models_json=:m, updated_at=:n, last_error='' WHERE id=:i"),
                          {"b": url, "l": label[:60], "k": sealed, "h": hint_of(key),
                           "m": json.dumps(clean, ensure_ascii=False), "n": now, "i": existing})
                key_id = int(existing)
            else:
                key_id = int(c.execute(text(
                    "INSERT INTO agent_api_keys(user_id, provider, base_url, label, key_cipher, key_hint,"
                    " models_json, created_at, updated_at) VALUES(:u,:p,:b,:l,:k,:h,:m,:n,:n)"),
                    {"u": user_id, "p": provider, "b": url, "l": label[:60], "k": sealed,
                     "h": hint_of(key), "m": json.dumps(clean, ensure_ascii=False), "n": now}
                ).lastrowid)
            # 新存的这把如果还没有任何模型，顺手把它设成当前选择（用户下一步就能直接聊）
            if clean:
                self._set_prefs(c, user_id, "own", key_id, clean[0], now)
        return self.get(user_id, key_id) or {}

    def delete(self, user_id: str, key_id: int) -> None:
        with self.engine.begin() as c:
            c.execute(text("DELETE FROM agent_api_keys WHERE id=:i AND user_id=:u"), {"i": key_id, "u": user_id})
            c.execute(text("UPDATE agent_prefs SET source='server', key_id=NULL, model='', updated_at=:n"
                           " WHERE user_id=:u AND key_id=:i"), {"n": int(self.clock()), "u": user_id, "i": key_id})

    def save_models(self, user_id: str, key_id: int, models: list[str]) -> dict:
        clean = _clean_models(models)
        if not clean:
            raise KeyInputError("模型列表不能为空")
        with self.engine.begin() as c:
            row = c.execute(text("SELECT id FROM agent_api_keys WHERE id=:i AND user_id=:u"),
                            {"i": key_id, "u": user_id}).first()
            if row is None:
                raise KeyInputError("没有这个密钥")
            c.execute(text("UPDATE agent_api_keys SET models_json=:m, updated_at=:n WHERE id=:i"),
                      {"m": json.dumps(clean, ensure_ascii=False), "n": int(self.clock()), "i": key_id})
            prefs = c.execute(text("SELECT source, key_id, model FROM agent_prefs WHERE user_id=:u"),
                              {"u": user_id}).first()
            if prefs is None or prefs[1] != key_id or prefs[2] not in clean:
                self._set_prefs(c, user_id, "own", key_id, clean[0], int(self.clock()))
        return self.get(user_id, key_id) or {}

    def refresh_models(self, user_id: str, key_id: int) -> list[str]:
        keys = [k for k in self.list(user_id) if k["id"] == key_id]
        if not keys:
            raise KeyInputError("没有这个密钥")
        if not self.vault or not self.vault.available:
            raise KeyInputError("服务器没有配置凭据密钥，无法读取已保存的 API Key")
        with self.engine.begin() as c:
            blob = c.execute(text("SELECT key_cipher FROM agent_api_keys WHERE id=:i AND user_id=:u"),
                             {"i": key_id, "u": user_id}).scalar()
        try:
            secret = self.vault.open(blob)
        except CredentialError:
            raise KeyInputError("保存的密钥无法解密，请重新添加") from None
        models = fetch_models(keys[0]["base_url"], secret, client_factory=self._factory)
        self.save_models(user_id, key_id, models)
        return models

    def set_prefs(self, user_id: str, source: str, key_id: int | None, model: str) -> dict:
        if source not in ("server", "own"):
            raise KeyInputError("未知的模型来源")
        if source == "own":
            key = self.get(user_id, int(key_id or 0))
            if key is None:
                raise KeyInputError("没有这个密钥")
            model = (model or "").strip()
            if model and model not in key["models"]:
                raise KeyInputError("这个密钥下没有该模型，请先刷新模型列表")
            if not model:
                model = key["models"][0] if key["models"] else ""
            if not model:
                raise KeyInputError("这个密钥还没有可用模型，请先刷新或手动填写")
        else:
            key_id, model = None, (model or "").strip()
        with self.engine.begin() as c:
            self._set_prefs(c, user_id, source, key_id, model, int(self.clock()))
        return self.prefs(user_id)

    @staticmethod
    def _set_prefs(c, user_id: str, source: str, key_id: int | None, model: str, now: int) -> None:
        c.execute(text("INSERT INTO agent_prefs(user_id, source, key_id, model, updated_at)"
                       " VALUES(:u,:s,:k,:m,:n) ON CONFLICT(user_id) DO UPDATE SET source=:s, key_id=:k,"
                       " model=:m, updated_at=:n"),
                  {"u": user_id, "s": source, "k": key_id, "m": model[:MAX_MODEL_LEN], "n": now})

    # ---------- 调用后的记账 ----------
    def note_use(self, key_id: int, *, error: str = "") -> None:
        try:
            with self.engine.begin() as c:
                c.execute(text("UPDATE agent_api_keys SET last_used_at=:n, last_error=:e WHERE id=:i"),
                          {"n": int(self.clock()), "e": error[:200], "i": key_id})
        except Exception:  # noqa: BLE001 - 记账失败不影响回复
            log.warning("agent 密钥记账失败 key_id=%s", key_id)


__all__ = ["PROVIDERS", "PROVIDER_BY_ID", "AgentKeyStore", "Route", "ModelFetchError",
           "KeyInputError", "fetch_models", "normalize_base_url", "validate_key", "hint_of"]
