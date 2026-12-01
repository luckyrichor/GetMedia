"""TTS 服务层：路径校验、清扫、租约、保留期、并发领取。"""
from __future__ import annotations

import hashlib
import os
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import text

from getmedia.tts import TtsError, safe_rel_path


def _task(env, name="demo"):
    return env.client.post("/v2/tts/tasks", headers=env.h, json={"name": name}).json()


def _upload(env, task_id, data=b"audio"):
    return env.client.put(f"/v2/tts/tasks/{task_id}/files", headers=env.h,
                          params={"name": "a.wav"}, content=data).json()


def _finish(env, aid, boot="b1", status="succeeded", **kwargs):
    return env.wclient.post(f"/worker/tts/actions/{aid}/finish", headers=env.wh,
                            json={"boot_id": boot, "status": status, **kwargs})


def _transfer(env, fid, boot="b1"):
    for label in ("task", "upload"):
        reply = env.wclient.post("/worker/tts/poll", headers=env.wh, json={"boot_id": boot})
        action = reply.json()["action"]
        assert action["type"] == label
        if label == "upload":
            assert action["file"]["id"] == fid
        assert _finish(env, action["id"], boot, path="input/a.wav").status_code == 200


def _job(env, boot="b1"):
    task = _task(env)
    fid = _upload(env, task["id"])["id"]
    _transfer(env, fid, boot)
    job = env.client.post(f"/v2/tts/tasks/{task['id']}/jobs", headers=env.h, json={
        "kind": "separate", "input_ids": [fid], "params": {"model": "m"}}).json()
    action = env.wclient.post("/worker/tts/poll", headers=env.wh, json={"boot_id": boot}).json()["action"]
    assert action["type"] == "job"
    return task, fid, job, action


@pytest.mark.parametrize("path", [
    "input/a.wav",
    "input/sub/a.wav",
    f"jobs/{'a' * 32}/output/v.wav",
])
def test_safe_rel_path_accepts_expected_shapes(path):
    assert safe_rel_path(path) == path


@pytest.mark.parametrize("path", [
    "/etc/passwd", "C:/x", "input\\a.wav", "../input/a.wav", "input/../../x",
    "other/a.wav", f"jobs/{'a' * 32}/input/x.wav", "jobs/notauuid/output/x.wav",
    "input//a.wav", "", "input/" + "x" * 200,
])
def test_safe_rel_path_rejects_unsafe(path):
    with pytest.raises(TtsError):
        safe_rel_path(path)


def test_safe_rel_path_enforces_job_owner():
    other = uuid.uuid4().hex
    with pytest.raises(TtsError):
        safe_rel_path(f"jobs/{'a' * 32}/output/v.wav", job_id=other)


def test_sweep_interrupts_expired_lease(tts_env):
    env = tts_env
    task, fid, job, action = _job(env)
    env.clock.advance(61)
    out = env.app.state.tts.sweep()
    assert out["leases"] == 1
    detail = env.client.get(f"/v2/tts/jobs/{job['id']}", headers=env.h).json()
    assert detail["status"] == "interrupted"


def test_sweep_keeps_live_lease_and_busy_task(tts_env):
    env = tts_env
    task = _task(env)
    fid = _upload(env, task["id"])["id"]
    _transfer(env, fid)
    job = env.client.post(f"/v2/tts/tasks/{task['id']}/jobs", headers=env.h, json={
        "kind": "separate", "input_ids": [fid], "params": {"model": "m"}}).json()

    env.clock.advance(15 * 86400)  # 超过保留期，但作业还在排队
    out = env.app.state.tts.sweep()
    assert out["leases"] == 0 and out["staged"] == 0
    assert env.client.get(f"/v2/tts/jobs/{job['id']}", headers=env.h).status_code == 200


