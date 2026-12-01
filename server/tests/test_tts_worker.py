"""TTS 私有工作机接口：鉴权、租约幂等、分发、作业事件、产物、取消、清单恢复。"""
from __future__ import annotations

import hashlib
import uuid

from sqlalchemy import text

from getmedia.tts_worker_app import create as create_worker


def _task(env, name="demo"):
    return env.client.post("/v2/tts/tasks", headers=env.h, json={"name": name}).json()


def _upload(env, task_id, data=b"audio", name="a.wav"):
    return env.client.put(f"/v2/tts/tasks/{task_id}/files", headers=env.h,
                          params={"name": name}, content=data).json()


def _ready(env, file_id):
    with env.app.state.tts.engine.begin() as c:
        c.execute(text("UPDATE tts_files SET ready=1 WHERE id=:f"), {"f": file_id})


def _new_job(env, kind="separate", params=None):
    task = _task(env)
    fid = _upload(env, task["id"])["id"]
    _transfer(env, fid)
    job = env.client.post(f"/v2/tts/tasks/{task['id']}/jobs", headers=env.h, json={
        "kind": kind, "input_ids": [fid], "params": params or {"model": "htdemucs"}}).json()
    return task, fid, job


def _transfer(env, fid, boot="b1"):
    task_action = _poll(env, boot)
    assert task_action["type"] == "task"
    assert _finish(env, task_action["id"], boot).status_code == 200
    upload = _poll(env, boot)
    assert upload["type"] == "upload" and upload["file"]["id"] == fid
    assert _finish(env, upload["id"], boot, path="input/ready.wav").status_code == 200


def _poll(env, boot="b1"):
    r = env.wclient.post("/worker/tts/poll", headers=env.wh, json={"boot_id": boot})
    assert r.status_code == 200, r.text
    return r.json()["action"]


def _heartbeat(env, boot="b1", caps=None):
    r = env.wclient.post("/worker/tts/heartbeat", headers=env.wh,
                         json={"boot_id": boot, "capabilities": caps})
    assert r.status_code == 200, r.text
    return r.json()


def _action_headers(env, boot="b1"):
    return {**env.wh, "X-TTS-Boot": boot}


def _finish(env, aid, boot="b1", status="succeeded", **kw):
    return env.wclient.post(f"/worker/tts/actions/{aid}/finish", headers=env.wh,
                            json={"boot_id": boot, "status": status, **kw})


def test_worker_auth_token_and_host(tts_env):
    env = tts_env
    r = env.wclient.post("/worker/tts/poll", json={"boot_id": "b1"})
    assert r.status_code == 401 and r.json()["code"] == "unauthorized"
    r = env.wclient.post("/worker/tts/poll", headers={"Authorization": "Bearer wrong"},
                         json={"boot_id": "b1"})
    assert r.status_code == 401
    assert env.wclient.post("/worker/tts/poll", headers=env.wh,
                            json={"boot_id": "b1"}).status_code == 200

    # 来源地址不匹配：同一令牌也不放行
    other = create_worker(env.settings.with_(tts_worker_hosts=("10.0.0.1",)),
                          clock=env.clock, engine=env.app.state.tts.engine)
    from fastapi.testclient import TestClient

    wc = TestClient(other, base_url="https://worker")
    r = wc.post("/worker/tts/poll", headers=env.wh, json={"boot_id": "b1"})
    assert r.status_code == 403 and r.json()["code"] == "forbidden_host"


def test_worker_app_refuses_to_start_without_config(tts_env):
    env = tts_env
    import pytest

    for kw in ({"tts_enabled": False}, {"tts_worker_token": ""}, {"tts_worker_hosts": ()}):
        with pytest.raises(RuntimeError):
            create_worker(env.settings.with_(**kw), clock=env.clock, engine=env.app.state.tts.engine)


def test_poll_is_idempotent_and_renews_within_lease(tts_env):
    env = tts_env
    task = _task(env)
    _upload(env, task["id"])
    first = _poll(env)
    assert first["type"] == "task" and first["task"]["id"] == task["id"]
    assert _poll(env)["id"] == first["id"]

    env.clock.advance(30)  # 仍在 60 秒租约内：同一动作继续，不算中断
    again = _poll(env)
    assert again["id"] == first["id"]
    assert _heartbeat(env) == {"cancel_requested": False}


