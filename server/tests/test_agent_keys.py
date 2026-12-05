"""Agent 自带模型密钥：加密存储、模型选择、额度口径（管理员 / 完整版 / 自有密钥）。"""
from __future__ import annotations

import json

from conftest import hdr, make_owner

from sqlalchemy import text


def _me(env, token):
    return env.client.get("/account/me", headers=hdr(token)).json()


def _uid(env, token):
    return _me(env, token)["id"]


class _Resp:
    def __init__(self, code, payload):
        self.status_code, self._p = code, payload

    def json(self):
        return self._p


class _Client:
    """假上游：``posts`` 与 ``gets`` 各自排队，顺序对不上就抛（免得用例悄悄测错）。"""

    def __init__(self, posts=(), gets=()):
        self.posts, self.gets = list(posts), list(gets)
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def post(self, url, headers=None, json=None):
        self.calls.append(("post", url, (json or {}).get("model"), (headers or {}).get("Authorization")))
        return self.posts.pop(0)

    def get(self, url, headers=None):
        self.calls.append(("get", url, None, (headers or {}).get("Authorization")))
        return self.gets.pop(0)


def _install_brain(env, client, *, key="", models=(), cap=200):
    """把 App 里的 brain 换成"接了假上游、共用同一个密钥仓库"的实例。"""
    from getmedia.agent_model import ModelBrain

    settings = env.settings.with_(llm_api_key=key, llm_models=tuple(models), llm_daily_cap=cap)
    keys = env.app.state.agent.keys
    keys._factory = lambda: client          # 密钥仓库的"拉模型列表"也走假上游
    brain = ModelBrain(settings, env.app.state.engine, env.clock,
                       client_factory=lambda: client, keys=keys)
    env.app.state.agent.brain = brain
    env.app.state.agent.model = brain
    return brain


def _add_key(env, token, **kw):
    body = {"provider": "openai", "base_url": "https://api.openai.com/v1",
            "api_key": "sk-test-abcdefgh1234", "label": "我的", "models": ["gpt-4o-mini"]}
    body.update(kw)
    return env.client.post("/v2/agent/keys", headers=hdr(token), json=body)


# ---------------------------------------------------------------- 存取

def test_key_is_encrypted_and_never_echoed(open_reg):
    token = make_owner(open_reg, name="boss")
    r = _add_key(open_reg, token)
    assert r.status_code == 201, r.text
    key = r.json()["key"]
    assert key["key_hint"] == "sk-t…1234"
    assert "sk-test-abcdefgh1234" not in r.text
    assert key["models"] == ["gpt-4o-mini"]
    # 落库的是密文：表里搜不到明文
    with open_reg.app.state.engine.begin() as c:
        blob = c.execute(text("SELECT key_cipher FROM agent_api_keys")).scalar()
    assert b"sk-test-abcdefgh1234" not in bytes(blob)
    # 列表接口同样不回显明文
    listing = open_reg.client.get("/v2/agent/keys", headers=hdr(token)).json()
    assert listing["keys"][0]["key_hint"] == "sk-t…1234"
    assert "sk-test" not in json.dumps(listing)
    assert {p["id"] for p in listing["providers"]} >= {"openai", "volcengine", "custom"}


def test_key_validation(open_reg):
    token = make_owner(open_reg, name="boss")
    bad_url = _add_key(open_reg, token, base_url="http://api.openai.com/v1")
    assert bad_url.status_code == 422 and bad_url.json()["code"] == "key_invalid"
    short = _add_key(open_reg, token, api_key="short")
    assert short.status_code == 422
    spaced = _add_key(open_reg, token, api_key="sk-abc def ghijkl")
    assert spaced.status_code == 422
    unknown = _add_key(open_reg, token, provider="nope")
    assert unknown.status_code == 422
    # custom 必须自己填地址
    custom = _add_key(open_reg, token, provider="custom", base_url="")
    assert custom.status_code == 422


def test_same_provider_updates_instead_of_duplicating(open_reg):
    token = make_owner(open_reg, name="boss")
    assert _add_key(open_reg, token).status_code == 201
    again = _add_key(open_reg, token, api_key="sk-second-99998888")
    assert again.status_code == 201
    keys = open_reg.client.get("/v2/agent/keys", headers=hdr(token)).json()["keys"]
    assert len(keys) == 1 and keys[0]["key_hint"] == "sk-s…8888"


