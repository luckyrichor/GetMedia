import io
import json
import shutil
import sqlite3
from pathlib import Path

import pytest
from sqlalchemy import text

from conftest import hdr, login, make_admin, make_owner, register
from getmedia.cli import main as cli
from getmedia.config import MailConfig

PW = "correct horse 1"


def run(env, *argv):
    out = io.StringIO()
    rc = cli(list(argv), env.settings, out)
    return rc, out.getvalue()


def q(env, sql, *a):
    with env.app.state.engine.begin() as c:
        return c.exec_driver_sql(sql, a).fetchall()


@pytest.fixture
def u(open_reg):
    r = register(open_reg)
    return open_reg, r.json()["session"]["token"]


def test_delete_requires_password_and_revokes(u):
    env, tok = u
    assert env.client.request("DELETE", "/account/me", json={"password": "wrong password 9"}, headers=hdr(tok)).status_code == 401
    r = env.client.request("DELETE", "/account/me", json={"password": PW}, headers=hdr(tok))
    assert r.status_code == 200 and r.json()["delete_at"] == int(env.clock()) + 7 * 86400
    assert env.client.get("/account/me", headers=hdr(tok)).status_code == 401
    # 冻结期内：密码对但账号在注销中，明确告知（不知道密码的人仍只拿到 401）
    r = login(env)
    assert r.status_code == 403 and r.json()["code"] == "account_pending_deletion"


def test_cooldown_then_physical_delete_with_ledger(u):
    env, tok = u
    uid = env.client.get("/account/me", headers=hdr(tok)).json()["id"]
    env.client.post("/v2/feedback", data={"text": "hi", "idempotency_key": "key-00000001"}, headers=hdr(tok))
    env.client.request("DELETE", "/account/me", json={"password": PW}, headers=hdr(tok))
    ops = env.app.state.ops
    env.clock.advance(6 * 86400)
    assert ops.run_deletions() == 0 and q(env, "select count(*) from users")[0][0] == 1
    env.clock.advance(2 * 86400)
    assert ops.run_deletions() == 1
    assert q(env, "select count(*) from users")[0][0] == 0
    assert q(env, "select count(*) from feedback")[0][0] == 0
    assert q(env, "select count(*) from sessions")[0][0] == 0
    assert uid in ops.ledger_ids() and q(env, "select user_id from deletion_ledger")[0][0] == uid
    assert ops.run_deletions() == 0
    assert register(env).status_code == 201  # 登录名可再次使用


def test_stale_admin_deletion_request_is_cleaned_without_deleting(open_reg):
    token = make_admin(open_reg)
    uid = open_reg.client.get("/account/me", headers=hdr(token)).json()["id"]
    with open_reg.app.state.engine.begin() as c:
        c.execute(text("UPDATE users SET status='pending_deletion' WHERE id=:u"), {"u": uid})
        c.execute(text("INSERT INTO deletion_requests(user_id,requested_at,execute_at) VALUES(:u,:n,:n)"),
                  {"u": uid, "n": int(open_reg.clock()) - 86400})

    assert open_reg.app.state.ops.run_deletions() == 0
    assert [tuple(r) for r in q(open_reg, "select tier,status from users where id=?", uid)] == [("admin", "active")]
    assert q(open_reg, "select count(*) from deletion_requests where user_id=?", uid)[0][0] == 0
    assert q(open_reg, "select count(*) from deletion_ledger where user_id=?", uid)[0][0] == 0
    assert uid not in open_reg.app.state.ops.ledger_ids()
    assert open_reg.client.get("/account/me", headers=hdr(token)).status_code == 200


def test_cooldown_delete_clears_tracks(open_reg):
    """冻结期满后该账号的曲库行一起清空（P0-2 阶段 3 补的回归）。

    曲库行靠 `tracks.user_id ... ON DELETE CASCADE` 随账号删除，链路是
    `DELETE FROM users`（`ops.run_deletions`）→ 外键级联。以前只断言了 users/feedback/sessions，
    tracks 这一层没有用例盯着，换 schema 或有人把级联改成 SET NULL 都不会被发现。

    同时钉住冻结期内的行为：行必须还在，否则"冻结期内恢复账号"会变成恢复出一个空库。
    """
    env = open_reg
    tok = make_owner(env)
    uid = env.client.get("/account/me", headers=hdr(tok)).json()["id"]
    body = {"platform": "bilibili", "video_id": "BVcool0001", "page": 1, "media_type": "audio",
            "title": "冻结期里该被删掉的一条", "uploader": "某UP", "duration_sec": 12.5,
            "source_url": "https://www.bilibili.com/video/BVcool0001?p=1"}
    assert env.client.post("/v2/tracks", headers=hdr(tok), json=body).status_code == 200
    assert q(env, "select count(*) from tracks where user_id=?", uid)[0][0] == 1

    assert env.client.request("DELETE", "/account/me", json={"password": PW}, headers=hdr(tok)).status_code == 200
    env.clock.advance(6 * 86400)
    assert env.app.state.ops.run_deletions() == 0
    assert q(env, "select count(*) from tracks where user_id=?", uid)[0][0] == 1, "冻结期内不该删曲库行"

    env.clock.advance(2 * 86400)
    assert env.app.state.ops.run_deletions() == 1
    assert q(env, "select count(*) from tracks")[0][0] == 0, "账号物理删除后曲库行必须一起清空"
    assert q(env, "select count(*) from deletion_ledger where user_id=?", uid)[0][0] == 1


