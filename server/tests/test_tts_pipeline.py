"""目标流水线（B 翻唱）：参数白名单、串行调度、关卡、暂停/续跑/取消/重试、试听与归档。"""
from __future__ import annotations

import hashlib
import uuid
import pytest

from sqlalchemy import text

CAPS = {
    "separation": [
        {"id": "sep-generic", "label": "通用分离", "purpose": "separation"},
        {"id": "sep-karaoke", "label": "去和声", "purpose": "backing"},
        {"id": "sep-inst", "label": "提伴奏", "purpose": "instrumental"},
        {"id": "sep-denoise", "label": "降噪", "purpose": "denoise"},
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


def _heartbeat(env, caps=None):
    r = env.wclient.post("/worker/tts/heartbeat", headers=env.wh,
                         json={"boot_id": BOOT, "capabilities": caps or CAPS})
    assert r.status_code == 200, r.text


def _poll(env):
    r = env.wclient.post("/worker/tts/poll", headers=env.wh, json={"boot_id": BOOT})
    assert r.status_code == 200, r.text
    return r.json()["action"]


def _finish(env, aid, status="succeeded", **kw):
    r = env.wclient.post(f"/worker/tts/actions/{aid}/finish", headers=env.wh,
                         json={"boot_id": BOOT, "status": status, **kw})
    assert r.status_code == 200, r.text
    return r.json()


def _prepare(env, data=b"song-bytes", name="song"):
    task = env.client.post("/v2/tts/tasks", headers=env.h, json={"name": name}).json()
    fid = env.client.put(f"/v2/tts/tasks/{task['id']}/files", headers=env.h,
                         params={"name": "song.mp4"}, content=data).json()["id"]
    for expected in ("task", "upload"):
        action = _poll(env)
        assert action is not None and action["type"] == expected
        _finish(env, action["id"], path="input/song.mp4")
    return task, fid


def _run_body(fid, **over):
    body = {"target": "cover", "preset": "standard", "input_ids": [fid],
            "skip_steps": [], "gate_enabled": True, "params": {}}
    body.update(over)
    return body


def _create(env, task_id, fid, **over):
    return env.client.post(f"/v2/tts/tasks/{task_id}/runs", headers=env.h,
                           json=_run_body(fid, **over))


def _run(env, run_id):
    r = env.client.get(f"/v2/tts/runs/{run_id}", headers=env.h)
    assert r.status_code == 200, r.text
    return r.json()


def _by_kind(run):
    return {step["kind"]: step for step in run["steps"]}


def _outs(job_id, names, payload):
    result = []
    for name in names:
        data = payload.get(name, name.encode())
        result.append({"id": uuid.uuid4().hex, "name": name,
                       "path": f"jobs/{job_id}/output/{name}", "size": len(data),
                       "sha256": hashlib.sha256(data).hexdigest(), "ready": True})
    return result


def _step(env, kind, names, *, status="succeeded", payload=None, error=None, expect=True):
    action = _poll(env)
    if action is None:
        assert not expect
        return None
    assert action["type"] == "job", action
    job = action["job"]
    assert job["kind"] == kind, (job["kind"], kind)
    payload = payload or {}
    outputs = _outs(job["id"], names, payload)
    if payload:
        r = env.wclient.post(f"/worker/tts/actions/{action['id']}/event", headers=env.wh, json={
            "boot_id": BOOT, "status": "uploading_result", "outputs": outputs})
        assert r.status_code == 200, r.text
        for out in outputs:
            if out["name"] not in payload:
                continue
            r = env.wclient.put(f"/worker/tts/actions/{action['id']}/output",
                                headers={**env.wh, "X-TTS-Boot": BOOT,
                                         "X-TTS-Sha256": out["sha256"],
                                         "X-TTS-Size": str(out["size"])},
                                params={"file_id": out["id"]}, content=payload[out["name"]])
            assert r.status_code == 200, r.text
    _finish(env, action["id"], status=status, outputs=outputs, error=error)
    return action


def _count_actions(env, *statuses):
    with env.app.state.tts.engine.begin() as c:
        marks = ",".join(f"'{s}'" for s in statuses)
        return c.execute(text(
            f"SELECT COUNT(*) FROM tts_actions WHERE type='job' AND status IN ({marks})")).scalar_one()


def _file(env, file_id):
    with env.app.state.tts.engine.begin() as c:
        return c.execute(text("SELECT * FROM tts_files WHERE id=:f"), {"f": file_id}).first()


# ---------------- 页面契约 ----------------

def test_pipeline_schema_choices_and_presets(tts_env):
    env = tts_env
    empty = env.client.get("/v2/tts/pipeline", headers=env.h).json()
    # 工作机还没上报能力时列表为空，但结构仍然完整，页面可以正常渲染。
    assert empty["schema"]["convert"][0]["choices"] == []

    _heartbeat(env)
    body = env.client.get("/v2/tts/pipeline", headers=env.h).json()
    assert body["runs"] == [] and body["archived"] == []
    assert set(body["schema"]) >= {"separate_vocals", "remove_backing", "remove_reverb",
                                   "preview_clip", "convert", "mix", "train"}
    assert set(body["presets"]) == {"fast", "standard", "quality"}

    schema = body["schema"]
    for kind, params in schema.items():
        assert params, kind
        for item in params:
            assert {"key", "label", "type", "default", "group", "level", "description"} <= set(item)
            assert item["level"] in ("common", "advanced")
            if "choices" in item:
                assert isinstance(item["choices"], list)
                assert all(isinstance(choice, str) for choice in item["choices"])

    # model 参数按用途取自 Worker 能力清单；无关 purpose 的模型不出现在该步骤。
    assert schema["separate_vocals"][0]["key"] == "model"
    assert schema["separate_vocals"][0]["choices"] == ["sep-generic"]
    assert schema["remove_backing"][0]["choices"] == ["sep-karaoke"]
    assert next(item["default"] for item in schema["preview_clip"] if item["key"] == "start_seconds") is None
    assert schema["remove_reverb"][0]["choices"] == ["sep-reverb"]
    convert_model = schema["convert"][0]
    assert convert_model["type"] == "model" and convert_model["choices"] == ["voice-a"]
    assert {p["key"] for p in schema["convert"]} >= {"model", "f0_method", "pitch",
                                                    "index_rate", "protect"}
    assert {p["key"] for p in schema["convert"]} >= {
        "volume_envelope", "f0_autotune", "f0_autotune_strength", "proposed_pitch",
        "proposed_pitch_threshold", "sid", "formant_shifting", "formant_qfrency"}
    assert {p["key"] for p in schema["preview_clip"]} >= {"start_seconds", "duration_seconds"}
    assert {p["key"] for p in schema["mix"]} == {"vocals_db", "instrumental_db", "reverb", "normalize"}
    assert schema["preview_clip"][1]["choices"] == ["rmvpe", "crepe", "fcpe"]


def test_pipeline_new_routes_require_admin(tts_env):
    env = tts_env
    token = _register(env)
    h = {"X-GetMedia-Session": token}
    assert env.client.get("/v2/tts/pipeline", headers=h).status_code == 403
    assert env.client.post(f"/v2/tts/tasks/{'0' * 32}/archive", headers=h,
                           json={"archived": True}).status_code == 403
    assert env.client.get(f"/v2/tts/runs/{'0' * 32}", headers=h).status_code == 403
    assert env.client.post(f"/v2/tts/runs/{'0' * 32}/control", headers=h,
                           json={"action": "pause"}).status_code == 403


# ---------------- 创建与参数白名单 ----------------

def test_create_run_validates_target_preset_inputs_and_params(tts_env):
    env = tts_env
    _heartbeat(env)
    task, fid = _prepare(env)

    assert _create(env, task["id"], fid, target="podcast").status_code == 422
    assert _create(env, task["id"], fid, preset="turbo").status_code == 422
    assert _create(env, task["id"], fid, input_ids=[]).status_code == 422
    assert _create(env, task["id"], fid, input_ids=[fid, fid]).status_code == 422
    assert _create(env, task["id"], fid, skip_steps=["convert"]).status_code == 422
    assert _create(env, task["id"], fid, params={"nope": {}}).status_code == 422
    r = _create(env, task["id"], fid, params={"convert": {"path": "C:\\secret"}})
    assert r.status_code == 422 and r.json()["code"] == "invalid_params"
    assert _create(env, task["id"], fid,
                   params={"convert": {"model": "ghost"}}).status_code == 422
    assert _create(env, task["id"], fid,
                   params={"convert": {"pitch": 99}}).status_code == 422

    # 另一个任务的文件不能拿来跑本项目
    other, other_fid = _prepare(env, name="other")
    r = _create(env, task["id"], other_fid)
    assert r.status_code == 409 and r.json()["code"] == "invalid_inputs"

    ok = _create(env, task["id"], fid, skip_steps=["remove_backing"], gate_enabled=False)
    assert ok.status_code == 201, ok.text
    run = ok.json()
    assert run["target"] == "cover" and run["preset"] == "standard"
    assert run["status"] == "queued" and run["gate_enabled"] is False
    assert [s["kind"] for s in run["steps"]] == [
        "separate_vocals", "remove_backing", "remove_reverb", "preview_clip", "convert", "mix"]
    steps = _by_kind(run)
    assert steps["separate_vocals"]["status"] == "queued"
    assert steps["remove_backing"]["status"] == "skipped"
    assert steps["remove_backing"]["decision"] == "skip"
    assert steps["preview_clip"]["status"] == "skipped"
    assert steps["preview_clip"]["decision"] == "auto"
    assert steps["convert"]["status"] == "pending"
    # 只推进第一个步骤：队列里只有一个作业动作，其余步骤不提前占位。
    assert _count_actions(env, "pending", "claimed") == 1

    # 同一项目不能同时跑两个未结束的运行
    assert _create(env, task["id"], fid).status_code == 409


def test_skipped_steps_do_not_require_their_models(tts_env):
    """显式跳过的步骤不应因为工作机没有该用途模型而挡住整个提交。"""
    env = tts_env
    _heartbeat(env, caps={"separation": [{"id": "sep-generic"}],
                          "voice": [{"id": "voice-a"}],
                          "f0_methods": ["rmvpe"]})
    task, fid = _prepare(env)
    r = _create(env, task["id"], fid, skip_steps=["remove_backing", "remove_reverb"])
    assert r.status_code == 201, r.text
    steps = _by_kind(r.json())
    assert steps["remove_backing"]["status"] == "skipped"
    assert steps["remove_reverb"]["status"] == "skipped"
    assert steps["separate_vocals"]["status"] == "queued"


def test_input_must_be_ready_and_inside_the_project(tts_env):
    env = tts_env
    _heartbeat(env)
    task = env.client.post("/v2/tts/tasks", headers=env.h, json={"name": "draft"}).json()
    fid = env.client.put(f"/v2/tts/tasks/{task['id']}/files", headers=env.h,
                         params={"name": "x.wav"}, content=b"x").json()["id"]
    r = _create(env, task["id"], fid)
    assert r.status_code == 409 and r.json()["code"] == "input_not_ready"
    with env.app.state.tts.engine.begin() as c:
        c.execute(text("UPDATE tts_files SET ready=1, path='jobs/x/output/v.wav' WHERE id=:f"),
                  {"f": fid})
    r = _create(env, task["id"], fid)
    assert r.status_code == 409 and r.json()["code"] == "invalid_inputs"


def test_staged_copy_does_not_block_a_ready_input(tts_env):
    """ready 决定能否开工；staged 只说明服务器有没有副本，两者不能混为一谈。"""
    env = tts_env
    _heartbeat(env)
    task, fid = _prepare(env)
    with env.app.state.tts.engine.begin() as c:
        c.execute(text("UPDATE tts_files SET staged=1 WHERE id=:f"), {"f": fid})
    ok = _create(env, task["id"], fid)
    assert ok.status_code == 201, ok.text
    assert _by_kind(ok.json())["separate_vocals"]["status"] == "queued"


# ---------------- 串行推进与关卡 ----------------

def test_full_chain_gate_preview_continue_and_reuse(tts_env):
    env = tts_env
    _heartbeat(env)
    task, fid = _prepare(env)
    run = _create(env, task["id"], fid, skip_steps=["remove_backing"]).json()

    first = _step(env, "separate_vocals", ["vocals.wav", "instrumental.wav"])
    run = _run(env, run["id"])
    assert run["status"] == "queued"
    assert _by_kind(run)["remove_backing"]["status"] == "skipped"
    assert _by_kind(run)["remove_reverb"]["status"] == "queued"
    assert _count_actions(env, "pending", "claimed") == 1

    _step(env, "remove_reverb", ["vocals.wav"])
    run = _run(env, run["id"])
    assert _by_kind(run)["preview_clip"]["status"] == "queued"

    preview_payload = {"converted.wav": b"RIFF-preview-one"}
    _step(env, "preview_clip", ["converted.wav"], payload=preview_payload)
    run = _run(env, run["id"])
    gate = _by_kind(run)["preview_clip"]
    assert run["status"] == "waiting_user"
    assert gate["status"] == "waiting_user" and not gate.get("decision")
    assert len(gate["output_ids"]) == 1
    old_preview_id = gate["output_ids"][0]
    # 等待确认时队列里不能留任何作业动作，也不能自动确认消费暂存。
    assert _count_actions(env, "pending", "claimed") == 0
    assert _poll(env) is None
    assert bool(_file(env, old_preview_id)._mapping["staged"]) is True

    # 调参重新试听：同一关卡发新作业，旧产物保留。
    r = env.client.post(f"/v2/tts/runs/{run['id']}/control", headers=env.h, json={
        "action": "preview", "params": {"duration_seconds": 5, "pitch": 2}})
    assert r.status_code == 200, r.text
    gate = _by_kind(r.json())["preview_clip"]
    assert gate["status"] == "queued" and gate["params"]["pitch"] == 2
    assert gate["params"]["duration_seconds"] == 5
    assert gate["output_ids"] == [old_preview_id]
    _step(env, "preview_clip", ["converted.wav"],
          payload={"converted.wav": b"RIFF-preview-two"})
    run = _run(env, run["id"])
    gate = _by_kind(run)["preview_clip"]
    assert run["status"] == "waiting_user" and len(gate["output_ids"]) == 2

    r = env.client.post(f"/v2/tts/runs/{run['id']}/control", headers=env.h,
                        json={"action": "continue"})
    assert r.status_code == 200, r.text
    steps = _by_kind(r.json())
    assert steps["preview_clip"]["status"] == "succeeded"
    assert steps["convert"]["status"] == "queued"
    # 确认后 convert 复用刚才试听的参数（含调整过的 pitch）。
    assert steps["convert"]["params"]["pitch"] == 2
    assert steps["convert"]["params"]["model"] == "voice-a"

    convert = _step(env, "convert", ["converted.wav"],
                    payload={"converted.wav": b"RIFF-converted"})
    run = _run(env, run["id"])
    mix_step = _by_kind(run)["mix"]
    assert mix_step["status"] == "queued"
    assert mix_step["input_ids"] == [
        _by_kind(run)["convert"]["output_ids"][0],
        _by_kind(run)["separate_vocals"]["output_ids"][1],
    ]
    _step(env, "mix", ["mix.wav"], payload={"mix.wav": b"RIFF-mix"})
    run = _run(env, run["id"])
    assert run["status"] == "succeeded"
    for step in run["steps"]:
        assert step["status"] in ("succeeded", "skipped")
    assert _count_actions(env, "pending", "claimed") == 0
    # 历史作业仍能通过旧接口读取。
    assert env.client.get(f"/v2/tts/jobs/{convert['job']['id']}",
                          headers=env.h).status_code == 200


def test_gate_disabled_auto_and_manual_skip(tts_env):
    env = tts_env
    _heartbeat(env)
    task, fid = _prepare(env)
    run = _create(env, task["id"], fid, gate_enabled=False,
                  skip_steps=["remove_backing", "remove_reverb"]).json()
    assert _by_kind(run)["preview_clip"]["decision"] == "auto"
    _step(env, "separate_vocals", ["vocals.wav", "instrumental.wav"])
    _step(env, "convert", ["converted.wav"])
    assert _by_kind(_run(env, run["id"]))["mix"]["status"] == "queued"
    _step(env, "mix", ["mix.wav"])
    assert _run(env, run["id"])["status"] == "succeeded"

    # 关卡开启时用户跳过：preview 记为 skip，convert 直接开始。
    task2, fid2 = _prepare(env, name="second")
    run2 = _create(env, task2["id"], fid2, skip_steps=["remove_backing", "remove_reverb"]).json()
    _step(env, "separate_vocals", ["vocals.wav", "instrumental.wav"])
    _step(env, "preview_clip", ["converted.wav"])
    assert _run(env, run2["id"])["status"] == "waiting_user"
    r = env.client.post(f"/v2/tts/runs/{run2['id']}/control", headers=env.h,
                        json={"action": "skip"})
    assert r.status_code == 200, r.text
    steps = _by_kind(r.json())
    assert steps["preview_clip"]["status"] == "skipped"
    assert steps["preview_clip"]["decision"] == "skip"
    assert steps["convert"]["status"] == "queued"
    assert _poll(env)["job"]["kind"] == "convert"


# ---------------- 暂停 / 续跑 / 取消 / 重试 ----------------

def test_pause_and_resume_hold_the_queue(tts_env):
    env = tts_env
    _heartbeat(env)
    task, fid = _prepare(env)
    run = _create(env, task["id"], fid, skip_steps=["remove_backing", "remove_reverb"]).json()

    r = env.client.post(f"/v2/tts/runs/{run['id']}/control", headers=env.h,
                        json={"action": "pause"})
    assert r.status_code == 200 and r.json()["status"] == "paused"
    assert _count_actions(env, "pending", "claimed") == 0
    assert _poll(env) is None

    r = env.client.post(f"/v2/tts/runs/{run['id']}/control", headers=env.h,
                        json={"action": "resume"})
    assert r.json()["status"] == "queued"
    action = _poll(env)
    assert action["job"]["kind"] == "separate_vocals"

    # 运行中暂停：当前步骤照常结束，但不再创建下一步骤的作业。
    env.client.post(f"/v2/tts/runs/{run['id']}/control", headers=env.h, json={"action": "pause"})
    _finish(env, action["id"], outputs=_outs(action["job"]["id"],
                                             ["vocals.wav", "instrumental.wav"], {}))
    run_now = _run(env, run["id"])
    assert run_now["status"] == "paused"
    assert _by_kind(run_now)["separate_vocals"]["status"] == "succeeded"
    assert _by_kind(run_now)["convert"]["status"] == "pending"
    assert _count_actions(env, "pending", "claimed") == 0
    assert _poll(env) is None

    env.client.post(f"/v2/tts/runs/{run['id']}/control", headers=env.h, json={"action": "resume"})
    assert _poll(env)["job"]["kind"] == "preview_clip"


def test_cancel_run_keeps_files_and_stops_queue(tts_env):
    env = tts_env
    _heartbeat(env)
    task, fid = _prepare(env)
    run = _create(env, task["id"], fid).json()
    r = env.client.post(f"/v2/tts/runs/{run['id']}/control", headers=env.h,
                        json={"action": "cancel"})
    assert r.status_code == 200 and r.json()["status"] == "cancelled"
    assert all(step["status"] == "cancelled" for step in r.json()["steps"])
    assert _count_actions(env, "pending", "claimed") == 0
    assert _poll(env) is None
    # 运行数据与素材保留
    assert _file(env, fid) is not None
    assert env.client.get("/v2/tts/state", headers=env.h).json()["tasks"][0]["files"][0]["ready"] is True

    # 运行中取消：交给既有的 cancel_requested 心跳语义，工作机回传 cancelled 后同步到步骤。
    task2, fid2 = _prepare(env, name="second")
    run2 = _create(env, task2["id"], fid2).json()
    action = _poll(env)
    env.client.post(f"/v2/tts/runs/{run2['id']}/control", headers=env.h, json={"action": "cancel"})
    assert _finish(env, action["id"], status="cancelled",
                   error="作业已取消")["ok"] is True
    assert _run(env, run2["id"])["status"] == "cancelled"


def test_retry_creates_new_job_and_keeps_old_files(tts_env):
    env = tts_env
    _heartbeat(env)
    task, fid = _prepare(env)
    run = _create(env, task["id"], fid, skip_steps=["remove_backing"]).json()
    _step(env, "separate_vocals", ["vocals.wav", "instrumental.wav"])
    failed = _step(env, "remove_reverb", ["vocals.wav"], status="failed", error="显存不足")
    run_now = _run(env, run["id"])
    assert run_now["status"] == "failed"
    assert _by_kind(run_now)["remove_reverb"]["error"] == "显存不足"
    assert _by_kind(run_now)["preview_clip"]["status"] == "cancelled"
    old_job = failed["job"]["id"]

    r = env.client.post(f"/v2/tts/runs/{run['id']}/control", headers=env.h,
                        json={"action": "retry"})
    assert r.status_code == 200, r.text
    step = _by_kind(r.json())["remove_reverb"]
    assert step["status"] == "queued"
    assert step["job_id"] != old_job
    assert r.json()["status"] == "queued"
    # 旧作业仍在，旧产物文件也保留（失败前已登记的那份）。
    assert env.client.get(f"/v2/tts/jobs/{old_job}", headers=env.h).json()["status"] == "failed"
    assert any(f["name"] == "vocals.wav" for f in
               env.client.get("/v2/tts/state", headers=env.h).json()["tasks"][0]["files"])

    _step(env, "remove_reverb", ["vocals.wav"])
    assert _by_kind(_run(env, run["id"]))["preview_clip"]["status"] == "queued"


# ---------------- 失败与断线不推进 ----------------

def test_missing_role_output_fails_without_advancing(tts_env):
    env = tts_env
    _heartbeat(env)
    task, fid = _prepare(env)
    run = _create(env, task["id"], fid).json()
    _step(env, "separate_vocals", ["vocals.wav"])
    run_now = _run(env, run["id"])
    assert run_now["status"] == "failed"
    step = _by_kind(run_now)["separate_vocals"]
    assert step["status"] == "failed" and "instrumental.wav" in step["error"]
    assert _by_kind(run_now)["remove_backing"]["status"] == "cancelled"
    assert _poll(env) is None


def test_lease_expiry_interrupts_run_and_keeps_queue_clean(tts_env):
    env = tts_env
    _heartbeat(env)
    task, fid = _prepare(env)
    run = _create(env, task["id"], fid).json()
    _poll(env)
    env.clock.advance(61)
    listed = env.client.get("/v2/tts/pipeline", headers=env.h).json()
    current = next(item for item in listed["runs"] if item["id"] == run["id"])
    assert current["status"] == "interrupted"
    assert _by_kind(current)["separate_vocals"]["status"] == "interrupted"
    assert _poll(env) is None


# ---------------- 试听（Range / 恢复 / 不 ACK） ----------------

def _reach_gate(env, payload):
    task, fid = _prepare(env)
    run = _create(env, task["id"], fid, skip_steps=["remove_backing", "remove_reverb"]).json()
    _step(env, "separate_vocals", ["vocals.wav", "instrumental.wav"])
    _step(env, "preview_clip", ["converted.wav"], payload={"converted.wav": payload})
    run_now = _run(env, run["id"])
    gate = _by_kind(run_now)["preview_clip"]
    return task, run, gate["output_ids"][0]


def test_preview_stream_range_inline_and_no_ack(tts_env):
    env = tts_env
    _heartbeat(env)
    data = b"RIFF" + bytes(range(64))
    _task, _run_obj, file_id = _reach_gate(env, data)

    r = env.client.get(f"/v2/tts/files/{file_id}/preview", headers=env.h)
    assert r.status_code == 200 and r.content == data
    assert r.headers["accept-ranges"] == "bytes"
    assert r.headers["content-disposition"].startswith("inline")

    r = env.client.get(f"/v2/tts/files/{file_id}/preview", headers={**env.h, "Range": "bytes=0-3"})
    assert r.status_code == 206 and r.content == b"RIFF"
    assert "content-range" in {k.lower() for k in r.headers}
    # 试听不应产生 ACK：暂存仍在，工作机不用重新上传。
    assert bool(_file(env, file_id)._mapping["staged"]) is True
    assert env.client.get(f"/v2/tts/files/{file_id}/preview", headers=env.h).status_code == 200
    assert env.client.get(f"/v2/tts/files/{'f' * 32}/preview", headers=env.h).status_code == 404


def test_preview_restores_when_server_copy_is_gone(tts_env):
    env = tts_env
    _heartbeat(env)
    data = b"RIFF-restore-me"
    _task, _run_obj, file_id = _reach_gate(env, data)
    info = env.client.get(f"/v2/tts/state", headers=env.h).json()["tasks"][0]["files"]
    target = next(f for f in info if f["id"] == file_id)
    r = env.client.post(f"/v2/tts/files/{file_id}/ack", headers=env.h,
                        json={"size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
    assert r.status_code == 200 and target["sha256"] == hashlib.sha256(data).hexdigest()

    r = env.client.get(f"/v2/tts/files/{file_id}/preview", headers=env.h)
    assert r.status_code == 409 and r.json()["code"] == "file_restoring"

    action = _poll(env)
    assert action["type"] == "restore" and action["file"]["id"] == file_id
    headers = {**env.wh, "X-TTS-Boot": BOOT, "X-TTS-Sha256": hashlib.sha256(data).hexdigest(),
               "X-TTS-Size": str(len(data))}
    r = env.wclient.put(f"/worker/tts/actions/{action['id']}/output", headers=headers,
                        params={"file_id": file_id}, content=data)
    assert r.status_code == 200, r.text
    _finish(env, action["id"], path="input/song.mp4")
    r = env.client.get(f"/v2/tts/files/{file_id}/preview", headers=env.h)
    assert r.status_code == 200 and r.content == data


# ---------------- 归档 / 旧接口 ----------------

def test_archive_is_task_level_and_keeps_runs(tts_env):
    env = tts_env
    _heartbeat(env)
    task, fid = _prepare(env)
    run = _create(env, task["id"], fid).json()
    r = env.client.post(f"/v2/tts/tasks/{task['id']}/archive", headers=env.h,
                        json={"archived": True})
    assert r.status_code == 200 and r.json() == {"task_id": task["id"], "archived": True}
    listed = env.client.get("/v2/tts/pipeline", headers=env.h).json()
    assert task["id"] in listed["archived"]
    assert any(item["id"] == run["id"] for item in listed["runs"])

    env.client.post(f"/v2/tts/tasks/{task['id']}/archive", headers=env.h,
                    json={"archived": False})
    assert env.client.get("/v2/tts/pipeline", headers=env.h).json()["archived"] == []


def test_old_job_api_stays_limited_to_existing_kinds(tts_env):
    env = tts_env
    _heartbeat(env)
    task, fid = _prepare(env)
    for kind in ("separate_vocals", "preview_clip", "mix"):
        r = env.client.post(f"/v2/tts/tasks/{task['id']}/jobs", headers=env.h,
                            json={"kind": kind, "input_ids": [fid], "params": {}})
        assert r.status_code == 422 and r.json()["code"] == "invalid_kind"
    ok = env.client.post(f"/v2/tts/tasks/{task['id']}/jobs", headers=env.h,
                         json={"kind": "separate", "input_ids": [fid], "params": {"model": "sep-generic"}})
    assert ok.status_code == 201, ok.text
    listed = env.client.get("/v2/tts/pipeline", headers=env.h).json()
    assert listed["runs"] == []


def test_control_rejects_unknown_run_and_bad_actions(tts_env):
    env = tts_env
    _heartbeat(env)
    assert env.client.post(f"/v2/tts/runs/{'0' * 32}/control", headers=env.h,
                           json={"action": "pause"}).status_code == 404
    task, fid = _prepare(env)
    run = _create(env, task["id"], fid).json()
    r = env.client.post(f"/v2/tts/runs/{run['id']}/control", headers=env.h,
                        json={"action": "explode"})
    assert r.status_code == 422 and r.json()["code"] == "invalid_action"
    r = env.client.post(f"/v2/tts/runs/{run['id']}/control", headers=env.h,
                        json={"action": "skip", "step_id": "0" * 32})
    assert r.status_code == 404
    r = env.client.post(f"/v2/tts/runs/{run['id']}/control", headers=env.h,
                        json={"action": "skip",
                              "step_id": _by_kind(run)["separate_vocals"]["id"]})
    assert r.status_code == 422 and r.json()["code"] == "not_skippable"


# ---------------- 进阶参数 schema 与架构筛选 ----------------

ARCH_CAPS = {
    "separation": [
        {"id": "sep-mdx", "label": "MDX", "purpose": "separation", "architecture": "MDX-Net"},
        {"id": "sep-vr", "label": "VR", "purpose": "separation", "architecture": "VR"},
        {"id": "sep-mdxc", "label": "MDX-C", "purpose": "separation", "architecture": "MDX-C"},
        {"id": "sep-demucs", "label": "Demucs", "purpose": "separation", "architecture": "Demucs"},
        {"id": "sep-karaoke", "label": "去和声", "purpose": "backing", "architecture": "VR"},
        {"id": "sep-reverb", "label": "去混响", "purpose": "reverb", "architecture": "MDX-Net"},
    ],
    "voice": [{"id": "voice-a", "label": "模型 A"}],
    "f0_methods": ["rmvpe", "crepe", "fcpe"],
    "formats": ["wav"],
    "pretrained": [],
}


def test_schema_describes_advanced_params_with_groups_types_and_ranges(tts_env):
    env = tts_env
    _heartbeat(env, caps=ARCH_CAPS)
    schema = env.client.get("/v2/tts/pipeline", headers=env.h).json()["schema"]

    separation = {item["key"]: item for item in schema["separate_vocals"]}
    # 已测基线值直接作为默认值，页面不改也能复现现有效果。
    assert separation["normalization"]["default"] == 0.9
    assert separation["amplification"]["default"] == 0.0
    assert separation["mdx_segment_size"]["default"] == 256
    assert separation["mdx_overlap"]["default"] == 0.25
    assert separation["mdx_hop_length"]["default"] == 1024
    assert separation["vr_window_size"]["default"] == 512
    assert separation["vr_aggression"]["default"] == 5
    assert separation["vr_post_process_threshold"]["default"] == 0.2
    assert separation["mdxc_pitch_shift"]["default"] == 0
    for key in ("invert_spect", "mdx_enable_denoise", "vr_enable_tta",
                "vr_high_end_process", "vr_enable_post_process",
                "mdxc_override_model_segment_size"):
        assert separation[key]["type"] == "boolean"
        assert separation[key]["default"] is False
    for key in ("mdx_segment_size", "vr_aggression", "mdxc_pitch_shift"):
        assert separation[key]["type"] == "integer"
        assert separation[key]["min"] < separation[key]["max"]
    assert separation["mdx_overlap"]["min"] == 0.0 and separation["mdx_overlap"]["max"] == 0.99
    assert separation["vr_aggression"]["min"] == 0 and separation["vr_aggression"]["max"] == 20
    assert separation["mdx_segment_size"]["arch"] == "mdx"
    assert separation["vr_aggression"]["arch"] == "vr"
    assert separation["mdxc_pitch_shift"]["arch"] == "mdxc"
    # Demucs 的 bool 开关受上游 argparse 限制，不暴露任何专属参数。
    assert not any(item.get("arch") == "demucs" for item in separation.values())
    for item in separation.values():
        assert item["description"] and item["group"]

    convert = {item["key"]: item for item in schema["convert"]}
    assert convert["volume_envelope"]["min"] == 0 and convert["volume_envelope"]["max"] == 1
    assert convert["f0_autotune"]["type"] == "boolean"
    assert convert["f0_autotune_strength"]["max"] == 1
    assert convert["proposed_pitch"]["type"] == "boolean"
    assert convert["proposed_pitch_threshold"]["min"] == 50
    assert convert["proposed_pitch_threshold"]["max"] == 1199
    assert convert["sid"]["type"] == "integer"
    assert convert["formant_shifting"]["type"] == "boolean"
    assert convert["formant_qfrency"]["min"] == 0 and convert["formant_qfrency"]["max"] == 2


def test_separation_params_are_limited_to_the_model_architecture(tts_env):
    env = tts_env
    _heartbeat(env, caps=ARCH_CAPS)
    task, fid = _prepare(env)
    r = _create(env, task["id"], fid, params={
        "separate_vocals": {"model": "sep-mdx", "normalization": 0.8,
                            "mdx_overlap": 0.4, "vr_aggression": 9},
        "convert": {"model": "voice-a", "f0_autotune": True,
                    "f0_autotune_strength": 0.7, "formant_shifting": True, "formant_timbre": 0.5},
    })
    assert r.status_code == 201, r.text
    steps = _by_kind(r.json())
    params = steps["separate_vocals"]["params"]
    assert params["model"] == "sep-mdx"
    assert params["normalization"] == 0.8
    assert params["mdx_overlap"] == 0.4
    assert params["mdx_segment_size"] == 256  # 基线默认值
    assert "vr_aggression" not in params      # 别的架构的键不下发
    assert params["mdx_enable_denoise"] is False  # 布尔默认值显式落盘，便于重放
    assert steps["convert"]["params"]["f0_autotune"] is True
    assert steps["convert"]["params"]["f0_autotune_strength"] == 0.7
    assert steps["convert"]["params"]["formant_shifting"] is True
    assert steps["convert"]["params"]["formant_timbre"] == 0.5

    action = _poll(env)
    assert action["job"]["kind"] == "separate_vocals"
    job_params = action["job"]["params"]
    assert job_params == params


def test_separation_params_out_of_range_or_wrong_type_are_rejected(tts_env):
    env = tts_env
    _heartbeat(env, caps=ARCH_CAPS)
    task, fid = _prepare(env)
    bad = [
        {"model": "sep-mdx", "mdx_overlap": 2},
        {"model": "sep-vr", "vr_aggression": 99},
        {"model": "sep-mdxc", "mdxc_pitch_shift": -13},
        {"model": "sep-mdx", "mdx_segment_size": "256"},
        {"model": "sep-mdx", "mdx_enable_denoise": 1},
        {"model": "sep-mdx", "path": "C:\\secret"},
    ]
    for params in bad:
        r = _create(env, task["id"], fid, params={"separate_vocals": params})
        assert r.status_code == 422, params
    for params in ({"volume_envelope": 2}, {"f0_autotune": "yes"},
                   {"proposed_pitch_threshold": 1200}, {"sid": 100}):
        r = _create(env, task["id"], fid, params={"convert": {"model": "voice-a", **params}})
        assert r.status_code == 422, params


def test_presets_keep_their_baseline_values_through_real_params(tts_env):
    env = tts_env
    _heartbeat(env, caps=ARCH_CAPS)
    expected = {
        "fast": ("rmvpe", 0.6, 0.35, 10),
        "standard": ("rmvpe", 0.75, 0.5, 15),
        "quality": ("fcpe", 0.9, 0.5, 20),
    }
    for preset, (f0, index_rate, protect, duration) in expected.items():
        task, fid = _prepare(env, name=f"preset-{preset}")
        run = _create(env, task["id"], fid, preset=preset)
        assert run.status_code == 201, run.text
        steps = _by_kind(run.json())
        assert steps["convert"]["params"]["f0_method"] == f0
        assert steps["convert"]["params"]["index_rate"] == index_rate
        assert steps["convert"]["params"]["protect"] == protect
        # 新增的进阶项在预设下保持 Applio 原行为。
        assert steps["convert"]["params"]["volume_envelope"] == 1.0
        assert steps["convert"]["params"]["f0_autotune"] is False
        assert steps["convert"]["params"]["sid"] == 0
        assert steps["preview_clip"]["params"]["duration_seconds"] == duration
        # 清掉本轮的排队作业，下一轮 _prepare 才不会先领到上一个 Run 的步骤。
        action = _poll(env)
        assert action is not None and action["job"]["kind"] == "separate_vocals"
        _finish(env, action["id"], status="cancelled")


def test_training_review_excludes_files_and_keeps_complete_checkpoint_pairs(tts_env):
    env = tts_env
    base = {"id": "base-40", "sample_rate": 40000, "architecture": "HiFi-GAN", "f0": True,
            "g_present": True, "d_present": True, "available": True}
    _heartbeat(env, {**CAPS, "pretrained": [base]})
    task, fid = _prepare(env)
    result = _create(env, task["id"], fid, target="train",
                     params={"train": {"name": "训练验收", "epochs": 2, "save_every": 1}},
                     skip_steps=["remove_backing", "remove_reverb"])
    assert result.status_code == 201, result.text
    run = result.json()
    rid = run["id"]

    def control(action, step, params=None):
        return env.client.post(f"/v2/tts/runs/{rid}/control", headers=env.h,
                               json={"action": action, "step_id": step, "params": params})

    _step(env, "extract_audio", ["audio-001.wav"])
    _step(env, "separate_vocals", ["vocals.wav", "instrumental.wav"])
    _step(env, "prepare_dataset", ["clip-001.wav", "clip-002.wav", "dataset.json"])
    gate = _by_kind(_run(env, rid))["dataset_review"]
    assert gate["status"] == "waiting_user" and _poll(env) is None
    assert control("continue", gate["id"], {"excluded_ids": gate["input_ids"]}).status_code == 422
    kept, excluded = gate["input_ids"]
    assert control("continue", gate["id"], {"excluded_ids": [excluded]}).status_code == 200
    train = _poll(env)
    assert train["job"]["kind"] == "train" and train["job"]["input_ids"] == [kept]
    assert train["job"]["params"]["pretrained"] == "base-40"
    names = ["G_2.pth", "D_2.pth", "G_4.pth", "D_4.pth", "voice_1e_2s.pth",
             "voice_2e_4s.pth", "voice.index"]
    outputs = _outs(train["job"]["id"], names, {})
    outputs[0]["size"] = 500 * 1024**2
    _finish(env, train["id"], outputs=outputs)
    waiting = _by_kind(_run(env, rid))["checkpoint_compare"]
    assert waiting["status"] == "waiting_user" and _poll(env) is None
    assert control("preview", waiting["id"]).status_code == 200
    _step(env, "checkpoint_compare", ["preview-001.wav", "preview-002.wav"])
    after = _run(env, rid)
    gate = _by_kind(after)["checkpoint_compare"]
    assert gate["status"] == "waiting_user" and _poll(env) is None
    assert len(after["checkpoints"]) == 2 and after["checkpoints"][0]["g"]["size"] == outputs[0]["size"]
    selection, other = after["checkpoints"]
    stale = {"checkpoint_id": selection["id"], "cleanup_ids": [selection["g"]["id"]]}
    assert control("continue", gate["id"], stale).status_code == 409
    cleanup = [other[role]["id"] for role in ("g", "d", "inference")]
    assert control("continue", gate["id"], {"checkpoint_id": selection["id"], "cleanup_ids": cleanup}).status_code == 200
    register = _poll(env)
    assert register["job"]["kind"] == "register_checkpoint" and register["job"]["params"]["reviewed"]
    assert register["job"]["input_ids"][4:] == cleanup
    _finish(env, register["id"], status="failed", error="登记校验失败")
    assert all(_file(env, fid) for fid in cleanup)
    assert _file(env, excluded)
    failed = _by_kind(_run(env, rid))["register_checkpoint"]
    assert control("retry", failed["id"]).status_code == 200
    register = _poll(env)
    _finish(env, register["id"], outputs=_outs(register["job"]["id"], ["cleanup.json"], {}))
    assert all(_file(env, fid) is None for fid in cleanup)
    assert _file(env, selection["g"]["id"]) and _file(env, selection["index"]["id"])
    assert _run(env, rid)["status"] == "succeeded"


def test_training_disabled_gates_pass_all_clips_and_retain_unreviewed_files(tts_env):
    env = tts_env
    _heartbeat(env)
    task, fid = _prepare(env)
    missing = _create(env, task["id"], fid, target="train",
                      params={"train": {"name": "隔离模型", "epochs": 1, "save_every": 1}})
    assert missing.status_code == 422 and "底模" in missing.text
    result = _create(env, task["id"], fid, target="train",
                     gates={"dataset_review": False, "checkpoint_compare": False},
                     params={"train": {"name": "隔离模型", "epochs": 1, "save_every": 1, "pretrained": "none"}},
                     skip_steps=["remove_backing", "remove_reverb"])
    assert result.status_code == 201, result.text
    rid = result.json()["id"]
    _step(env, "extract_audio", ["audio-001.wav"])
    _step(env, "separate_vocals", ["vocals.wav", "instrumental.wav"])
    _step(env, "prepare_dataset", ["clip-001.wav", "clip-002.wav", "dataset.json"])
    train = _step(env, "train", ["G_2.pth", "D_2.pth", "G_4.pth", "D_4.pth",
                                "voice_1e_2s.pth", "voice_2e_4s.pth", "voice.index"])
    assert len(train["job"]["input_ids"]) == 2
    register = _step(env, "register_checkpoint", ["registration.json"])
    after = _run(env, rid)
    steps = _by_kind(after)
    assert after["status"] == "succeeded"
    assert steps["dataset_review"]["decision"] == steps["checkpoint_compare"]["decision"] == "auto"
    assert len(after["checkpoints"]) == 2
    assert register["job"]["input_ids"][0] == after["checkpoints"][-1]["id"]
    assert register["job"]["params"]["reviewed"] is False


@pytest.mark.parametrize("disabled", range(8))
def test_train_cover_three_gates_and_new_model_handoff(tts_env, disabled):
    env = tts_env
    _heartbeat(env)
    task, fid = _prepare(env)
    same_folder = env.client.put(f"/v2/tts/tasks/{task['id']}/files", headers=env.h,
                                 params={"name": "cover.mp4"}, content=b"another-song").json()["id"]
    upload = _poll(env)
    assert upload["type"] == "upload"
    _finish(env, upload["id"], path="input/cover.mp4")
    create = _create(env, task["id"], fid, target="train_cover", cover_input_id=same_folder,
                     gate_enabled=not disabled & 4,
                     gates={"dataset_review": not disabled & 1, "checkpoint_compare": not disabled & 2},
                     skip_steps=["remove_backing", "remove_reverb"],
                     params={"train": {"name": "新音色", "pretrained": "none", "epochs": 1, "save_every": 1}})
    assert create.status_code == 201, create.text
    rid = create.json()["id"]

    def control(action, kind, **params):
        step = _by_kind(_run(env, rid))[kind]
        response = env.client.post(f"/v2/tts/runs/{rid}/control", headers=env.h,
                                   json={"action": action, "step_id": step["id"], "params": params})
        assert response.status_code == 200, response.text

    assert _step(env, "extract_audio", ["audio-001.wav"])["job"]["input_ids"] == [fid]
    _step(env, "separate_vocals", ["vocals.wav", "instrumental.wav"])
    _step(env, "prepare_dataset", ["clip-001.wav"])
    if not disabled & 1:
        assert _poll(env) is None
        control("continue", "dataset_review", excluded_ids=[])
    _step(env, "train", ["G_1.pth", "D_1.pth", "voice_1e_1s.pth", "voice.index"])
    if not disabled & 2:
        assert _poll(env) is None
        control("preview", "checkpoint_compare")
        _step(env, "checkpoint_compare", ["preview-001.wav"])
        assert _poll(env) is None
        control("continue", "checkpoint_compare", checkpoint_id=_run(env, rid)["checkpoints"][0]["id"])
    registration = _step(env, "register_checkpoint", ["registration.json"])
    new_model_id = "trained-" + registration["job"]["params"]["registration_id"]
    cover = _step(env, "separate_vocals", ["vocals.wav", "instrumental.wav"])
    assert cover["job"]["input_ids"] == [same_folder]
    if not disabled & 4:
        preview = _step(env, "preview_clip", ["converted.wav"])
        assert preview["job"]["params"]["model"] == new_model_id
        assert _poll(env) is None
        control("skip", "preview_clip")
    convert = _step(env, "convert", ["converted.wav"])
    assert convert["job"]["params"]["model"] == new_model_id
    _step(env, "mix", ["mix.wav"])
    final = _run(env, rid)
    assert final["status"] == "succeeded"
    assert len([s for s in final["steps"] if s["kind"] == "separate_vocals"]) == 2
    for kind, bit in (("dataset_review", 1), ("checkpoint_compare", 2), ("preview_clip", 4)):
        assert (_by_kind(final)[kind].get("decision") == "auto") == bool(disabled & bit)


def test_vocal_processing_fixed_order_useful_roles_and_denoise_model(tts_env):
    env = tts_env
    add_denoise = {"id": "sep-denoise", "label": "Noise reduction", "purposes": ["denoise"]}
    _heartbeat(env, {**CAPS, "separation": [*CAPS["separation"], add_denoise]})
    task, fid = _prepare(env)
    bad = _create(env, task["id"], fid, target="vocals", steps=["denoise"],
                  params={"denoise": {"model": "sep-generic"}})
    assert bad.status_code == 422
    invalid_mix = _create(env, task["id"], fid, target="custom", steps=["extract_audio", "mix"])
    assert invalid_mix.status_code == 422
    result = _create(env, task["id"], fid, target="vocals",
                     steps=["denoise", "extract_audio", "remove_reverb"])
    assert result.status_code == 201, result.text
    rid = result.json()["id"]
    assert [step["kind"] for step in result.json()["steps"]] == ["extract_audio", "remove_reverb", "denoise"]
    _step(env, "extract_audio", ["audio-001.wav"])
    audio_id = _by_kind(_run(env, rid))["extract_audio"]["output_ids"][0]
    cleaned = _step(env, "remove_reverb", ["vocals.wav"])
    assert cleaned["job"]["input_ids"] == [audio_id]
    dry_id = _by_kind(_run(env, rid))["remove_reverb"]["output_ids"][0]
    noise = _step(env, "denoise", ["vocals.wav"])
    assert noise["job"]["params"]["model"] == add_denoise["id"]
    assert noise["job"]["input_ids"] == [dry_id]
    assert _run(env, rid)["status"] == "succeeded"