def test_upload_confirmation_marks_only_that_file_ready(tts_env):
    env = tts_env
    task = _task(env)
    data = b"exact-bytes"
    fid = _upload(env, task["id"], data)["id"]
    assert _finish(env, _poll(env)["id"]).status_code == 200
    action = _poll(env)
    assert action["type"] == "upload"

    assert env.wclient.get(f"/worker/tts/actions/{action['id']}/input",
                           headers=env.wh).status_code == 422  # 缺 X-TTS-Boot
    r = env.wclient.get(f"/worker/tts/actions/{action['id']}/input",
                        headers=_action_headers(env, "other"), params={"file_id": fid})
    assert r.status_code == 409 and r.json()["code"] == "action_lease_lost"

    r = env.wclient.get(f"/worker/tts/actions/{action['id']}/input",
                        headers=_action_headers(env), params={"file_id": fid})
    assert r.status_code == 200 and r.content == data
    assert r.headers["x-tts-sha256"] == hashlib.sha256(data).hexdigest()

    assert _finish(env, action["id"], path="input/test.wav").status_code == 200
    state = env.client.get("/v2/tts/state", headers=env.h).json()
    f = state["tasks"][0]["files"][0]
    assert f["ready"] is True and f["staged"] is False
    # 重复 finish 幂等
    r = _finish(env, action["id"], path="input/test.wav")
    assert r.status_code == 200 and r.json()["idempotent"] is True


def test_job_event_output_finish_and_download(tts_env):
    env = tts_env
    task, fid, job = _new_job(env)
    action = _poll(env)
    assert action["type"] == "job" and action["job"]["id"] == job["id"]
    assert action["job"]["status"] == "preparing"

    r = env.wclient.post(f"/worker/tts/actions/{action['id']}/event", headers=env.wh, json={
        "boot_id": "b1", "status": "running", "progress": 40, "phase": "分离中",
        "log": "step 1\nstep 2"})
    assert r.status_code == 200

    data = b"voice"
    out = {"id": uuid.uuid4().hex, "name": "vocals.wav",
           "path": f"jobs/{job['id']}/output/vocals.wav", "size": len(data),
           "sha256": hashlib.sha256(data).hexdigest()}
    r = env.wclient.post(f"/worker/tts/actions/{action['id']}/event", headers=env.wh, json={
        "boot_id": "b1", "status": "uploading_result", "outputs": [out]})
    assert r.status_code == 200

    r = env.wclient.put(f"/worker/tts/actions/{action['id']}/output",
                        headers={**env.wh, "X-TTS-Boot": "b1", "X-TTS-Sha256": out["sha256"],
                                 "X-TTS-Size": str(len(data))},
                        params={"file_id": out["id"]}, content=data)
    assert r.status_code == 200 and r.json()["staged"] is True

    assert _finish(env, action["id"]).status_code == 200
    detail = env.client.get(f"/v2/tts/jobs/{job['id']}", headers=env.h).json()
    assert detail["status"] == "succeeded" and detail["progress"] == 100
    assert detail["log"] == "step 1\nstep 2" and detail["error"] is None

    state = env.client.get("/v2/tts/state", headers=env.h).json()
    assert state["tasks"][0]["status"] == "done"
    assert "log" not in state["tasks"][0]["jobs"][0]
    dl = env.client.get(f"/v2/tts/files/{out['id']}/download", headers=env.h)
    assert dl.status_code == 200 and dl.content == data


def test_cancel_running_job_through_heartbeat(tts_env):
    env = tts_env
    task, fid, job = _new_job(env)
    action = _poll(env)
    r = env.client.post(f"/v2/tts/jobs/{job['id']}/cancel", headers=env.h)
    assert r.status_code == 202
    assert env.client.get(f"/v2/tts/jobs/{job['id']}", headers=env.h).json()["cancel_requested"] is True
    assert _heartbeat(env) == {"cancel_requested": True}
    assert _finish(env, action["id"], status="cancelled").status_code == 200
    assert env.client.get(f"/v2/tts/jobs/{job['id']}", headers=env.h).json()["status"] == "cancelled"


def test_lease_expiry_interrupts_job(tts_env):
    env = tts_env
    task, fid, job = _new_job(env)
    action = _poll(env)
    env.clock.advance(61)
    assert _poll(env) is None
    detail = env.client.get(f"/v2/tts/jobs/{job['id']}", headers=env.h).json()
    assert detail["status"] == "interrupted" and "中断" in detail["error"]


def test_new_boot_interrupts_prior_boot_job(tts_env):
    env = tts_env
    task, fid, job = _new_job(env)
    _poll(env, "b1")
    assert _poll(env, "b2") is None
    detail = env.client.get(f"/v2/tts/jobs/{job['id']}", headers=env.h).json()
    assert detail["status"] == "interrupted"


