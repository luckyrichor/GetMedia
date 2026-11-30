"""TTS 浏览器接口：权限、503、暂存、作业校验、下载/确认、删除阻塞。"""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from sqlalchemy import text


def _task(env, name="demo"):
    r = env.client.post("/v2/tts/tasks", headers=env.h, json={"name": name})
    assert r.status_code == 201, r.text
    return r.json()


def _upload(env, task_id, data: bytes, name="a.wav"):
    r = env.client.put(f"/v2/tts/tasks/{task_id}/files", headers=env.h,
                       params={"name": name}, content=data)
    return r


def _ready(env, file_id):
    with env.app.state.tts.engine.begin() as c:
        c.execute(text("UPDATE tts_files SET ready=1 WHERE id=:f"), {"f": file_id})


def _job(env, task_id, file_id, params=None, kind="separate"):
    return env.client.post(f"/v2/tts/tasks/{task_id}/jobs", headers=env.h, json={
        "kind": kind, "input_ids": [file_id], "params": params or {"model": "htdemucs"}})


def _register(env, name):
    docs = env.client.get("/v2/legal").json()["documents"]
    body = {"login_name": name, "password": "correct horse 1", "age_confirmed": True,
            "consent": {k: {"version": docs[k]["version"], "sha256": docs[k]["sha256"]}
                        for k in ("user_agreement", "privacy_policy")},
            "client": {"channel": "android"}}
    r = env.client.post("/account/register", json=body)
    assert r.status_code == 201, r.text
    return r.json()["session"]["token"]


def test_access_needs_admin_and_username(tts_env):
    env = tts_env
    assert env.client.get("/v2/tts/access", headers=env.h).status_code == 204

    ftoken = _register(env, "alice")
    assert env.client.get("/v2/tts/access",
                          headers={"X-GetMedia-Session": ftoken}).status_code == 403

    # 另一名 admin（登录名不是 luckyrichor）也必须被挡：等级对、名字不对
    other = _register(env, "otherboss")
    with env.app.state.engine.begin() as c:
        c.execute(text("UPDATE users SET tier='full' WHERE login_name_norm='luckyrichor'"))
        c.execute(text("UPDATE users SET tier='admin' WHERE login_name_norm='otherboss'"))
    h = {"X-GetMedia-Session": other}
    assert env.client.get("/v2/tts/access", headers=h).status_code == 403
    assert env.client.get("/v2/tts/state", headers=h).status_code == 403


def test_disabled_feature_keeps_access_but_others_503(tts_env):
    env = tts_env
    env.app.state.tts.s = env.settings.with_(tts_enabled=False)
    assert env.client.get("/v2/tts/access", headers=env.h).status_code == 204
    r = env.client.get("/v2/tts/state", headers=env.h)
    assert r.status_code == 503 and r.json()["code"] == "tts_disabled"
    r = env.client.post("/v2/tts/tasks", headers=env.h, json={"name": "x"})
    assert r.status_code == 503


def test_create_task_and_empty_state(tts_env):
    env = tts_env
    task = _task(env)
    assert task["name"] == "demo" and task["files"] == [] and task["jobs"] == []
    assert task["status"] == "draft"

    state = env.client.get("/v2/tts/state", headers=env.h).json()
    assert state["worker"] == {"online": False, "active_job": None, "gpu": None,
                               "capabilities": {"separation": [], "voice": [], "pretrained": [],
                                                "f0_methods": [], "formats": []}}
    assert state["staging"]["used"] == 0 and state["staging"]["limit"] == 1024
    assert [t["id"] for t in state["tasks"]] == [task["id"]]


@pytest.mark.parametrize("name", [
    "旁白第一版",
    "Episode Intro 2",
    "a-b_c·d",
    "日本語・テスト",
    "éclair",
    "e\u0301clair",  # 组合记号必须原样保留
    "12 3",
])
def test_create_task_accepts_whitelisted_names(tts_env, name):
    task = _task(tts_env, name)
    assert task["name"] == name