def test_refresh_models_from_provider(open_reg):
    token = make_owner(open_reg, name="boss")
    listing = _Resp(200, {"data": [{"id": "gpt-4o"}, {"id": "gpt-4o"}, {"id": "o3-mini"}]})
    client = _Client(gets=[listing, _Resp(200, {"data": [{"id": "gpt-4o"}, {"id": "gpt-4o"}, {"id": "o3-mini"}]})])
    _install_brain(open_reg, client)
    # 添加时没填模型 → 服务端自动拉一次；再手动刷新一次
    key = _add_key(open_reg, token, models=[]).json()["key"]
    assert key["models"] == ["gpt-4o", "o3-mini"]
    r = open_reg.client.post(f"/v2/agent/keys/{key['id']}/models", headers=hdr(token))
    assert r.status_code == 200, r.text
    assert r.json()["models"] == ["gpt-4o", "o3-mini"]
    assert client.calls[0][1].endswith("/models")
    assert client.calls[0][3] == "Bearer sk-test-abcdefgh1234"


def test_refresh_models_reports_bad_key(open_reg):
    token = make_owner(open_reg, name="boss")
    client = _Client(gets=[_Resp(401, {})])
    _install_brain(open_reg, client)
    key = _add_key(open_reg, token).json()["key"]
    r = open_reg.client.post(f"/v2/agent/keys/{key['id']}/models", headers=hdr(token))
    assert r.status_code == 502 and r.json()["code"] == "model_fetch_failed"
    assert "拒绝" in r.json()["detail"]


def test_manual_models_saved(open_reg):
    token = make_owner(open_reg, name="boss")
    key = _add_key(open_reg, token, models=[]).json()["key"]
    r = open_reg.client.put(f"/v2/agent/keys/{key['id']}/models", headers=hdr(token),
                            json={"models": ["ep-2026abc", "ep-2026abc"]})
    assert r.status_code == 200
    assert r.json()["key"]["models"] == ["ep-2026abc"]


# ---------------------------------------------------------------- 调用与额度

def test_own_key_call_is_not_counted(open_reg):
    token = make_owner(open_reg, name="boss")
    uid = _uid(open_reg, token)
    client = _Client(posts=[_Resp(200, {"choices": [{"message": {"content": "自己的模型回答"}}]})])
    brain = _install_brain(open_reg, client, cap=1)   # 服务端没密钥、完整版上限只有 1 次
    key = _add_key(open_reg, token).json()["key"]

    body = open_reg.client.post("/v2/agent/chat", headers=hdr(token), json={"message": "你好"}).json()
    assert body["reply"] == "自己的模型回答"
    assert body["engine"] == "model" and body["model"] == "gpt-4o-mini"
    assert client.calls[0][1] == "https://api.openai.com/v1/chat/completions"
    assert brain.calls_today(uid) == 0            # 自有密钥不计次

    # 连发三次也不会被上限拦住
    for _ in range(3):
        client.posts.append(_Resp(200, {"choices": [{"message": {"content": "再来"}}]}))
        again = open_reg.client.post("/v2/agent/chat", headers=hdr(token), json={"message": "继续"}).json()
        assert again["engine"] == "model"
    st = open_reg.client.get("/v2/agent/status", headers=hdr(token)).json()
    assert st["engine"] == "model" and st["limit"]["unlimited"] is True
    assert st["limit"]["reason"] == "own_key"
    assert st["selection"]["source"] == "own" and st["selection"]["key_id"] == key["id"]


def test_own_key_failure_falls_back_to_rules(open_reg):
    token = make_owner(open_reg, name="boss")
    client = _Client(posts=[_Resp(401, {})])
    _install_brain(open_reg, client)              # 服务端没有密钥
    _add_key(open_reg, token)
    body = open_reg.client.post("/v2/agent/chat", headers=hdr(token), json={"message": "你好"}).json()
    assert body["engine"] == "rules" and body["reason"] == "own_key_failed"
    keys = open_reg.client.get("/v2/agent/keys", headers=hdr(token)).json()["keys"]
    assert keys[0]["last_error"] == "http_401"