def test_output_hash_mismatch_is_rejected(tts_env):
    env = tts_env
    task, fid, job = _new_job(env)
    action = _poll(env)
    data = b"voice"
    out = {"id": uuid.uuid4().hex, "name": "v.wav", "path": f"jobs/{job['id']}/output/v.wav",
           "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    env.wclient.post(f"/worker/tts/actions/{action['id']}/event", headers=env.wh, json={
        "boot_id": "b1", "outputs": [out]})
    r = env.wclient.put(f"/worker/tts/actions/{action['id']}/output",
                        headers={**env.wh, "X-TTS-Boot": "b1", "X-TTS-Sha256": "0" * 64,
                                 "X-TTS-Size": str(len(data))},
                        params={"file_id": out["id"]}, content=data)
    assert r.status_code == 409 and r.json()["code"] == "hash_mismatch"

    r = env.wclient.put(f"/worker/tts/actions/{action['id']}/output",
                        headers={**env.wh, "X-TTS-Boot": "b1", "X-TTS-Sha256": out["sha256"],
                                 "X-TTS-Size": "999"},
                        params={"file_id": out["id"]}, content=data)
    assert r.status_code == 409
    state = env.client.get("/v2/tts/state", headers=env.h).json()
    staged = [f for f in state["tasks"][0]["files"] if f["id"] == out["id"]][0]
    assert staged["staged"] is False


def test_output_capacity_refusal_keeps_success_with_error(tts_env):
    env = tts_env
    task = _task(env)
    big = b"a" * 900
    fid = _upload(env, task["id"], big)["id"]
    _transfer(env, fid)
    job = env.client.post(f"/v2/tts/tasks/{task['id']}/jobs", headers=env.h, json={
        "kind": "separate", "input_ids": [fid], "params": {"model": "m"}}).json()
    action = _poll(env)
    other = _task(env, "capacity reservation")
    _upload(env, other["id"], big)
    data = b"b" * 500
    out = {"id": uuid.uuid4().hex, "name": "v.wav", "path": f"jobs/{job['id']}/output/v.wav",
           "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    env.wclient.post(f"/worker/tts/actions/{action['id']}/event", headers=env.wh, json={
        "boot_id": "b1", "outputs": [out]})
    r = env.wclient.put(f"/worker/tts/actions/{action['id']}/output",
                        headers={**env.wh, "X-TTS-Boot": "b1", "X-TTS-Sha256": out["sha256"],
                                 "X-TTS-Size": str(len(data))},
                        params={"file_id": out["id"]}, content=data)
    assert r.status_code == 507 and r.json()["code"] == "staging_full"

    # 服务端容量不足不影响 Windows 端的成功结论，但用户能看到传输错误
    assert _finish(env, action["id"]).status_code == 200
    detail = env.client.get(f"/v2/tts/jobs/{job['id']}", headers=env.h).json()
    assert detail["status"] == "succeeded" and "暂存空间不足" in detail["error"]
    state = env.client.get("/v2/tts/state", headers=env.h).json()
    source_task = next(item for item in state["tasks"] if item["id"] == task["id"])
    f = next(item for item in source_task["files"] if item["id"] == out["id"])
    assert f["staged"] is False and f["ready"] is True


def test_inventory_recovers_running_job_as_interrupted(tts_env):
    env = tts_env
    tid, fid, jid = uuid.uuid4().hex, uuid.uuid4().hex, uuid.uuid4().hex
    payload = {"boot_id": "b9", "tasks": [{
        "id": tid, "name": "restored", "created_at": env.clock.t,
        "files": [{"id": fid, "name": "in.wav", "path": "input/in.wav", "size": 3,
                   "sha256": hashlib.sha256(b"abc").hexdigest(), "ready": True,
                   "kind": "input", "job_id": None, "staged": False}],
        "jobs": [{"id": jid, "task_id": tid, "kind": "separate", "status": "running",
                  "progress": 55, "phase": "分离中", "created_at": env.clock.t,
                  "started_at": env.clock.t, "params": {"model": "m"}, "input_ids": [fid]}]}]}
    r = env.wclient.post("/worker/tts/inventory", headers=env.wh, json=payload)
    assert r.status_code == 200
    assert r.json() == {"tasks_added": 1, "files_added": 1, "jobs_added": 1, "skipped": 0}

    state = env.client.get("/v2/tts/state", headers=env.h).json()
    task = state["tasks"][0]
    assert task["id"] == tid and task["files"][0]["id"] == fid
    assert task["jobs"][0]["status"] == "interrupted"
    assert _poll(env, "b9") is None

    # 再报一次同一清单：不重复、不覆盖
    r = env.wclient.post("/worker/tts/inventory", headers=env.wh, json=payload)
    assert r.json()["tasks_added"] == 0 and r.json()["files_added"] == 0 and r.json()["jobs_added"] == 0
    with env.app.state.tts.engine.begin() as c:
        assert c.execute(text("SELECT COUNT(*) FROM tts_files WHERE task_id=:t"), {"t": tid}).scalar_one() == 1
        assert c.execute(text("SELECT COUNT(*) FROM tts_jobs WHERE task_id=:t"), {"t": tid}).scalar_one() == 1

    bad = env.wclient.post("/worker/tts/inventory", headers=env.wh,
                           json={"boot_id": "b9", "tasks": [{"id": "bad"}]})
    assert bad.status_code == 200 and bad.json()["skipped"] == 1


