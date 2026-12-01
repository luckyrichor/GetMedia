"""P2f：提取失败上报。"""
from __future__ import annotations

import time
from pathlib import Path

from conftest import admin_token, hdr, make_owner, register


def report(env, token, **body):
    payload = {"platform": "bilibili", "video_id": "BV1xx411c7mD", "stage": "extract",
               "error_code": "http_412", "detail": "平台要求验证", "client_version": "1.0.0"}
    payload.update(body)
    return env.client.post("/v2/diagnostics/extractions", headers=hdr(token), json=payload)


def test_report_and_list(open_reg):
    token = make_owner(open_reg, name="boss")
    r = report(open_reg, token)
    assert r.status_code == 201, r.text
    rid = r.json()["id"]
    assert r.json()["error_code"] == "http_412"

    admin = admin_token(open_reg)
    listed = open_reg.client.get("/v2/diagnostics/extractions", headers=hdr(admin)).json()["reports"]
    assert [x["id"] for x in listed] == [rid]
    assert open_reg.client.get(f"/v2/diagnostics/extractions/{rid}",
                               headers=hdr(admin)).json()["platform"] == "bilibili"

    report(open_reg, token, platform="douyin", error_code="captcha")
    summary = open_reg.client.get("/v2/diagnostics/summary?days=7", headers=hdr(admin)).json()["groups"]
    assert {(g["platform"], g["error_code"], g["n"]) for g in summary} == {("bilibili", "http_412", 1),
                                                                          ("douyin", "captcha", 1)}


def test_reads_are_admin_only_and_cover_all_accounts(open_reg):
    """上报照旧给完整版；读是运营看板，只给管理员，且是跨账号口径。"""
    ta = make_owner(open_reg, name="owner_a")
    tb = make_owner(open_reg, name="owner_b")
    rid = report(open_reg, ta).json()["id"]
    report(open_reg, tb, platform="douyin")

    # 完整版自己读不了（哪怕是自己上报的）
    assert open_reg.client.get("/v2/diagnostics/extractions", headers=hdr(ta)).status_code == 403
    assert open_reg.client.get(f"/v2/diagnostics/extractions/{rid}", headers=hdr(ta)).status_code == 403
    assert open_reg.client.get("/v2/diagnostics/summary", headers=hdr(ta)).status_code == 403
    # 匿名更不行
    assert open_reg.client.get("/v2/diagnostics/extractions").status_code == 401

    admin = admin_token(open_reg)
    ids = [x["id"] for x in open_reg.client.get("/v2/diagnostics/extractions",
                                                headers=hdr(admin)).json()["reports"]]
    assert sorted(ids) == [rid, rid + 1]          # 两个账号的都看得见
    assert open_reg.client.get(f"/v2/diagnostics/extractions/{rid}",
                               headers=hdr(admin)).json()["platform"] == "bilibili"


def test_report_validation(open_reg):
    token = make_owner(open_reg, name="boss")
    assert report(open_reg, token, detail="x" * 2001).status_code == 422
    admin = admin_token(open_reg)
    assert open_reg.client.get("/v2/diagnostics/extractions/999", headers=hdr(admin)).status_code == 404


def test_free_account_can_report(open_reg):
    """免费版也会提取失败：上报对任何登录账号开放，否则收不到真实问题。"""
    token = register(open_reg, name="free_user").json()["session"]["token"]
    assert report(open_reg, token).status_code == 201
    # 但仍然读不到（读侧还是管理员）
    assert open_reg.client.get("/v2/diagnostics/extractions", headers=hdr(token)).status_code == 403


def test_report_carries_log_file_with_unique_name(open_reg):
    token = make_owner(open_reg, name="boss")
    log_text = "GetMedia 0.1.56 · 手机直提取\n[+1s] 实际请求 1/3：https://x/y\n[+2s] 提取失败：HTTP 403"
    rid = report(open_reg, token, log=log_text).json()["id"]
    row = open_reg.client.get(f"/v2/diagnostics/extractions/{rid}",
                              headers=hdr(admin_token(open_reg))).json()
    rel = row["log_file"]
    assert rel, "带了 log 就必须落文件"
    day = time.strftime("%Y-%m-%d", time.localtime(open_reg.clock.t))
    assert rel.startswith(f"{day}/")
    path = Path(open_reg.settings.diagnostics_dir) / rel
    assert path.is_file()
    body = path.read_text(encoding="utf-8")
    assert "提取失败：HTTP 403" in body and "不含 Cookie 与令牌" in body
    # 文件名里有上报号，同一秒同一个作品再报一次也不会覆盖
    rid2 = report(open_reg, token, log=log_text).json()["id"]
    rel2 = open_reg.client.get(f"/v2/diagnostics/extractions/{rid2}",
                               headers=hdr(admin_token(open_reg))).json()["log_file"]
    assert rel2 != rel and (Path(open_reg.settings.diagnostics_dir) / rel2).is_file()

    log_body = open_reg.client.get(f"/v2/diagnostics/extractions/{rid}/log",
                                   headers=hdr(admin_token(open_reg))).json()["log"]
    assert "提取失败：HTTP 403" in log_body
    # 日志只有管理员能看
    assert open_reg.client.get(f"/v2/diagnostics/extractions/{rid}/log",
                               headers=hdr(token)).status_code == 403


def test_report_without_log_has_no_file(open_reg):
    token = make_owner(open_reg, name="boss")
    rid = report(open_reg, token).json()["id"]
    admin = admin_token(open_reg)
    assert open_reg.client.get(f"/v2/diagnostics/extractions/{rid}",
                               headers=hdr(admin)).json()["log_file"] == ""
    assert open_reg.client.get(f"/v2/diagnostics/extractions/{rid}/log",
                               headers=hdr(admin)).status_code == 404


def test_report_is_rate_limited_per_account(open_reg):
    token = make_owner(open_reg, name="boss")
    limit, _window = open_reg.settings.diagnostics_report_limit
    for _ in range(limit):
        assert report(open_reg, token).status_code == 201
    r = report(open_reg, token)
    assert r.status_code == 429 and r.json()["code"] == "rate_limited"