def test_cooldown_delete_removes_media_files_too(open_reg):
    """注销后盘上的文件也要删干净。

    记录是随 `DELETE FROM users` 级联走的，文件靠 `media_path` 指向——记录一删，就再也没人
    知道那几个文件属于谁，只能永远占着盘。所以 `run_deletions` 必须"先记名字、再删记录、最后删盘"。
    """
    env = open_reg
    tok = make_owner(env)
    r = env.client.post("/v2/tracks", headers=hdr(tok), json={
        "platform": "local", "video_id": "loc_feedface", "page": 1, "media_type": "audio",
        "title": "注销时该删掉的文件", "uploader": None, "duration_sec": 5.0, "source_url": ""})
    assert r.status_code == 200, r.text
    up = env.client.post(f"/v2/tracks/{r.json()['track']['id']}/file", headers=hdr(tok),
                         files={"file": ("a.mp3", b"x" * 4096, "application/octet-stream")})
    assert up.status_code == 200, up.text
    files = [p for p in (env.tmp / "media").iterdir() if p.is_file()]
    assert len(files) == 1

    assert env.client.request("DELETE", "/account/me", json={"password": PW}, headers=hdr(tok)).status_code == 200
    env.clock.advance(8 * 86400)
    assert env.app.state.ops.run_deletions() == 1
    assert not files[0].exists(), "注销后服务器上的文件必须一起删掉"


def test_cli_restore_account_in_cooldown(u):
    env, tok = u
    env.client.request("DELETE", "/account/me", json={"password": PW}, headers=hdr(tok))
    assert run(env, "restore-account", "alice")[0] == 0
    assert login(env).status_code == 200
    env.clock.advance(10 * 86400)
    assert env.app.state.ops.run_deletions() == 0


def test_cleanup_retention(u):
    env, tok = u
    env.client.post("/v2/heartbeat", json={"client": {"channel": "android"}}, headers=hdr(tok))
    env.clock.advance(31 * 86400)
    out = env.app.state.ops.cleanup()
    assert out["audit"] > 0 and out["rate_limits"] > 0 and out["heartbeats"] == 1
    assert q(env, "select count(*) from audit")[0][0] == 0
    assert q(env, "select count(*) from daily_stats")[0][0] >= 1  # 只剩数字，长期保留


def test_cleanup_prunes_diagnostic_logs(open_reg):
    """失败上报的记录与日志文件都吃 7 天保留期（不是全局那 30 天）。"""
    token = make_owner(open_reg, name="boss")
    r = open_reg.client.post("/v2/diagnostics/extractions", headers=hdr(token), json={
        "platform": "bilibili", "video_id": "BV1xx411c7mD", "stage": "extract",
        "error_code": "http_403", "detail": "平台要求验证", "log": "[+1s] 提取失败",
    })
    path = Path(open_reg.settings.diagnostics_dir) / r.json()["log_file"]
    assert path.is_file()

    # 6 天：还没到保留期，一条都不能动
    open_reg.clock.advance(6 * 86400)
    out = open_reg.app.state.ops.cleanup()
    assert out["diagnostic_logs"] == 0
    assert path.is_file()
    assert q(open_reg, "select count(*) from extraction_failures")[0][0] == 1

    # 第 8 天：记录与文件一起清掉
    open_reg.clock.advance(2 * 86400)
    out = open_reg.app.state.ops.cleanup()
    assert out["diagnostic_logs"] == 1
    assert not path.exists()
    assert q(open_reg, "select count(*) from extraction_failures")[0][0] == 0


def test_snapshot_rotation_and_permissions(u):
    env, _ = u
    ops = env.app.state.ops
    made = []
    for _i in range(9):
        env.clock.advance(60)
        p = ops.snapshot()
        made.append(p)
    left = ops._snaps()
    assert len(left) == 7 and all(ops.verify(p) for p in left)
    assert oct(env.settings.backup_dir.stat().st_mode & 0o777) == "0o700"
    assert oct(left[0].stat().st_mode & 0o777) == "0o600"
    assert run(env, "verify-backup")[0] == 0


