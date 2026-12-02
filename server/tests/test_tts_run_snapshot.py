"""Run 快照：版本递增、poll 下发 + ACK、清单重建、旧快照不覆盖服务器状态。"""
from __future__ import annotations

import copy
import hashlib
import uuid

from sqlalchemy import text

CAPS = {
    "separation": [
        {"id": "sep-generic", "label": "通用分离", "purpose": "separation"},
        {"id": "sep-karaoke", "label": "去和声", "purpose": "backing"},
        {"id": "sep-reverb", "label": "去混响", "purpose": "reverb"},
    ],
    "voice": [{"id": "voice-a", "label": "模型 A"}],
    "f0_methods": ["rmvpe", "crepe", "fcpe"],
    "formats": ["wav"],
    "pretrained": [],
}
BOOT = "b1"


def _register(env, name="alice"):
    docs = env.client.get("/v2/legal").json()["documents"]
    body = {"login_name": name, "password": "correct horse 1", "age_confirmed": True,
            "consent": {k: {"version": docs[k]["version"], "sha256": docs[k]["sha256"]}
                        for k in ("user_agreement", "privacy_policy")},
            "client": {"channel": "android"}}
    r = env.client.post("/account/register", json=body)
    assert r.status_code == 201, r.text
    return r.json()["session"]["token"]


def _heartbeat(env, boot=BOOT):
    r = env.wclient.post("/worker/tts/heartbeat", headers=env.wh,
                         json={"boot_id": boot, "capabilities": CAPS})
    assert r.status_code == 200, r.text


def _poll(env, boot=BOOT):
    r = env.wclient.post("/worker/tts/poll", headers=env.wh, json={"boot_id": boot})
    assert r.status_code == 200, r.text
    return r.json()


def _finish(env, aid, status="succeeded", **kw):
    r = env.wclient.post(f"/worker/tts/actions/{aid}/finish", headers=env.wh,
                         json={"boot_id": BOOT, "status": status, **kw})
    assert r.status_code == 200, r.text
    return r.json()


def _prepare(env, name="song"):
    task = env.client.post("/v2/tts/tasks", headers=env.h, json={"name": name}).json()
    fid = env.client.put(f"/v2/tts/tasks/{task['id']}/files", headers=env.h,
                         params={"name": "song.mp4"}, content=b"song-bytes").json()["id"]
    for expected in ("task", "upload"):
        action = _poll(env)["action"]
        assert action is not None and action["type"] == expected
        _finish(env, action["id"], path="input/song.mp4")
    return task, fid


def _create(env, task_id, fid, **over):
    body = {"target": "cover", "preset": "standard", "input_ids": [fid],
            "skip_steps": [], "gate_enabled": True, "params": {}}
    body.update(over)
    r = env.client.post(f"/v2/tts/tasks/{task_id}/runs", headers=env.h, json=body)
    assert r.status_code == 201, r.text
    return r.json()


def _run(env, run_id):
    r = env.client.get(f"/v2/tts/runs/{run_id}", headers=env.h)
    assert r.status_code == 200, r.text
    return r.json()


def _by_kind(run):
    return {step["kind"]: step for step in run["steps"]}


def _outs(job_id, names, payload=None):
    payload = payload or {}
    result = []
    for name in names:
        data = payload.get(name, name.encode())
        result.append({"id": uuid.uuid4().hex, "name": name,
                       "path": f"jobs/{job_id}/output/{name}", "size": len(data),
                       "sha256": hashlib.sha256(data).hexdigest(), "ready": True})
    return result


def _claim_step(env, kind):
    action = _poll(env)["action"]
    assert action is not None and action["type"] == "job", action
    assert action["job"]["kind"] == kind, (action["job"]["kind"], kind)
    return action


def _finish_step(env, kind, names, status="succeeded", payload=None, error=None):
    action = _claim_step(env, kind)
    outputs = _outs(action["job"]["id"], names, payload)
    _finish(env, action["id"], status=status, outputs=outputs, error=error)
    return action