@pytest.mark.parametrize("name", [
    "",
    "   ",
    "\t任务",
    "任务 ",
    " 任务",
    "任务\t续",
    "任务\n续",
    "任务/续",
    "任务\\续",
    "C:任务",
    "任务<script>",
    "任务{}",
    "任务#1",
    "任务.1",
    "任务(1)",
    "任务、续",
    "-_-",
    "·・",
    "😀",
    "任务😀",
    "\u00a0任务",
    "任务\u00a0续",
    "任务\u3000续",
    "任务\u200b续",
    "中" * 121,
    "a" * 121,
])
def test_create_task_rejects_bad_names(tts_env, name):
    r = tts_env.client.post("/v2/tts/tasks", headers=tts_env.h, json={"name": name})
    assert r.status_code == 422, r.text
    body = r.json()
    assert body["code"] == "invalid_task_name"
    assert "任务名" in body["detail"]


def test_existing_task_names_are_still_readable(tts_env):
    """白名单只约束新建；已有/清单恢复的名字不改写、不拒绝。"""
    env = tts_env
    task = _task(env)
    with env.app.state.tts.engine.begin() as c:
        c.execute(text("UPDATE tts_tasks SET name=:n WHERE id=:t"),
                  {"n": "旧名字（v1）/ 保留", "t": task["id"]})
    state = env.client.get("/v2/tts/state", headers=env.h).json()
    assert state["tasks"][0]["name"] == "旧名字（v1）/ 保留"


def test_upload_hashes_and_opaque_path(tts_env):
    env = tts_env
    task = _task(env)
    data = b"hello world"
    r = _upload(env, task["id"], data, name="../../evil name.wav")
    assert r.status_code == 201, r.text
    f = r.json()
    assert f["size"] == len(data)
    assert f["sha256"] == hashlib.sha256(data).hexdigest()
    assert f["ready"] is False and f["staged"] is True and f["kind"] == "input"
    assert f["path"] == f"input/{f['id']}"
    assert "evil" not in f["path"] and ".." not in f["path"]
    assert (env.settings.tts_dir / "staging" / task["id"] / f["id"]).is_file()


def test_upload_too_large_and_staging_cap(tts_env):
    env = tts_env
    task = _task(env)
    r = _upload(env, task["id"], b"x" * 100_001)
    assert r.status_code == 413 and r.json()["code"] == "file_too_large"

    assert _upload(env, task["id"], b"a" * 900).status_code == 201
    r = _upload(env, task["id"], b"b" * 200)
    assert r.status_code == 507 and r.json()["code"] == "staging_full"


def test_upload_to_missing_or_deleting_task(tts_env):
    env = tts_env
    assert _upload(env, "0" * 32, b"x").status_code == 404
    task = _task(env)
    with env.app.state.tts.engine.begin() as c:
        c.execute(text("UPDATE tts_tasks SET delete_requested=1 WHERE id=:t"), {"t": task["id"]})
    assert _upload(env, task["id"], b"x").status_code == 404


def test_job_validation_and_ready_gate(tts_env):
    env = tts_env
    task = _task(env)
    fid = _upload(env, task["id"], b"audio").json()["id"]

    r = _job(env, task["id"], fid)
    assert r.status_code == 409 and r.json()["code"] == "input_not_ready"

    _ready(env, fid)
    assert _job(env, task["id"], fid, kind="unknown").status_code == 422
    assert _job(env, task["id"], fid, params={"model": "m", "pitch": 99},
                kind="convert").status_code == 422
    assert _job(env, task["id"], fid, params={"model": "m", "extra": 1}).status_code == 422
    assert _job(env, task["id"], "f" * 32).status_code == 404

    ok = _job(env, task["id"], fid)
    assert ok.status_code == 201
    job = ok.json()
    assert job["status"] == "queued" and job["params"] == {"format": "wav", "model": "htdemucs",
                                                           "stem": "all"}
    assert job["input_ids"] == [fid] and job["progress"] is None


