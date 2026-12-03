"""概览页的 5 项运行上限：权限、校验、落盘、立即生效、重启后仍然生效。"""
from __future__ import annotations

import json

from sqlalchemy import text

from conftest import hdr, make_admin, make_owner, register

from getmedia.alerts import RecordingAlertSink
from getmedia.api import create_app
from getmedia.limits import GIB, LimitsStore


def _lucky(env):
    """唯一管理员 luckyrichor 的令牌（与语音合成同一条规则）。"""
    tok = getattr(env, "_lucky_token", None)
    if tok is None:
        tok = env._lucky_token = make_admin(env, name="luckyrichor")
    return tok


def test_limits_requires_admin_and_the_one_login(open_reg):
    # 库里有唯一 admin 约束，所以"另一个管理员"单独用一个 env 验：等级够、登录名不对也不行
    other = make_admin(open_reg, name="root")
    r = open_reg.client.get("/v2/admin/limits", headers=hdr(other))
    assert r.status_code == 403 and r.json()["code"] == "forbidden"
    assert open_reg.client.put("/v2/admin/limits", json={"cache_ttl_seconds": 7200},
                               headers=hdr(other)).status_code == 403
    # full / 匿名：等级这一层就挡住
    full = make_owner(open_reg, name="boss")
    assert open_reg.client.get("/v2/admin/limits", headers=hdr(full)).status_code == 403
    assert open_reg.client.get("/v2/admin/limits").status_code == 401


def test_limits_get_reports_values_and_ranges(open_reg):
    body = open_reg.client.get("/v2/admin/limits", headers=hdr(_lucky(open_reg))).json()
    s = open_reg.app.state.settings
    assert body["values"] == {
        "cache_ttl_seconds": s.cache_ttl_seconds,
        "cache_quota_bytes": s.cache_quota_bytes,
        "archive_quota_bytes": s.archive_quota_bytes,
        "creator_max_items": s.creator_max_items,
        "creator_max_start": s.creator_max_start,
        "llm_daily_cap": s.llm_daily_cap,
    }
    assert set(body["ranges"]) == set(body["values"])
    assert body["ranges"]["cache_ttl_seconds"]["min"] == 3600
    assert body["overrides"] == []


def test_limits_put_applies_immediately_and_persists(open_reg):
    lucky = _lucky(open_reg)
    r = open_reg.client.put("/v2/admin/limits", headers=hdr(lucky), json={
        "cache_ttl_seconds": 3 * 86400,
        "cache_quota_bytes": 2 * GIB,
        "archive_quota_bytes": 10 * GIB,
        "creator_max_items": 120,
        "creator_max_start": 800,
    })
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["values"]["cache_quota_bytes"] == 2 * GIB
    assert body["overrides"] == sorted(["cache_ttl_seconds", "cache_quota_bytes", "archive_quota_bytes",
                                        "creator_max_items", "creator_max_start"])

    # 立即生效：共享的 Settings 与拿它算配额的媒体库都已经是新值（不需要重启）
    assert open_reg.app.state.settings.cache_quota_bytes == 2 * GIB
    assert open_reg.app.state.media.quota_of("cache") == 2 * GIB
    assert open_reg.app.state.media.quota_of("archive") == 10 * GIB
    # 公开配置（手机端读的那份）也跟着变
    assert open_reg.client.get("/v2/config").json()["cache_quota_bytes"] == 2 * GIB

    # 落盘：文件里只有改过的项 + 谁改的
    saved = json.loads(open_reg.settings.limits_file.read_text(encoding="utf-8"))
    assert saved["cache_ttl_seconds"] == 3 * 86400
    assert saved["updated_by"] == "luckyrichor"

    # 审计留痕
    with open_reg.app.state.engine.begin() as c:
        rows = c.execute(text("SELECT result FROM audit WHERE event='admin_limits_update'")).all()
    assert rows and "cache_quota_bytes" in rows[-1][0]

    # 重启（同一个数据目录新建 app）后仍然是网页改过的值
    app2 = create_app(open_reg.settings, clock=open_reg.clock, alerts=RecordingAlertSink())
    assert app2.state.settings.cache_quota_bytes == 2 * GIB
    assert app2.state.media.quota_of("archive") == 10 * GIB


def test_limits_put_is_partial_and_rejects_bad_values(open_reg):
    lucky = _lucky(open_reg)
    before = open_reg.client.get("/v2/admin/limits", headers=hdr(lucky)).json()["values"]
    # 只改一项：其余保持原值
    body = open_reg.client.put("/v2/admin/limits", headers=hdr(lucky),
                               json={"creator_max_items": 30}).json()
    assert body["values"]["creator_max_items"] == 30
    for k, v in before.items():
        if k != "creator_max_items":
            assert body["values"][k] == v

    bad = [
        ({"cache_ttl_seconds": 30}, "1 小时到 30 天"),
        ({"cache_ttl_seconds": 40 * 86400}, "1 小时到 30 天"),
        ({"cache_quota_bytes": -1}, "0 到 50 GB"),
        ({"archive_quota_bytes": 51 * GIB}, "0 到 50 GB"),
        ({"creator_max_items": 0}, "1 到 200 条"),
        ({"creator_max_start": 5000}, "1 到 2000 条"),
    ]
    for payload, hint in bad:
        r = open_reg.client.put("/v2/admin/limits", headers=hdr(lucky), json=payload)
        assert r.status_code == 422, payload
        assert r.json()["code"] == "invalid_limit"
        assert hint in r.json()["detail"]
    # 空请求 / 未知字段都不接受
    assert open_reg.client.put("/v2/admin/limits", headers=hdr(lucky), json={}).status_code == 422
    assert open_reg.client.put("/v2/admin/limits", headers=hdr(lucky),
                               json={"secret_key": "x"}).status_code == 422
    # 被拒的请求没有改动任何值
    now = open_reg.client.get("/v2/admin/limits", headers=hdr(lucky)).json()["values"]
    assert now["creator_max_items"] == 30
    assert now["cache_ttl_seconds"] == before["cache_ttl_seconds"]


def test_limits_file_with_bad_or_unknown_keys_is_ignored(tmp_path):
    path = tmp_path / "limits.json"
    path.write_text(json.dumps({
        "cache_quota_bytes": 3 * GIB,
        "cache_ttl_seconds": 5,          # 低于下限
        "creator_max_items": "many",     # 类型不对
        "whatever": 1,                   # 未知键
    }), encoding="utf-8")
    store = LimitsStore(path)
    assert store.load() == {"cache_quota_bytes": 3 * GIB}
