"""P2e-扫码：B 站登录二维码 → 轮询 → Cookie 落库。

不碰网络：``QrLogin`` 的 fetch 由假实现替掉，测的是"状态机 + 落盘路径 + 不越权"。
"""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from conftest import consent_body, hdr, make_owner
from getmedia.alerts import RecordingAlertSink
from getmedia.api import create_app
from getmedia.config import testing_settings as make_settings
from getmedia.platform_qr import QrError, QrLogin, cookie_from_redirect

ROOT = Path(__file__).resolve().parents[2]
SCAN_URL = "https://account.bilibili.com/h5/account-h5/auth/scan-web?navhide=1&callback=close&qrcode_key=KEY1&from="
# 成功跳转里的查询串（注意 SESSDATA 里的 %2C 必须原样保留）
DONE_URL = ("https://passport.biligame.com/crossDomain?DedeUserID=42&DedeUserID__ckMd5=ck"
            "&Expires=1800000000&SESSDATA=abc%2Cdef&bili_jct=jct&gourl=https%3A%2F%2Fwww.bilibili.com")


class FakeQr(QrLogin):
    """把平台接口换成脚本：``states`` 依次消费，最后一项会一直重复。"""

    def __init__(self, *states: str):
        super().__init__()
        self.states = list(states) or ["waiting"]
        self.calls: list[str] = []

    def generate(self, platform: str) -> dict:
        self.calls.append(f"generate:{platform}")
        if not self.supports(platform):
            raise QrError("qr_unsupported", "这个平台暂不支持扫码登录，请用导入 Cookie", 400)
        return {"qrcode_key": "KEY1", "url": SCAN_URL,
                "image": "data:image/png;base64,iVBORw0KGgo="}

    def poll(self, platform: str, qrcode_key: str) -> dict:
        self.calls.append(f"poll:{qrcode_key}")
        state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
        if state == "boom":
            raise QrError("qr_poll_failed", "查询扫码状态失败，请稍后再试")
        if state == "done":
            return {"state": "done", "cookie": cookie_from_redirect(DONE_URL)}
        return {"state": state, "cookie": {}}


def build(tmp_path, qr=None):
    tmp_path.mkdir(parents=True, exist_ok=True)
    legal = tmp_path / "legal"
    legal.mkdir()
    for f in ("user-agreement.md", "privacy-policy.md"):
        shutil.copy(ROOT / "docs" / "legal" / f, legal / f)
    settings = make_settings(tmp_path, legal)
    app = create_app(settings, clock=lambda: 1_800_000_000.0, alerts=RecordingAlertSink(), qr_login=qr)
    app.state.runtime.write(registration_open=True)
    client = TestClient(app, base_url="https://testserver")

    class E:
        pass

    e = E()
    e.settings, e.app, e.client, e.tmp = settings, app, client, tmp_path
    e.token = make_owner(e, name="boss")
    e.uid = client.get("/account/me", headers=hdr(e.token)).json()["id"]
    return e


def start_qr(env, token=None, platform="bilibili"):
    return env.client.post("/account/platform-auth/start", headers=hdr(token or env.token),
                           json={"platform": platform, "method": "qr"})


def poll(env, sid, token=None):
    return env.client.post("/account/platform-auth/qr/poll", headers=hdr(token or env.token),
                           json={"session_id": sid})


def test_start_returns_scannable_image(tmp_path):
    env = build(tmp_path, FakeQr("waiting"))
    r = start_qr(env)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["method"] == "qr" and body["status"] == "pending"
    assert body["qr_url"] == SCAN_URL
    assert body["qr_image"].startswith("data:image/png;base64,")
    assert body["qr_state"] == "waiting"
    # 会话里存的 key 与扫码地址里的 key 一致，但响应里不额外回显这个字段
    assert "qr_key" not in r.text
    with env.app.state.engine.begin() as c:
        key = c.execute(text("SELECT qr_key, method FROM platform_auth_sessions WHERE id=:i"),
                        {"i": body["session_id"]}).first()
    assert tuple(key) == ("KEY1", "qr")