def _snapshot(env, run_id):
    svc = env.app.state.tts
    with svc.engine.begin() as c:
        return svc._run_snapshot(c, svc._run_by_id(c, run_id))


def _count_actions(env, *statuses):
    with env.app.state.tts.engine.begin() as c:
        marks = ",".join(f"'{s}'" for s in statuses)
        return c.execute(text(
            f"SELECT COUNT(*) FROM tts_actions WHERE type='job' AND status IN ({marks})")).scalar_one()


def _task_payload(env, task_id, runs):
    state = env.client.get("/v2/tts/state", headers=env.h).json()
    task = next(item for item in state["tasks"] if item["id"] == task_id)
    files = [{key: item[key] for key in
              ("id", "name", "path", "size", "sha256", "ready", "kind", "job_id")}
             for item in task["files"]]
    jobs = [{key: item[key] for key in
             ("id", "kind", "status", "progress", "phase", "created_at", "started_at",
              "ended_at", "error", "params", "input_ids")}
            for item in task["jobs"]]
    return {"id": task["id"], "name": task["name"], "created_at": task["created_at"],
            "files": files, "jobs": jobs, "runs": runs, "status": task["status"]}


def _wipe_index(env):
    """模拟服务端 SQLite 丟失：任务/文件/作业/Run/动作全部清空。"""
    with env.app.state.tts.engine.begin() as c:
        c.execute(text("DELETE FROM tts_actions"))
        c.execute(text("DELETE FROM tts_tasks"))


# ---------------- 版本 ----------------

def test_every_control_and_status_change_bumps_version(tts_env):
    env = tts_env
    _heartbeat(env)
    task, fid = _prepare(env)
    run = _create(env, task["id"], fid, skip_steps=["remove_backing", "remove_reverb"])
    version = run["version"]
    assert version >= 1

    _finish_step(env, "separate_vocals", ["vocals.wav", "instrumental.wav"])
    after_separate = _run(env, run["id"])
    assert after_separate["version"] > version
    version = after_separate["version"]

    r = env.client.post(f"/v2/tts/runs/{run['id']}/control", headers=env.h,
                        json={"action": "pause"})
    assert r.json()["version"] > version
    version = r.json()["version"]
    r = env.client.post(f"/v2/tts/runs/{run['id']}/control", headers=env.h,
                        json={"action": "resume"})
    assert r.json()["version"] > version
    version = r.json()["version"]

    _finish_step(env, "preview_clip", ["converted.wav"])
    waiting = _run(env, run["id"])
    assert waiting["status"] == "waiting_user"
    assert waiting["version"] > version
    version = waiting["version"]

    r = env.client.post(f"/v2/tts/runs/{run['id']}/control", headers=env.h,
                        json={"action": "skip"})
    assert r.status_code == 200, r.text
    assert r.json()["version"] > version
    assert _by_kind(r.json())["preview_clip"]["decision"] == "skip"

    _finish_step(env, "convert", ["converted.wav"])
    _finish_step(env, "mix", ["mix.wav"])

    # 失败后的重试也要产生新版本，并创建新的 attempt（job_id 改变）。
    task2, fid2 = _prepare(env, name="retry")
    run2 = _create(env, task2["id"], fid2, gate_enabled=False,
                   skip_steps=["remove_backing", "remove_reverb"])
    _finish_step(env, "separate_vocals", ["vocals.wav", "instrumental.wav"])
    failed = _finish_step(env, "convert", ["converted.wav"], status="failed", error="显存不足")
    before = _run(env, run2["id"])
    assert before["status"] == "failed"
    r = env.client.post(f"/v2/tts/runs/{run2['id']}/control", headers=env.h,
                        json={"action": "retry"})
    assert r.status_code == 200, r.text
    after = r.json()
    assert after["version"] > before["version"]
    assert _by_kind(after)["convert"]["job_id"] != failed["job"]["id"]


# ---------------- 下发与 ACK ----------------