def test_sweep_expires_copies_preserving_catalog_and_pending_input(tts_env):
    env = tts_env
    task = _task(env)
    data = b"audio"
    f = _upload(env, task["id"], data)
    _transfer(env, f["id"])
    assert env.app.state.tts.restore_file(f["id"])["queued"]
    reply = env.wclient.post("/worker/tts/poll", headers=env.wh, json={"boot_id": "b1"}).json()
    action = reply["action"]
    assert action["type"] == "restore"
    out = env.wclient.put(f"/worker/tts/actions/{action['id']}/output",
                         headers={**env.wh, "X-TTS-Boot": "b1", "X-TTS-Sha256": hashlib.sha256(data).hexdigest(),
                                  "X-TTS-Size": str(len(data))},
                         params={"file_id": f["id"]}, content=data)
    assert out.status_code == 200, out.text
    assert _finish(env, action["id"]).status_code == 200
    pending = _upload(env, task["id"])

    staging = env.settings.tts_dir / "staging"
    orphan = staging / "orphan.bin"
    orphan.write_bytes(b"junk")
    old = env.clock.t - 7200
    os.utime(orphan, (old, old))

    env.clock.advance(env.settings.tts_retention_seconds + 1)
    out = env.app.state.tts.sweep()
    assert out["staged"] == 1 and out["orphans"] == 1
    assert not orphan.exists() and not (staging / task["id"] / f["id"]).exists()
    assert (staging / task["id"] / pending["id"]).is_file()
    state = env.app.state.tts.state()
    assert state["tasks"][0]["id"] == task["id"]
    assert [item["staged"] for item in state["tasks"][0]["files"]] == [False, True]


def test_inventory_skips_traversal_paths(tts_env):
    env = tts_env
    tid, fid = uuid.uuid4().hex, uuid.uuid4().hex
    r = env.wclient.post("/worker/tts/inventory", headers=env.wh, json={"boot_id": "b1", "tasks": [{
        "id": tid, "name": "x", "created_at": env.clock.t,
        "files": [{"id": fid, "name": "x", "path": "../../evil", "size": 1,
                   "sha256": "0" * 64, "kind": "input"}], "jobs": []}]})
    assert r.status_code == 200
    assert r.json()["files_added"] == 0 and r.json()["skipped"] == 1
    with env.app.state.tts.engine.begin() as c:
        assert c.execute(text("SELECT COUNT(*) FROM tts_files WHERE task_id=:t"), {"t": tid}).scalar_one() == 0


def test_inventory_keeps_legacy_task_names(tts_env):
    """清单恢复不受新建白名单影响：Windows 上已有的旧显示名原样保留。"""
    env = tts_env
    tid = uuid.uuid4().hex
    name = "旧名字（v1）/ 保留"
    r = env.wclient.post("/worker/tts/inventory", headers=env.wh, json={"boot_id": "b1", "tasks": [{
        "id": tid, "name": name, "created_at": env.clock.t, "files": [], "jobs": []}]})
    assert r.status_code == 200 and r.json()["tasks_added"] == 1
    state = env.app.state.tts.state()
    assert state["tasks"][0]["name"] == name


def test_concurrent_poll_only_claims_once(tts_env):
    env = tts_env
    task, fid, job, action = _job(env)
    # 把刚才的 job 动作放回待领取，模拟两个工作机同时抢
    with env.app.state.tts.engine.begin() as c:
        c.execute(text("UPDATE tts_actions SET status='pending', boot_id=NULL, lease_until=NULL WHERE id=:a"),
                  {"a": action["id"]})
        c.execute(text("UPDATE tts_jobs SET status='queued', started_at=NULL WHERE id=:j"), {"j": job["id"]})

    def poll(boot):
        return env.app.state.tts.poll(boot, None, None)["action"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        got = list(pool.map(poll, ["x1", "x2"]))
    assert sum(1 for a in got if a is not None) == 1


def test_state_lists_newest_tasks_first_and_breaks_same_second_ties(tts_env):
    env = tts_env
    early = _task(env, "早先任务")
    env.clock.t += 1
    first = _task(env, "同秒第一项")
    second = _task(env, "同秒第二项")

    state = env.client.get("/v2/tts/state", headers=env.h).json()
    assert [task["id"] for task in state["tasks"]] == [second["id"], first["id"], early["id"]]
