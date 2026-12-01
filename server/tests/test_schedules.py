"""P2c：定时抓取（DB 化、run-once、到期触发）。"""
from __future__ import annotations

import pytest
from sqlalchemy import text

from conftest import hdr, make_owner
from test_creator_jobs import Lister, build


@pytest.fixture
def senv(tmp_path):
    env = build(tmp_path)
    env.app.state.runtime.write(registration_open=True)
    env.token = make_owner(env, name="boss")
    return env


def add(env, **body):
    payload = {"name": "每日一更", "platform": "bilibili", "input": "https://space.bilibili.com/2/video",
               "mode": "latest_n", "n": 3, "interval_minutes": 60}
    payload.update(body)
    return env.client.post("/v2/schedules", headers=hdr(env.token), json=payload)


def test_crud(senv):
    r = add(senv)
    assert r.status_code == 201, r.text
    sid = r.json()["id"]
    assert r.json()["next_run"] > 0 and r.json()["enabled"] is True

    assert [s["id"] for s in senv.client.get("/v2/schedules", headers=hdr(senv.token)).json()["schedules"]] == [sid]
    assert senv.client.get(f"/v2/schedules/{sid}", headers=hdr(senv.token)).json()["name"] == "每日一更"

    p = senv.client.patch(f"/v2/schedules/{sid}", headers=hdr(senv.token),
                          json={"interval_minutes": 120, "enabled": False})
    assert p.status_code == 200 and p.json()["interval_minutes"] == 120 and p.json()["enabled"] is False

    assert senv.client.delete(f"/v2/schedules/{sid}", headers=hdr(senv.token)).status_code == 204
    assert senv.client.get(f"/v2/schedules/{sid}", headers=hdr(senv.token)).status_code == 404


def test_validation(senv):
    assert add(senv, name="a", mode="date_range").status_code == 400
    assert add(senv, name="b", mode="latest_n", n=None).status_code == 400
    assert add(senv, name="c", interval_minutes=5).status_code == 422
    assert add(senv, name="d", since="2026-13-01", mode="date_range").status_code == 400
    # 指定起点必须有起点与方向；音频格式不能配视频任务
    assert add(senv, name="f", mode="from_start", n=None).status_code == 400
    assert add(senv, name="g", mode="from_start", n=None, start_n=3).status_code == 400
    assert add(senv, name="h", formats=["mp3"], media_type="video").status_code == 400
    assert add(senv, name="e").status_code == 201
    assert add(senv, name="e").status_code == 409


def test_from_start_and_formats_reach_the_job(senv):
    r = add(senv, name="起点", mode="from_start", n=None, start_n=5, direction="newer",
            formats=["mp4", "mkv"], media_type="video")
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["start_n"] == 5 and body["direction"] == "newer"
    assert body["formats"] == ["mp4", "mkv"]

    assert senv.client.post(f"/v2/schedules/{body['id']}/run-once",
                            headers=hdr(senv.token)).status_code == 202
    after = senv.client.get(f"/v2/schedules/{body['id']}", headers=hdr(senv.token)).json()
    job = senv.client.get(f"/v2/creators/jobs/{after['last_job_id']}", headers=hdr(senv.token)).json()
    assert job["mode"] == "from_start" and job["start_n"] == 5 and job["direction"] == "newer"
    assert job["formats"] == ["mp4", "mkv"]

    # 只改开关：起点、方向、格式都不能被顺手清掉
    off = senv.client.patch(f"/v2/schedules/{body['id']}", headers=hdr(senv.token), json={"enabled": False})
    assert off.status_code == 200
    assert off.json()["start_n"] == 5 and off.json()["direction"] == "newer"
    assert off.json()["formats"] == ["mp4", "mkv"]

    # 换成别的选取方式时，起点与方向要清掉（留着会让「最近 N 条」带一个用不上的起点）
    p = senv.client.patch(f"/v2/schedules/{body['id']}", headers=hdr(senv.token),
                          json={"mode": "latest_n", "n": 3})
    assert p.status_code == 200
    assert p.json()["start_n"] is None and p.json()["direction"] is None
    assert p.json()["limit_n"] == 3


def test_run_once_creates_job_and_advances(senv):
    sid = add(senv).json()["id"]
    before = senv.client.get(f"/v2/schedules/{sid}", headers=hdr(senv.token)).json()
    assert senv.client.post(f"/v2/schedules/{sid}/run-once", headers=hdr(senv.token)).status_code == 202
    after = senv.client.get(f"/v2/schedules/{sid}", headers=hdr(senv.token)).json()
    assert after["last_status"] == "done"
    assert after["last_job_id"]
    assert after["next_run"] > before["next_run"]
    runs = senv.client.get(f"/v2/schedules/{sid}/runs", headers=hdr(senv.token)).json()["runs"]
    assert runs and runs[0]["status"] == "done"

    items = senv.client.get(f"/v2/creators/jobs/{after['last_job_id']}/items",
                            headers=hdr(senv.token)).json()
    assert items["total"] == 4
    assert items["items"][0]["is_pinned"] and items["items"][0]["seq"] is None
    assert [item["seq"] for item in items["items"][1:]] == [1, 2, 3]


def test_tick_runs_due_only(senv):
    sid = add(senv, name="到期").json()["id"]
    off = add(senv, name="停用", enabled=False).json() if False else None  # enabled 由 patch 关
    sid2 = add(senv, name="关闭").json()["id"]
    senv.client.patch(f"/v2/schedules/{sid2}", headers=hdr(senv.token), json={"enabled": False})

    with senv.app.state.engine.begin() as c:
        c.execute(text("UPDATE schedules SET next_run=0"))
    out = senv.app.state.schedules.tick()
    assert [o["schedule_id"] for o in out] == [sid]

    with senv.app.state.engine.begin() as c:
        row = c.execute(text("SELECT last_status, next_run FROM schedules WHERE id=:i"), {"i": sid}).one()
    assert row[0] == "done" and row[1] > 0

    # 已推进到未来，再 tick 不会重复触发
    assert senv.app.state.schedules.tick() == []


def test_isolated_between_users(tmp_path):
    env = build(tmp_path)
    env.app.state.runtime.write(registration_open=True)
    ta = make_owner(env, name="owner_a")
    tb = make_owner(env, name="owner_b")
    sid = env.client.post("/v2/schedules", headers=hdr(ta),
                          json={"name": "x", "platform": "bilibili",
                                "input": "https://space.bilibili.com/2/video",
                                "mode": "latest_n", "n": 2, "interval_minutes": 60}).json()["id"]
    assert env.client.get(f"/v2/schedules/{sid}", headers=hdr(tb)).status_code == 404
    assert env.client.get(f"/v2/schedules/{sid}/runs", headers=hdr(tb)).status_code == 404
    assert env.client.delete(f"/v2/schedules/{sid}", headers=hdr(tb)).status_code == 404
    assert env.client.post(f"/v2/schedules/{sid}/run-once", headers=hdr(tb)).status_code == 404