def test_own_key_failure_falls_back_to_server_key(open_reg):
    token = make_owner(open_reg, name="boss")
    client = _Client(posts=[_Resp(401, {}),
                            _Resp(200, {"choices": [{"message": {"content": "服务端兜底"}}]})])
    _install_brain(open_reg, client, key="k-server", models=("m1",))
    _add_key(open_reg, token)
    body = open_reg.client.post("/v2/agent/chat", headers=hdr(token), json={"message": "你好"}).json()
    assert body["reply"] == "服务端兜底" and body["engine"] == "model"
    # 兜底走的是服务端密钥，所以计了 1 次
    assert open_reg.client.get("/v2/agent/status", headers=hdr(token)).json()["calls_today"] == 1


def test_full_cap_stops_but_admin_is_unlimited(open_reg):
    full = make_owner(open_reg, name="boss")
    admin = make_owner(open_reg, name="root")
    admin_uid = _uid(open_reg, admin)          # 先拿 id 再开事务，否则会自己锁自己
    with open_reg.app.state.engine.begin() as c:
        c.execute(text("UPDATE users SET tier='admin' WHERE id=:u"), {"u": admin_uid})
    client = _Client(posts=[_Resp(200, {"choices": [{"message": {"content": "答"}}]})] * 3)
    _install_brain(open_reg, client, key="k-server", models=("m1",), cap=1)

    first = open_reg.client.post("/v2/agent/chat", headers=hdr(full), json={"message": "1"}).json()
    assert first["engine"] == "model"
    second = open_reg.client.post("/v2/agent/chat", headers=hdr(full), json={"message": "2"}).json()
    assert second["engine"] == "rules" and second["reason"] == "daily_cap"

    # 管理员用同一份服务端密钥：不受上限限制
    a1 = open_reg.client.post("/v2/agent/chat", headers=hdr(admin), json={"message": "1"}).json()
    a2 = open_reg.client.post("/v2/agent/chat", headers=hdr(admin), json={"message": "2"}).json()
    assert a1["engine"] == "model" and a2["engine"] == "model"
    st = open_reg.client.get("/v2/agent/status", headers=hdr(admin)).json()
    assert st["limit"]["unlimited"] is True and st["limit"]["reason"] == "admin"
    assert st["can_edit_cap"] is True


def test_switch_back_to_server_and_delete(open_reg):
    token = make_owner(open_reg, name="boss")
    key = _add_key(open_reg, token).json()["key"]
    assert open_reg.client.get("/v2/agent/status", headers=hdr(token)).json()["selection"]["source"] == "own"

    back = open_reg.client.put("/v2/agent/model", headers=hdr(token), json={"source": "server"})
    assert back.status_code == 200 and back.json()["selection"]["source"] == "server"

    own = open_reg.client.put("/v2/agent/model", headers=hdr(token),
                              json={"source": "own", "key_id": key["id"], "model": "gpt-4o-mini"})
    assert own.status_code == 200 and own.json()["selection"]["model"] == "gpt-4o-mini"

    # 选一个不存在的模型 → 422
    assert open_reg.client.put("/v2/agent/model", headers=hdr(token),
                               json={"source": "own", "key_id": key["id"], "model": "nope"}).status_code == 422

    assert open_reg.client.delete(f"/v2/agent/keys/{key['id']}", headers=hdr(token)).status_code == 204
    st = open_reg.client.get("/v2/agent/status", headers=hdr(token)).json()
    assert st["keys"] == [] and st["selection"]["source"] == "server" and st["engine"] == "rules"


def test_keys_are_per_account(open_reg):
    ta = make_owner(open_reg, name="owner_a")
    tb = make_owner(open_reg, name="owner_b")
    key = _add_key(open_reg, ta).json()["key"]
    assert open_reg.client.get("/v2/agent/keys", headers=hdr(tb)).json()["keys"] == []
    assert open_reg.client.delete(f"/v2/agent/keys/{key['id']}", headers=hdr(tb)).status_code == 204
    # 别人的密钥不能被删掉
    assert len(open_reg.client.get("/v2/agent/keys", headers=hdr(ta)).json()["keys"]) == 1
    # 也不能把自己的选择指到别人的密钥上
    r = open_reg.client.put("/v2/agent/model", headers=hdr(tb),
                            json={"source": "own", "key_id": key["id"], "model": "gpt-4o-mini"})
    assert r.status_code == 422


