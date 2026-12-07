"""Agent acceptance via the real application routes and isolated account data."""
from __future__ import annotations

import json
import time
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from conftest import hdr, make_admin, make_owner
from test_agent_runtime import choose, confirm, event, frames, install, new, say, send, session, tool
from test_format_convert import get_job, make_audio, needs_ffmpeg, submit
from test_media import PAYLOAD, build as build_media
from test_tts_worker import _finish, _poll, _transfer, _upload


def run(env, token, mode, call, message="请执行", *, hang=False):
    sid = new(env, token)
    choose(env, token, sid, mode)
    install(env, call, say())
    events = frames(send(env, token, message, sid))
    if hang:
        card = event(events, "confirmation_required")
        assert session(env, token, sid).json()["pending_confirmation"]["confirmation_id"] == card["confirmation_id"]
        events = frames(confirm(env, token, card))
    return events, sid


def data(events):
    result = event(events, "tool_end")
    assert result["ok"], result
    return json.loads(result["summary"])["data"]


def eventually(read, ready):
    for _ in range(80):
        value = read()
        if ready(value):
            return value
        time.sleep(.025)
    pytest.fail("后台任务未达到预期状态")


@pytest.mark.parametrize("role", ["full", "admin"])
@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
def test_media_actions_and_authorization(tmp_path, role, platform, monkeypatch):
    env = build_media(tmp_path)
    env.app.state.runtime.write(registration_open=True)
    if platform == "douyin":
        original = env.resolver.resolve
        monkeypatch.setattr(env.resolver, "resolve", lambda *args, **kwargs: replace(
            original(*args, **kwargs), platform="douyin", video_id="1234567890123456789"))
    share = ("https://www.bilibili.com/video/BVtest0001" if platform == "bilibili"
             else "复制打开抖音 https://v.douyin.com/sample/")
    with TestClient(env.app, base_url="https://testserver") as client:
        env.client = client
        token = make_admin(env) if role == "admin" else make_owner(env)
        other = make_owner(env, "someone_else")
        events, _ = run(env, token, "autonomous", tool("extract_create", {
            "body": {"input": share, "storage": "archive"},
        }))
        jid = data(events)["job_id"]
        job = eventually(lambda: client.get(f"/v2/extraction-jobs/{jid}", headers=hdr(token)).json(),
                         lambda item: item.get("status") == "done")
        assert job["platform"] == platform
        tid = job["track_id"]
        track = client.get(f"/v2/tracks/{tid}", headers=hdr(token)).json()
        events, _ = run(env, token, "confirm_each", tool("library_track_patch", {
            "path": {"track_id": str(tid)}, "query": {"expected_seq": track["updated_seq"]},
            "body": {"title": "验收后标题"},
        }), hang=True)
        assert data(events)["title"] == "验收后标题"
        media = tool("library_media_open", {"path": {"track_id": str(tid)}})
        events, sid = run(env, token, "full_access", media)
        action = event(events, "tool_end")["browser_action"]
        assert action == {"kind": "media", "track_id": tid, "media_type": "video"}
        messages = session(env, token, sid).json()["messages"]
        assert any(b.get("browser_action") == action for m in messages for b in m["blocks"])
        path = f"/v2/media/{tid}"
        play = client.get(path, headers={**hdr(token), "Range": "bytes=0-7"})
        assert play.status_code == 206 and play.content == PAYLOAD[:8]
        download = client.get(path, headers=hdr(token), params={"download": 1})
        assert download.content == PAYLOAD and "attachment" in download.headers["content-disposition"]
        events, _ = run(env, other, "full_access", media)
        failed = event(events, "tool_end")
        assert not failed["ok"] and "browser_action" not in failed