def test_poll_carries_snapshot_and_ack_stops_resending(tts_env):
    env = tts_env
    _heartbeat(env)
    task, fid = _prepare(env)
    run = _create(env, task["id"], fid)

    response = _poll(env)
    assert response["action"]["job"]["kind"] == "separate_vocals"
    snapshots = response.get("runs") or []
    assert len(snapshots) == 1
    snapshot = snapshots[0]
    assert snapshot["schema"] == 1
    assert snapshot["run"]["id"] == run["id"]
    assert snapshot["version"] == _run(env, run["id"])["version"]
    assert [step["kind"] for step in snapshot["run"]["steps"]] == [
        "separate_vocals", "remove_backing", "remove_reverb",
        "preview_clip", "convert", "mix"]

    ack = {"run_id": run["id"], "version": snapshot["version"]}
    response = env.wclient.post("/worker/tts/poll", headers=env.wh,
                                json={"boot_id": BOOT, "run_acks": [ack]})
    assert response.status_code == 200
    assert not response.json().get("runs")
    with env.app.state.tts.engine.begin() as c:
        assert c.execute(text("SELECT snapshot_ack FROM tts_runs WHERE id=:r"),
                         {"r": run["id"]}).scalar_one() == snapshot["version"]

    # 旧 ACK 不能把 ack 拉回去；之后的动作产生更高版本，会重新下发。
    env.wclient.post("/worker/tts/poll", headers=env.wh,
                     json={"boot_id": BOOT,
                           "run_acks": [{"run_id": run["id"], "version": 0}]})
    with env.app.state.tts.engine.begin() as c:
        assert c.execute(text("SELECT snapshot_ack FROM tts_runs WHERE id=:r"),
                         {"r": run["id"]}).scalar_one() == snapshot["version"]

    _finish_step(env, "separate_vocals", ["vocals.wav", "instrumental.wav"])
    newer = _poll(env)
    runs = newer.get("runs") or []
    assert runs and runs[0]["version"] > snapshot["version"]


def test_waiting_gate_snapshot_keeps_queue_empty(tts_env):
    env = tts_env
    _heartbeat(env)
    task, fid = _prepare(env)
    run = _create(env, task["id"], fid, skip_steps=["remove_backing", "remove_reverb"])
    _finish_step(env, "separate_vocals", ["vocals.wav", "instrumental.wav"])
    _finish_step(env, "preview_clip", ["converted.wav"])

    current = _run(env, run["id"])
    assert current["status"] == "waiting_user"
    response = _poll(env)
    assert response["action"] is None
    assert _count_actions(env, "pending", "claimed") == 0
    snapshot = (response.get("runs") or [])[0]
    assert snapshot["run"]["status"] == "waiting_user"
    gate = next(step for step in snapshot["run"]["steps"] if step["kind"] == "preview_clip")
    assert gate["status"] == "waiting_user" and gate["decision"] == "manual"


# ---------------- 清单重建 ----------------

def test_inventory_rebuilds_interrupted_run_without_requeue(tts_env):
    env = tts_env
    _heartbeat(env)
    task, fid = _prepare(env)
    run = _create(env, task["id"], fid, skip_steps=["remove_backing"])
    snapshot = _snapshot(env, run["id"])
    payload = _task_payload(env, task["id"], [snapshot])

    _wipe_index(env)
    assert env.client.get("/v2/tts/pipeline", headers=env.h).json()["runs"] == []

    r = env.wclient.post("/worker/tts/inventory", headers=env.wh,
                         json={"boot_id": BOOT, "tasks": [payload]})
    assert r.status_code == 200, r.text

    rebuilt = _run(env, run["id"])
    assert rebuilt["status"] == "interrupted"
    steps = _by_kind(rebuilt)
    assert steps["separate_vocals"]["status"] == "interrupted"
    assert steps["remove_backing"]["status"] == "skipped"
    assert steps["remove_backing"]["decision"] == "skip"
    assert steps["preview_clip"]["status"] == "pending"
    assert "decision" not in steps["preview_clip"]
    # 恢复不会自动跑：队列里没有作业动作，poll 拿不到东西。
    assert _count_actions(env, "pending", "claimed") == 0
    assert _poll(env)["action"] is None

    # 中断步骤可重试；重试只创建一个作业，串行规则不变。
    r = env.client.post(f"/v2/tts/runs/{run['id']}/control", headers=env.h,
                        json={"action": "retry"})
    assert r.status_code == 200, r.text
    assert _by_kind(r.json())["separate_vocals"]["status"] == "queued"
    assert _count_actions(env, "pending", "claimed") == 1
    action = _poll(env)["action"]
    assert action["job"]["kind"] == "separate_vocals"
    assert _count_actions(env, "pending") == 0
    assert _count_actions(env, "claimed") == 1