def test_snapshot_failure_alerts(u, monkeypatch):
    env, _ = u
    import getmedia.ops as o
    monkeypatch.setattr(o, "snapshot_file", lambda *a: (_ for _ in ()).throw(OSError("disk")))
    assert env.app.state.ops.snapshot() is None
    assert any(k == "snapshot_failed" for k, _ in env.alerts.items)


def test_restore_replays_ledger(u, tmp_path):
    env, tok = u
    ops = env.app.state.ops
    uid = env.client.get("/account/me", headers=hdr(tok)).json()["id"]
    snap = ops.snapshot()  # 快照里还有该账号
    env.client.request("DELETE", "/account/me", json={"password": PW}, headers=hdr(tok))
    env.clock.advance(8 * 86400)
    ops.run_deletions()
    target = tmp_path / "restored" / "r.db"
    assert ops.restore(snap, target) == 1
    c = sqlite3.connect(target)
    assert c.execute("select count(*) from users where id=?", (uid,)).fetchone()[0] == 0
    with pytest.raises(FileExistsError):
        ops.restore(snap, target)


def test_ledger_replay_never_deletes_admin(open_reg, tmp_path):
    env = open_reg
    ops = env.app.state.ops
    admin = make_admin(env)
    admin_id = env.client.get("/account/me", headers=hdr(admin)).json()["id"]
    free = register(env, name="bob").json()["session"]["token"]
    free_id = env.client.get("/account/me", headers=hdr(free)).json()["id"]
    with env.app.state.engine.begin() as c:
        c.execute(text("UPDATE users SET status='pending_deletion' WHERE id=:u"), {"u": admin_id})
        c.execute(text("INSERT INTO deletion_requests(user_id,requested_at,execute_at) VALUES(:u,1,1)"),
                  {"u": admin_id})
    snap = ops.snapshot()
    # 模拟旧版本或人工损坏留下的台账：管理员编号也可能已经在文件里。
    ops._ledger_append(admin_id, int(env.clock()))
    ops._ledger_append(free_id, int(env.clock()))

    target = tmp_path / "restored-admin" / "r.db"
    assert ops.restore(snap, target) == 1
    c = sqlite3.connect(target)
    assert c.execute("SELECT tier,status FROM users WHERE id=?", (admin_id,)).fetchone() == ("admin", "active")
    assert c.execute("SELECT COUNT(*) FROM deletion_requests WHERE user_id=?", (admin_id,)).fetchone()[0] == 0
    assert c.execute("SELECT COUNT(*) FROM deletion_ledger WHERE user_id=?", (admin_id,)).fetchone()[0] == 0
    assert c.execute("SELECT COUNT(*) FROM users WHERE id=?", (free_id,)).fetchone()[0] == 0
    c.close()


def test_cli_accounts_owner_invite_registration(open_reg):
    env = open_reg
    rc, out = run(env, "create-account", "boss", "--owner", "--password", PW)
    assert rc == 0 and "恢复码" in out
    assert login(env, "boss").json()["account"]["tier"] == "full"
    tok = login(env, "boss").json()["session"]["token"]
    assert run(env, "disable", "boss")[0] == 0
    assert env.client.get("/account/me", headers=hdr(tok)).status_code == 401
    r = login(env, "boss")
    assert r.status_code == 403 and r.json()["code"] == "account_disabled"
    run(env, "enable", "boss")
    assert login(env, "boss").status_code == 200
    run(env, "unset-owner", "boss")
    assert login(env, "boss").json()["account"]["tier"] == "free"
    assert run(env, "create-account", "boss", "--password", PW)[0] == 1
    assert run(env, "registration", "close")[0] == 0 and register(env, "newbie").status_code == 403
    # 测试时钟固定在 1.8e9，CLI 用的是真实时间；给足天数，免得码在"未来"的测试时钟里已过期
    code = run(env, "invite", "--days", "400")[1].strip()
    assert register(env, "newbie", invite_code=code).status_code == 201
    rc, out = run(env, "stats")
    assert "注册总数：2" in out
    assert "login_ok" in run(env, "audit")[1]


def test_cli_cannot_demote_disable_or_expire_admin(open_reg):
    env = open_reg
    token = make_admin(env)
    uid = env.client.get("/account/me", headers=hdr(token)).json()["id"]
    commands = (
        ("disable", "root"),
        ("set-tier", "root", "free"),
        ("set-tier", "root", "full", "--months", "3"),
        ("set-owner", "root"),
        ("unset-owner", "root"),
    )
    for command in commands:
        assert run(env, *command)[0] == 1, command
    assert [tuple(r) for r in q(env, "select tier,status,tier_expires_at from users where id=?", uid)] == [("admin", "active", None)]
    assert q(env, "select count(*) from users")[0][0] == 1
    assert env.client.get("/account/me", headers=hdr(token)).status_code == 200