def test_admin_account_limits_and_invites(tts_env):
    env = tts_env
    token = env.admin_token
    full = make_owner(env, "sample_full")
    uid = env.client.get("/account/me", headers=hdr(full)).json()["id"]
    events, _ = run(env, token, "autonomous", tool("admin_limits_read", {}))
    limits = data(events)
    previous = limits["values"]
    updated = {
        field: value + (1 if value < limits["ranges"][field]["max"] else -1)
        for field, value in previous.items()
    }
    change = tool("admin_limits_update", {"body": updated})
    events, _ = run(env, full, "full_access", change)
    assert not event(events, "tool_end")["ok"]
    sid = new(env, token)
    choose(env, token, sid, "autonomous")
    install(env, change, say())
    card = event(frames(send(env, token, "调整每日额度", sid)), "confirmation_required")
    declined = frames(confirm(env, token, card, "deny", "验收拒绝"))
    assert not event(declined, "tool_end")["ok"]
    assert env.client.get("/v2/admin/limits", headers=hdr(token)).json()["values"] == previous
    events, _ = run(env, token, "full_access", change)
    assert data(events)["values"] == updated
    events, _ = run(env, token, "full_access", tool("admin_limits_update", {"body": previous}))
    assert data(events)["values"] == previous

    lower = tool("admin_account_tier_set", {
        "path": {"uid": uid}, "body": {"tier": "free", "duration": "permanent"},
    })
    events, _ = run(env, full, "full_access", lower)
    assert not event(events, "tool_end")["ok"]
    events, _ = run(env, token, "autonomous", lower, "把 sample_full 改为免费版", hang=True)
    assert event(events, "tool_end")["ok"]
    assert env.client.get("/v2/admin/accounts", headers=hdr(token), params={"uid": uid}).json()["items"][0]["tier"] == "free"
    restore = tool("admin_account_tier_set", {
        "path": {"uid": uid}, "body": {"tier": "full", "duration": "permanent"},
    })
    events, _ = run(env, token, "full_access", restore, "恢复 sample_full 为永久完整版")
    assert event(events, "tool_end")["ok"]

    events, _ = run(env, token, "autonomous", tool("admin_invites_open", {"query": {"size": 1}}))
    assert event(events, "tool_end")["browser_action"] == {"kind": "invites"}
    created = env.client.post("/v2/admin/invites", headers=hdr(token), json={"count": 1})
    assert created.status_code == 201
    code = created.json()["codes"][0]
    events, _ = run(env, token, "autonomous", tool("admin_invites_list", {}))
    assert code not in json.dumps(events)
    events, _ = run(env, token, "full_access", tool("admin_invites_create", {"body": {"count": 1}}))
    assert not event(events, "tool_end")["ok"]


@needs_ffmpeg
def test_conversion_handoff_and_real_ffmpeg(open_reg):
    env = open_reg
    token = make_owner(env)
    events, _ = run(env, token, "autonomous", tool("convert_open", {}))
    assert event(events, "tool_end")["browser_action"] == {"kind": "convert"}
    uploaded = submit(env, token, make_audio(env.tmp / "sine.mp3", seconds=1), "wav")
    assert uploaded.status_code == 202, uploaded.text
    job = get_job(env, token, uploaded.json()["id"])
    assert job["status"] == "done"
    events, _ = run(env, token, "confirm_each", tool("job_status", {"kind": "convert", "job_id": str(job["id"])}))
    assert data(events)["status"] == "done"


def test_tts_job_through_worker_protocol(tts_env):
    env = tts_env
    token = env.admin_token
    full = make_owner(env)
    task_call = tool("tts_task_create", {"body": {"name": "agent_acceptance"}})
    events, _ = run(env, full, "autonomous", task_call)
    assert not event(events, "tool_end")["ok"]
    events, _ = run(env, token, "confirm_each", task_call, hang=True)
    task = data(events)
    fid = _upload(env, task["id"])["id"]
    _transfer(env, fid)
    job_call = tool("tts_job_create", {"path": {"task_id": task["id"]}, "body": {
        "kind": "separate", "input_ids": [fid], "params": {"model": "htdemucs"},
    }})
    events, _ = run(env, token, "autonomous", job_call, hang=True)
    jid = data(events)["job_id"]
    action = _poll(env)
    assert action["type"] == "job" and action["job"]["id"] == jid
    assert _finish(env, action["id"]).status_code == 200
    events, _ = run(env, token, "full_access", tool("job_status", {"kind": "tts_job", "job_id": jid}))
    assert data(events)["status"] == "succeeded"


@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
@pytest.mark.parametrize("role", ["full", "admin"])
def test_batch_extraction_through_agent(tmp_path, platform, role):
    from test_creator_jobs import env_with_douyin, env_with_files

    env = env_with_douyin(tmp_path) if platform == "douyin" else env_with_files(tmp_path)
    with TestClient(env.app, base_url="https://testserver") as client:
        env.client = client
        token = make_admin(env) if role == "admin" else make_owner(env, "batch_full")
        url = "9" if platform == "douyin" else "https://space.bilibili.com/2/video"
        events, _ = run(env, token, "autonomous", tool("creator_job_create", {"body": {
            "url": url, "platform": platform, "mode": "latest_n", "n": 2,
            "include_pinned": False, "storage": "archive",
        }}))
        jid = data(events)["job_id"]
        path = f"/v2/creators/jobs/{jid}"
        job = eventually(lambda: client.get(path, headers=hdr(token)).json(),
                         lambda item: item.get("status") == "done")
        assert job["platform"] == platform and job["stored"] == 2
        events, _ = run(env, token, "full_access", tool("creator_job_items", {
            "path": {"job_id": str(jid)},
        }))
        items = data(events)["items"]
        assert len(items) == 2 and all(item["stored"] for item in items)
        file = client.get(f"{path}/items/{items[0]['video_id']}/file", headers=hdr(token))
        assert file.status_code == 200 and file.content == b"DATA"