def test_delete_file_queues_worker_action(tts_env):
    env = tts_env
    task, fid, job = _new_job(env)
    action = _poll(env)
    data = b"v"
    out = {"id": uuid.uuid4().hex, "name": "v.wav", "path": f"jobs/{job['id']}/output/v.wav",
           "size": 1, "sha256": hashlib.sha256(data).hexdigest()}
    env.wclient.post(f"/worker/tts/actions/{action['id']}/event", headers=env.wh,
                     json={"boot_id": "b1", "outputs": [out]})
    env.wclient.put(f"/worker/tts/actions/{action['id']}/output",
                    headers={**env.wh, "X-TTS-Boot": "b1", "X-TTS-Sha256": out["sha256"],
                             "X-TTS-Size": "1"}, params={"file_id": out["id"]}, content=data)
    _finish(env, action["id"])

    r = env.client.delete(f"/v2/tts/files/{out['id']}", headers=env.h, params={"confirm": "true"})
    assert r.status_code == 202 and r.json()["queued"] is True
    state = env.client.get("/v2/tts/state", headers=env.h).json()
    assert out["id"] not in [f["id"] for f in state["tasks"][0]["files"]]

    delete_action = _poll(env)
    assert delete_action["type"] == "delete_file" and delete_action["file"]["id"] == out["id"]
    assert _finish(env, delete_action["id"]).status_code == 200
    with env.app.state.tts.engine.begin() as c:
        assert c.execute(text("SELECT COUNT(*) FROM tts_files WHERE id=:f"), {"f": out["id"]}).scalar_one() == 0


def test_delete_task_queues_and_removes(tts_env):
    env = tts_env
    task = _task(env)
    _upload(env, task["id"])
    r = env.client.delete(f"/v2/tts/tasks/{task['id']}", headers=env.h, params={"confirm": "true"})
    assert r.status_code == 202
    action = _poll(env)
    assert action["type"] == "delete_task" and action["task"]["id"] == task["id"]
    assert _finish(env, action["id"]).status_code == 200
    with env.app.state.tts.engine.begin() as c:
        assert c.execute(text("SELECT COUNT(*) FROM tts_tasks WHERE id=:t"), {"t": task["id"]}).scalar_one() == 0
    assert not (env.settings.tts_dir / "staging" / task["id"]).exists()


def test_state_reports_online_capabilities_and_active_job(tts_env):
    env = tts_env
    caps = {"separation": [{"id": "htdemucs", "label": "Demucs", "stems": ["vocals"]}],
            "voice": [{"id": "v1", "label": "Voice", "index": True}],
            "pretrained": [{"id": "p1", "label": "Pre", "sample_rate": 40000}],
            "f0_methods": ["rmvpe"], "formats": ["wav"]}
    r = env.wclient.post("/worker/tts/heartbeat", headers=env.wh,
                         json={"boot_id": "b1", "gpu": {"name": "4090"}, "capabilities": caps})
    assert r.status_code == 200
    worker = env.client.get("/v2/tts/state", headers=env.h).json()["worker"]
    assert worker["online"] is True and worker["gpu"] == {"name": "4090"}
    assert worker["capabilities"] == caps and worker["active_job"] is None

    task, fid, job = _new_job(env)
    _poll(env)
    worker = env.client.get("/v2/tts/state", headers=env.h).json()["worker"]
    assert worker["active_job"] == job["id"]

    env.clock.advance(61)
    worker = env.client.get("/v2/tts/state", headers=env.h).json()["worker"]
    assert worker["online"] is False and worker["active_job"] is None