def test_inventory_keeps_existing_run_and_rejects_bad_snapshots(tts_env):
    env = tts_env
    _heartbeat(env)
    task, fid = _prepare(env)
    run = _create(env, task["id"], fid)
    old = _snapshot(env, run["id"])
    # 服务器后续继续变化；工作机手里的旧快照不能回滚服务器状态。
    r = env.client.post(f"/v2/tts/runs/{run['id']}/control", headers=env.h,
                        json={"action": "pause"})
    assert r.json()["status"] == "paused"
    current = _run(env, run["id"])

    stale = copy.deepcopy(old)
    stale["version"] = 0
    stale["run"]["status"] = "succeeded"
    stale["run"]["version"] = 0
    payload = _task_payload(env, task["id"], [stale])

    r = env.wclient.post("/worker/tts/inventory", headers=env.wh,
                         json={"boot_id": BOOT, "tasks": [payload]})
    assert r.status_code == 200, r.text
    kept = _run(env, run["id"])
    assert kept["status"] == "paused"
    assert kept["version"] == current["version"]

    # 非法编号（路径穿越）与错项目快照只计入 skipped，不会落库。
    for bad_id in ("../evil", "/etc/passwd", "0" * 31, "g" * 32):
        broken = copy.deepcopy(old)
        broken["run"]["id"] = bad_id
        r = env.wclient.post("/worker/tts/inventory", headers=env.wh,
                             json={"boot_id": BOOT,
                                   "tasks": [{"id": task["id"], "name": task["name"],
                                              "runs": [broken]}]})
        assert r.status_code == 200 and r.json()["skipped"] >= 1

    wrong_task = copy.deepcopy(old)
    wrong_task["run"]["task_id"] = uuid.uuid4().hex
    r = env.wclient.post("/worker/tts/inventory", headers=env.wh,
                         json={"boot_id": BOOT,
                               "tasks": [{"id": task["id"], "name": task["name"],
                                          "runs": [wrong_task]}]})
    assert r.status_code == 200 and r.json()["skipped"] >= 1


def test_inventory_preserves_waiting_gate_for_continue(tts_env):
    env = tts_env
    _heartbeat(env)
    task, fid = _prepare(env)
    run = _create(env, task["id"], fid, skip_steps=["remove_backing", "remove_reverb"])
    _finish_step(env, "separate_vocals", ["vocals.wav", "instrumental.wav"])
    _finish_step(env, "preview_clip", ["converted.wav"])
    waiting = _run(env, run["id"])
    assert waiting["status"] == "waiting_user"
    snapshot = _snapshot(env, run["id"])
    payload = _task_payload(env, task["id"], [snapshot])

    _wipe_index(env)
    assert env.wclient.post("/worker/tts/inventory", headers=env.wh,
                            json={"boot_id": BOOT, "tasks": [payload]}).status_code == 200

    rebuilt = _run(env, run["id"])
    assert rebuilt["status"] == "waiting_user"
    gate = _by_kind(rebuilt)["preview_clip"]
    assert gate["status"] == "waiting_user" and gate["decision"] == "manual"
    assert _count_actions(env, "pending", "claimed") == 0

    r = env.client.post(f"/v2/tts/runs/{run['id']}/control", headers=env.h,
                        json={"action": "continue"})
    assert r.status_code == 200, r.text
    assert _by_kind(r.json())["convert"]["status"] == "queued"
    assert _count_actions(env, "pending", "claimed") == 1