def test_download_ack_verifies_and_restore_dedupes(tts_env):
    env = tts_env
    task = _task(env)
    data = b"payload"
    fid = _upload(env, task["id"], data).json()["id"]
    _ready(env, fid)
    sha = hashlib.sha256(data).hexdigest()

    dl = env.client.get(f"/v2/tts/files/{fid}/download", headers=env.h)
    assert dl.status_code == 200 and dl.content == data
    assert dl.headers["x-tts-size"] == str(len(data)) and dl.headers["x-tts-sha256"] == sha

    bad = env.client.post(f"/v2/tts/files/{fid}/ack", headers=env.h,
                          json={"size": len(data), "sha256": "0" * 64})
    assert bad.status_code == 409 and bad.json()["code"] == "hash_mismatch"

    ok = env.client.post(f"/v2/tts/files/{fid}/ack", headers=env.h,
                         json={"size": len(data), "sha256": sha})
    assert ok.status_code == 200 and ok.json()["staged"] is False
    assert env.client.get(f"/v2/tts/files/{fid}/download", headers=env.h).status_code == 409

    # 再确认一次是幂等的
    again = env.client.post(f"/v2/tts/files/{fid}/ack", headers=env.h,
                            json={"size": len(data), "sha256": sha})
    assert again.status_code == 200

    r1 = env.client.post(f"/v2/tts/files/{fid}/restore", headers=env.h)
    r2 = env.client.post(f"/v2/tts/files/{fid}/restore", headers=env.h)
    assert r1.status_code == 202 and r1.json()["queued"] is True
    assert r2.json()["action_id"] == r1.json()["action_id"]
    with env.app.state.tts.engine.begin() as c:
        n = c.execute(text("SELECT COUNT(*) FROM tts_actions WHERE file_id=:f AND type='restore'"),
                      {"f": fid}).scalar_one()
    assert n == 1


def test_state_hides_log_but_job_detail_has_it(tts_env):
    env = tts_env
    task = _task(env)
    fid = _upload(env, task["id"], b"audio").json()["id"]
    _ready(env, fid)
    job = _job(env, task["id"], fid).json()
    with env.app.state.tts.engine.begin() as c:
        c.execute(text("UPDATE tts_jobs SET log=:l WHERE id=:j"), {"l": "line1\nline2", "j": job["id"]})

    state = env.client.get("/v2/tts/state", headers=env.h).json()
    assert "log" not in state["tasks"][0]["jobs"][0]
    detail = env.client.get(f"/v2/tts/jobs/{job['id']}", headers=env.h).json()
    assert detail["log"] == "line1\nline2"


def test_delete_file_immediate_before_fanout(tts_env):
    env = tts_env
    task = _task(env)
    fid = _upload(env, task["id"], b"abc").json()["id"]
    assert env.client.delete(f"/v2/tts/files/{fid}", headers=env.h).status_code == 422
    r = env.client.delete(f"/v2/tts/files/{fid}", headers=env.h, params={"confirm": "true"})
    assert r.status_code == 202 and r.json()["deleted"] is True
    state = env.client.get("/v2/tts/state", headers=env.h).json()
    assert state["tasks"][0]["files"] == [] and state["staging"]["used"] == 0


def test_delete_file_blocked_by_active_job(tts_env):
    env = tts_env
    task = _task(env)
    fid = _upload(env, task["id"], b"abc").json()["id"]
    _ready(env, fid)
    job = _job(env, task["id"], fid).json()
    r = env.client.delete(f"/v2/tts/files/{fid}", headers=env.h, params={"confirm": "true"})
    assert r.status_code == 409 and r.json()["code"] == "file_busy"

    env.client.post(f"/v2/tts/jobs/{job['id']}/cancel", headers=env.h)
    r = env.client.delete(f"/v2/tts/files/{fid}", headers=env.h, params={"confirm": "true"})
    assert r.status_code == 202 and r.json()["queued"] is True


def test_delete_task_blocks_active_job_then_hides(tts_env):
    env = tts_env
    task = _task(env)
    fid = _upload(env, task["id"], b"abc").json()["id"]
    _ready(env, fid)
    job = _job(env, task["id"], fid).json()

    assert env.client.delete(f"/v2/tts/tasks/{task['id']}", headers=env.h).status_code == 422
    r = env.client.delete(f"/v2/tts/tasks/{task['id']}", headers=env.h, params={"confirm": "true"})
    assert r.status_code == 409 and r.json()["code"] == "task_busy"

    env.client.post(f"/v2/tts/jobs/{job['id']}/cancel", headers=env.h)
    r = env.client.delete(f"/v2/tts/tasks/{task['id']}", headers=env.h, params={"confirm": "true"})
    assert r.status_code == 202 and r.json()["queued"] is True
    assert env.client.get("/v2/tts/state", headers=env.h).json()["tasks"] == []