def test_waiting_scanned_then_done_binds(tmp_path):
    env = build(tmp_path, FakeQr("waiting", "scanned", "done"))
    sid = start_qr(env).json()["session_id"]

    first = poll(env, sid).json()
    assert first["status"] == "pending" and first["qr_state"] == "waiting"
    second = poll(env, sid).json()
    assert second["status"] == "pending" and second["qr_state"] == "scanned"

    done = poll(env, sid)
    assert done.status_code == 200, done.text
    assert done.json()["status"] == "done" and done.json()["bound"] is True
    assert "SESSDATA" not in done.text          # 响应绝不回显 Cookie
    assert done.json()["cookie_count"] == 5     # gourl 被剔掉

    b = env.client.get("/account/platform-bindings", headers=hdr(env.token)).json()
    assert b["bindings"][0]["platform"] == "bilibili"
    assert b["bindings"][0]["source"] == "qr"
    assert b["credentials"][0]["decryptable"] is True

    # Cookie 文件按账号落名，SESSDATA 的 %2C 原样保留（解码了 B 站就不认）
    p = Path(env.settings.creator_cookie_dir) / f"bilibili.{env.uid}.txt"
    assert p.is_file() and oct(p.stat().st_mode & 0o777) == "0o600"
    text_ = p.read_text()
    assert "SESSDATA\tabc%2Cdef" in text_ and "gourl" not in text_

    # 已经完成：再轮询直接回 done，不再打平台
    calls = len(env.app.state.platform_auth.qr.calls)
    again = poll(env, sid).json()
    assert again["status"] == "done" and len(env.app.state.platform_auth.qr.calls) == calls


def test_expired_qr_stops_asking_upstream(tmp_path):
    env = build(tmp_path, FakeQr("expired"))
    sid = start_qr(env).json()["session_id"]
    assert poll(env, sid).json()["status"] == "expired"
    calls = len(env.app.state.platform_auth.qr.calls)
    assert poll(env, sid).json()["status"] == "expired"
    assert len(env.app.state.platform_auth.qr.calls) == calls


def test_session_timeout_expires_without_upstream(tmp_path):
    env = build(tmp_path, FakeQr("waiting"))
    sid = start_qr(env).json()["session_id"]
    env.app.state.platform_auth.clock = lambda: 1_800_000_000.0 + 10_000  # 会话 600 秒
    calls = len(env.app.state.platform_auth.qr.calls)
    assert poll(env, sid).json()["status"] == "expired"
    assert len(env.app.state.platform_auth.qr.calls) == calls


def test_poll_reads_cookie_from_set_cookie_header():
    """B 站新版把登录凭据放在 Set-Cookie 里、``data.url`` 是空的。

    只认 url 查询串就会「拿到成功却没有 SESSDATA」，而这次二维码已被消费，
    下一次轮询只剩「已失效」——用户看到的就是"扫码后显示已过期"。
    """
    def fetch(url, params=None):
        return ({"code": 0, "data": {"code": 0, "url": "", "refresh_token": "rt"}},
                {"SESSDATA": "abc%2Cdef", "bili_jct": "jct", "DedeUserID": "42"})

    out = QrLogin(fetch=fetch).poll("bilibili", "KEY1")
    assert out["state"] == "done" and out["cookie_source"] == "set-cookie"
    assert out["cookie"]["SESSDATA"] == "abc%2Cdef"


def test_poll_prefers_url_params_and_merges_the_rest():
    def fetch(url, params=None):
        return ({"code": 0, "data": {"code": 0, "url": DONE_URL}}, {"SESSDATA": "from-header", "buvid3": "x"})

    out = QrLogin(fetch=fetch).poll("bilibili", "KEY1")
    assert out["cookie_source"] == "url"
    assert out["cookie"]["SESSDATA"] == "abc%2Cdef"      # url 里的优先
    assert out["cookie"]["buvid3"] == "x"                # Set-Cookie 补缺