def test_cli_has_no_admin_creation_or_promotion(open_reg):
    assert run(open_reg, "create-account", "candidate", "--password", PW)[0] == 0
    for command in (("create-account", "second", "--admin"), ("set-tier", "candidate", "admin")):
        with pytest.raises(SystemExit) as exit_info:
            run(open_reg, *command)
        assert exit_info.value.code == 2
    assert q(open_reg, "select tier from users") == [("free",)]


def test_alert_mail_dedup_per_day(u):
    from getmedia.alerts import MailAlertSink
    env, _ = u
    sent = []
    cfg = MailConfig("to@example.invalid", "f@example.invalid", "h.example.invalid", 465, "ssl", "u", "p")
    sink = MailAlertSink(env.app.state.engine, env.settings.with_(mail=cfg), env.clock, sent.append)
    sink.notify("disk_high", "x"); sink.notify("disk_high", "y"); sink.notify("cert_expiring", "z")
    assert [m["Subject"] for m in sent] == ["[GetMedia 告警] disk_high", "[GetMedia 告警] cert_expiring"]
    env.clock.advance(86400)
    sink.notify("disk_high", "again")
    assert len(sent) == 3


def test_cert_and_disk_checks(u, tmp_path):
    from datetime import datetime, timedelta, timezone
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    env, _ = u
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "x")])
    nb = datetime.fromtimestamp(env.clock(), timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(1).not_valid_before(nb - timedelta(days=1)).not_valid_after(nb + timedelta(hours=10))
            .sign(key, hashes.SHA256()))
    pem = tmp_path / "c.pem"
    pem.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    ops = env.app.state.ops
    ops.s = env.settings.with_(cert_path=pem)
    assert ops.health_checks() == ["cert"]
    assert any(k == "cert_expiring" for k, _ in env.alerts.items)
    ops.s = env.settings.with_(cert_path=pem, disk_alert_pct=0)
    assert "disk" in ops.health_checks()


# ---------- 部署辅助命令：alert / mail-test ----------

def _mail_env(open_reg):
    cfg = MailConfig("to@example.invalid", "f@example.invalid", "h.example.invalid", 465, "ssl", "u", "p")
    open_reg.settings = open_reg.settings.with_(mail=cfg)
    return open_reg


def test_cli_alert_dedup_and_validation(open_reg, monkeypatch):
    from getmedia.feedback import FeedbackService
    sent = []
    monkeypatch.setattr(FeedbackService, "mailer", lambda self, msg: sent.append(msg))
    env = _mail_env(open_reg)
    assert run(env, "alert", "cert_renew_failed", "退出码 1")[0] == 0
    assert run(env, "alert", "cert_renew_failed", "退出码 1")[0] == 0   # 同类同日第二次不再发
    assert [m["Subject"] for m in sent] == ["[GetMedia 告警] cert_renew_failed"]
    assert run(env, "alert", "Bad Kind\r\nBcc: x@example.invalid")[0] == 1  # 类型含空白/换行 → 拒绝
    assert len(sent) == 1


def test_cli_mail_test_success_failure_and_unconfigured(open_reg, monkeypatch):
    import smtplib
    from getmedia.feedback import FeedbackService
    assert run(open_reg, "mail-test")[0] == 1            # 未配置邮件
    env = _mail_env(open_reg)
    sent = []
    monkeypatch.setattr(FeedbackService, "mailer", lambda self, msg: sent.append(msg))
    rc, out = run(env, "mail-test")
    assert rc == 0 and sent and sent[0]["Subject"].startswith("[GetMedia 反馈]")

    def boom(self, msg):
        raise smtplib.SMTPAuthenticationError(535, b"bad login for to@example.invalid with p")
    monkeypatch.setattr(FeedbackService, "mailer", boom)
    import contextlib
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        rc, out = run(env, "mail-test")
    assert rc == 1
    shown = err.getvalue() + out
    assert "SMTPAuthenticationError" in shown and "535" in shown
    assert "example.invalid" not in shown and "bad login" not in shown   # 不泄露收件地址/服务器回复原文


def test_cli_invite_required_toggle_while_registration_open(open_reg):
    env = open_reg
    assert register(env, "pub1").status_code == 201                    # 开放且不要求邀请码：直接注册
    rc, out = run(env, "invite-required", "on")
    assert rc == 0 and "开启" in out and "注册开放" in out
    assert register(env, "pub2").status_code == 403                    # 开放但要求邀请码：无码被拒
    code = run(env, "invite", "--days", "400")[1].strip()  # 测试时钟在未来，给足天数
    assert register(env, "pub2", invite_code=code).status_code == 201
    assert register(env, "pub3", invite_code=code).status_code == 403  # 邀请码一次性
    assert run(env, "invite-required", "off")[0] == 0
    assert register(env, "pub3").status_code == 201                    # 关闭后恢复"开放即可注册"
