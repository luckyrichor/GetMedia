import shutil
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from getmedia.alerts import RecordingAlertSink
from getmedia.api import create_app
from getmedia.config import testing_settings

ROOT = Path(__file__).resolve().parents[2]


class Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, s):
        self.t += s


@pytest.fixture
def env(tmp_path):
    legal = tmp_path / "legal"
    legal.mkdir()
    for f in ("user-agreement.md", "privacy-policy.md"):
        shutil.copy(ROOT / "docs" / "legal" / f, legal / f)
    settings = testing_settings(tmp_path, legal)
    clock, alerts = Clock(), RecordingAlertSink()
    app = create_app(settings, clock=clock, alerts=alerts)
    client = TestClient(app, base_url="https://testserver")

    class E: pass
    e = E()
    e.settings, e.clock, e.alerts, e.app, e.client, e.legal_dir, e.tmp = settings, clock, alerts, app, client, legal, tmp_path
    e.svc = app.state.svc
    return e


@pytest.fixture
def open_reg(env):
    env.app.state.runtime.write(registration_open=True)
    return env


@pytest.fixture(autouse=True)
def _fake_dns(monkeypatch):
    """单测不碰真 DNS：域名一律解析成一个公网地址，要测"解析到内网"的用例自己覆盖。"""
    from getmedia import netguard

    monkeypatch.setattr(netguard, "_RESOLVER", lambda host, port: ["1.1.1.1"])


def consent_body(env):
    d = env.client.get("/v2/legal").json()["documents"]
    return {k: {"version": d[k]["version"], "sha256": d[k]["sha256"]} for k in ("user_agreement", "privacy_policy")}


def register(env, name="alice", password="correct horse 1", channel="android", **kw):
    body = {"login_name": name, "password": password, "consent": consent_body(env),
            "client": {"channel": channel, "app_version": "0.1.0", "os": "Android 14", "device": "Pixel"}}
    body.update(kw)
    return env.client.post("/account/register", json=body)


def login(env, name="alice", password="correct horse 1", channel="android", **kw):
    body = {"login_name": name, "password": password, "client": {"channel": channel, "device": kw.pop("device", "Pixel")}}
    body.update(kw)
    return env.client.post("/account/login", json=body)


def hdr(token):
    return {"X-GetMedia-Session": token}


def make_owner(env, name="boss", password="correct horse 1"):
    """注册一个账号并把它升为完整版（full）；返回会话令牌。

    直接改库而不是走接口：目前没有"提权"接口，也不应该有（管理员授予走 admin 接口）。
    """
    from sqlalchemy import text

    r = register(env, name=name, password=password)
    token = r.json()["session"]["token"]
    uid = env.client.get("/account/me", headers=hdr(token)).json()["id"]
    with env.app.state.engine.begin() as c:
        c.execute(text("UPDATE users SET tier='full' WHERE id=:u"), {"u": uid})
    return token


def make_admin(env, name="root", password="correct horse 1"):
    """注册一个账号并升为管理员（admin）；返回会话令牌。"""
    from sqlalchemy import text

    r = register(env, name=name, password=password)
    token = r.json()["session"]["token"]
    uid = env.client.get("/account/me", headers=hdr(token)).json()["id"]
    with env.app.state.engine.begin() as c:
        c.execute(text("UPDATE users SET tier='admin' WHERE id=:u"), {"u": uid})
    return token


def admin_token(env):
    """同一个 env 里只要一个管理员（登录名唯一），重复调用返回同一令牌。"""
    tok = getattr(env, "_admin_token", None)
    if tok is None:
        tok = env._admin_token = make_admin(env)
    return tok


@pytest.fixture
def tts_env(tmp_path):
    """启用 TTS 的环境：唯一管理员叫 luckyrichor，工作机用 TestClient 直连同一个库。

    暂存上限压到 1 KiB，方便在用例里精确触发容量拒绝；单文件上限 100 KB。
    """
    from getmedia.tts_worker_app import create as create_worker
    from sqlalchemy import text

    legal = tmp_path / "legal"
    legal.mkdir()
    for f in ("user-agreement.md", "privacy-policy.md"):
        shutil.copy(ROOT / "docs" / "legal" / f, legal / f)
    settings = testing_settings(tmp_path, legal).with_(
        tts_enabled=True,
        tts_worker_token="worker-secret",
        tts_worker_hosts=("testclient",),
        tts_staging_limit_bytes=1024,
        tts_max_file_bytes=100_000,
        tts_lease_seconds=60,
        tts_online_seconds=60,
    )
    clock, alerts = Clock(), RecordingAlertSink()
    app = create_app(settings, clock=clock, alerts=alerts)
    app.state.runtime.write(registration_open=True)
    client = TestClient(app, base_url="https://testserver")

    class E:
        pass

    e = E()
    e.settings, e.clock, e.alerts, e.app, e.client = settings, clock, alerts, app, client
    e.tmp, e.svc = tmp_path, app.state.svc

    res = register(e, name="luckyrichor")
    token = res.json()["session"]["token"]
    uid = client.get("/account/me", headers=hdr(token)).json()["id"]
    with app.state.engine.begin() as c:
        c.execute(text("UPDATE users SET tier='admin' WHERE id=:u"), {"u": uid})
    e.admin_token = token
    e.h = hdr(token)
    e.worker = create_worker(settings, clock=clock)
    e.wclient = TestClient(e.worker, base_url="https://worker")
    e.wh = {"Authorization": f"Bearer {settings.tts_worker_token}"}
    return e