def test_done_without_any_cookie_marks_session_failed(tmp_path):
    class NoCookie(FakeQr):
        def poll(self, platform, qrcode_key):
            return {"state": "done", "cookie": {}, "cookie_source": None}

    env = build(tmp_path, NoCookie())
    sid = start_qr(env).json()["session_id"]
    r = poll(env, sid)
    assert r.status_code == 502 and r.json()["code"] == "qr_no_cookie"
    with env.app.state.engine.begin() as c:
        assert c.execute(text("SELECT status FROM platform_auth_sessions WHERE id=:i"),
                         {"i": sid}).scalar() == "failed"
    # 失败的会话再轮询不会去打平台，也不会自己变成 done
    calls = len(env.app.state.platform_auth.qr.calls)
    assert poll(env, sid).json()["status"] == "failed"
    assert len(env.app.state.platform_auth.qr.calls) == calls


def test_qr_session_lives_three_minutes(tmp_path):
    env = build(tmp_path, FakeQr("waiting"))
    body = start_qr(env).json()
    assert body["expires_at"] - int(1_800_000_000.0) == 180


def test_douyin_has_no_qr(tmp_path):
    env = build(tmp_path, FakeQr("waiting"))
    r = start_qr(env, platform="douyin")
    assert r.status_code == 400 and r.json()["code"] == "qr_unsupported"
    # 建会话失败时不留半截记录
    with env.app.state.engine.begin() as c:
        assert c.execute(text("SELECT COUNT(*) FROM platform_auth_sessions")).scalar() == 0


def test_upstream_failure_is_reported_not_500(tmp_path):
    class Broken(FakeQr):
        def generate(self, platform):
            raise QrError("qr_upstream_failed", "暂时连不上平台的登录服务")

    env = build(tmp_path, Broken())
    r = start_qr(env)
    assert r.status_code == 502 and r.json()["code"] == "qr_upstream_failed"

    env2 = build(tmp_path / "b", FakeQr("boom"))
    sid = start_qr(env2).json()["session_id"]
    assert poll(env2, sid).json()["code"] == "qr_poll_failed"


def test_poll_other_account_session_is_404(tmp_path):
    env = build(tmp_path, FakeQr("done"))
    sid = start_qr(env).json()["session_id"]
    other = env.client.post("/account/register", json={
        "login_name": "other", "password": "correct horse 1", "age_confirmed": True,
        "consent": consent_body(env), "client": {"channel": "android"}}).json()["session"]["token"]
    with env.app.state.engine.begin() as c:
        c.execute(text("UPDATE users SET tier='full' WHERE login_name_norm='other'"))
    assert poll(env, sid, token=other).status_code == 404
    # 别人的会话不会因此被完成
    with env.app.state.engine.begin() as c:
        assert c.execute(text("SELECT status FROM platform_auth_sessions WHERE id=:i"),
                         {"i": sid}).scalar() == "pending"


def test_poll_rejects_cookie_session(tmp_path):
    env = build(tmp_path, FakeQr("done"))
    sid = env.client.post("/account/platform-auth/start", headers=hdr(env.token),
                          json={"platform": "bilibili", "method": "cookie"}).json()["session_id"]
    r = poll(env, sid)
    assert r.status_code == 409 and r.json()["code"] == "not_qr_session"


@pytest.mark.parametrize("method", ["qr", "webview", "cookie"])
def test_platforms_advertise_methods(tmp_path, method):
    env = build(tmp_path, FakeQr("waiting"))
    body = env.client.get("/account/platforms", headers=hdr(env.token)).json()
    bili = next(p for p in body["platforms"] if p["platform"] == "bilibili")
    douyin = next(p for p in body["platforms"] if p["platform"] == "douyin")
    assert method in bili["methods"]
    if method == "qr":
        assert "qr" not in douyin["methods"]