def test_daily_cap_is_editable_by_designated_admin(open_reg):
    """Agent 页面上改的"完整版每日上限"走的是 limits.json 那一套。"""
    from conftest import register

    res = register(open_reg, name="luckyrichor")
    token = res.json()["session"]["token"]
    uid = _uid(open_reg, token)
    with open_reg.app.state.engine.begin() as c:
        c.execute(text("UPDATE users SET tier='admin' WHERE id=:u"), {"u": uid})

    r = open_reg.client.put("/v2/admin/limits", headers=hdr(token), json={"llm_daily_cap": 55})
    assert r.status_code == 200, r.text
    assert r.json()["values"]["llm_daily_cap"] == 55
    assert open_reg.client.get("/v2/agent/status", headers=hdr(token)).json()["daily_cap"] == 55
    # 越界拒绝
    assert open_reg.client.put("/v2/admin/limits", headers=hdr(token),
                               json={"llm_daily_cap": -1}).status_code == 422
    # 完整版改不了
    other = make_owner(open_reg, name="boss")
    assert open_reg.client.put("/v2/admin/limits", headers=hdr(other),
                               json={"llm_daily_cap": 10}).status_code == 403


# ---------------------------------------------------------------- SSRF：地址不能指向内网

def test_base_url_rejects_ssrf_targets(open_reg):
    """自带密钥的地址是用户填的、服务端会去请求 → 本机 / 内网 / 云元数据一律拒。"""
    token = make_owner(open_reg, name="boss")
    for url in ("https://127.0.0.1/v1",
                "https://10.0.0.8/v1",
                "https://192.168.1.1/v1",
                "https://169.254.169.254/latest/meta-data",
                "https://100.64.1.1/v1",
                "https://[::1]/v1",
                "https://[::ffff:127.0.0.1]/v1",
                "https://localhost/v1",
                "https://api.internal/v1",
                "https://metadata.tencentyun.com/v1",
                "https://db/v1"):
        r = _add_key(open_reg, token, provider="custom", base_url=url)
        assert r.status_code == 422, url
        assert r.json()["code"] == "key_invalid", url
    # 一条都没存进去
    assert open_reg.client.get("/v2/agent/keys", headers=hdr(token)).json()["keys"] == []


def test_base_url_rejects_hostname_resolving_to_private(open_reg, monkeypatch):
    """域名本身看着正常，但解析到内网 —— 保存时就拦住，不用等第一次调用。"""
    from getmedia import netguard

    monkeypatch.setattr(netguard, "_RESOLVER", lambda host, port: ["10.1.2.3"])
    token = make_owner(open_reg, name="boss")
    r = _add_key(open_reg, token, provider="custom", base_url="https://gateway.example.com/v1")
    assert r.status_code == 422 and r.json()["code"] == "key_invalid"
    assert "内网" in r.json()["detail"]


def test_chat_refuses_unsafe_url_even_if_saved_earlier(open_reg, monkeypatch):
    """DNS 重绑定：保存时解析到公网，调用时解析到本机 → 请求一次都不发。"""
    from getmedia import netguard

    token = make_owner(open_reg, name="boss")
    client = _Client(posts=[_Resp(200, {"choices": [{"message": {"content": "不该被调用"}}]})])
    _install_brain(open_reg, client)              # 服务端没有密钥，只能靠自有密钥
    _add_key(open_reg, token, provider="custom", base_url="https://gateway.example.com/v1")

    monkeypatch.setattr(netguard, "_RESOLVER", lambda host, port: ["127.0.0.1"])
    body = open_reg.client.post("/v2/agent/chat", headers=hdr(token), json={"message": "你好"}).json()
    assert body["engine"] == "rules" and body["reason"] == "own_key_failed"
    assert client.calls == []                     # 没发出去
    keys = open_reg.client.get("/v2/agent/keys", headers=hdr(token)).json()["keys"]
    assert keys[0]["last_error"] == "unsafe_url"


def test_refresh_models_refuses_unsafe_url(open_reg, monkeypatch):
    from getmedia import netguard

    token = make_owner(open_reg, name="boss")
    client = _Client(gets=[_Resp(200, {"data": [{"id": "gpt-4o"}]})])
    _install_brain(open_reg, client)
    key = _add_key(open_reg, token).json()["key"]

    monkeypatch.setattr(netguard, "_RESOLVER", lambda host, port: ["169.254.169.254"])
    r = open_reg.client.post(f"/v2/agent/keys/{key['id']}/models", headers=hdr(token))
    assert r.status_code == 502 and r.json()["code"] == "model_fetch_failed"
    assert "内网" in r.json()["detail"]
    assert client.calls == []
