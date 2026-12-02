"""Admin model-download queue: manifest lookup, worker dispatch, leases, bytes."""
from __future__ import annotations

import json

from sqlalchemy import text

KEY = "separation:UVR-DeNoise.pth"
PAIR = "pretrained:Test Base:32000"


def manifest():
    return {
        KEY: {
            "kind": "separation", "label": "UVR DeNoise", "architecture": "VR",
            "assets": [{"name": "UVR-DeNoise.pth", "urls": ["https://example.invalid/a"],
                        "sha256": "a" * 64}],
        },
        "separation:htdemucs.yaml": {
            "kind": "separation", "label": "Demucs", "architecture": "Demucs",
            "assets": [{"name": "htdemucs.yaml", "urls": ["https://example.invalid/d"]}],
        },
        PAIR: {
            "kind": "pretrained", "label": "Test Base", "sample_rate": 32000,
            "architecture": "HiFi-GAN",
            "assets": [
                {"name": "g.pth", "urls": ["https://example.invalid/g"], "sha256": "b" * 64},
                {"name": "d.pth", "urls": ["https://example.invalid/d"], "sha256": "c" * 64},
            ],
        },
        "pretrained:Odd:44100": {
            "kind": "pretrained", "label": "Odd", "sample_rate": 44100,
            "assets": [
                {"name": "g.pth", "urls": ["https://example.invalid/g"]},
                {"name": "d.pth", "urls": ["https://example.invalid/d"]},
            ],
        },
    }


def use_manifest(env, tmp_path, *, downloads=True):
    path = tmp_path / "model-download-catalog.json"
    path.write_text(json.dumps(manifest()), encoding="utf-8")
    settings = env.settings.with_(tts_model_catalog_path=path)
    env.app.state.tts.s = settings
    env.worker.state.tts.s = settings
    caps = {
        "model_downloads": downloads, "model_catalog_version": 7,
        "separation": [], "voice": [], "pretrained": [], "f0_methods": [], "formats": [],
    }
    r = env.wclient.post("/worker/tts/heartbeat", headers=env.wh,
                         json={"boot_id": "b1", "capabilities": caps})
    assert r.status_code == 200, r.text
    return path


def poll(env, boot="b1", downloads=True):
    caps = {
        "model_downloads": downloads,
        "separation": [], "voice": [], "pretrained": [], "f0_methods": [], "formats": [],
    }
    r = env.wclient.post("/worker/tts/poll", headers=env.wh,
                         json={"boot_id": boot, "capabilities": caps})
    assert r.status_code == 200, r.text
    return r.json()["action"]


def event(env, action_id, boot="b1", **body):
    return env.wclient.post(f"/worker/tts/actions/{action_id}/event", headers=env.wh,
                            json={"boot_id": boot, **body})


def finish(env, action_id, boot="b1", **body):
    return env.wclient.post(f"/worker/tts/actions/{action_id}/finish", headers=env.wh,
                            json={"boot_id": boot, **body})


def test_get_lists_only_display_fields_and_never_urls(tts_env, tmp_path):
    env = tts_env
    use_manifest(env, tmp_path)
    body = env.client.get("/v2/tts/downloads", headers=env.h).json()
    assert body["supported"] is True
    assert body["worker_catalog_version"] == 7
    assert body["items"] == []
    keys = {row["key"]: row for row in body["catalog"]}
    assert keys[KEY]["supported"] is True
    assert keys[PAIR]["supported"] is True
    assert keys["separation:htdemucs.yaml"]["supported"] is False
    assert keys["pretrained:Odd:44100"]["supported"] is False
    rendered = json.dumps(body)
    assert "example.invalid" not in rendered and "urls" not in rendered


def test_post_validates_kind_key_and_support(tts_env, tmp_path):
    env = tts_env
    use_manifest(env, tmp_path)
    assert env.client.post("/v2/tts/downloads", headers=env.h,
                           json={"kind": "separation", "key": "separation:missing.onnx"}
                           ).status_code == 404
    assert env.client.post("/v2/tts/downloads", headers=env.h,
                           json={"kind": "pretrained", "key": KEY}).status_code == 404
    r = env.client.post("/v2/tts/downloads", headers=env.h,
                        json={"kind": "separation", "key": "separation:htdemucs.yaml"})
    assert r.status_code == 422 and r.json()["code"] == "unsupported_model"
    r = env.client.post("/v2/tts/downloads", headers=env.h,
                        json={"kind": "pretrained", "key": "pretrained:Odd:44100"})
    assert r.status_code == 422


def test_older_worker_is_rejected(tts_env, tmp_path):
    env = tts_env
    use_manifest(env, tmp_path, downloads=False)
    r = env.client.post("/v2/tts/downloads", headers=env.h,
                        json={"kind": "separation", "key": KEY})
    assert r.status_code == 409 and r.json()["code"] == "worker_unsupported"


def test_queue_dispatch_bytes_dedupe_and_done(tts_env, tmp_path):
    env = tts_env
    use_manifest(env, tmp_path)
    first = env.client.post("/v2/tts/downloads", headers=env.h,
                            json={"kind": "separation", "key": KEY}).json()
    assert first["status"] == "queued" and first["catalog_key"] == KEY
    again = env.client.post("/v2/tts/downloads", headers=env.h,
                            json={"kind": "separation", "key": KEY}).json()
    assert again["id"] == first["id"]

    with env.app.state.tts.engine.begin() as c:
        assert c.execute(text("SELECT COUNT(*) FROM tts_actions WHERE type='model_download'")
                         ).scalar_one() == 1

    action = poll(env)
    assert action["type"] == "model_download" and action["name"] == KEY
    item = env.client.get("/v2/tts/downloads", headers=env.h).json()["items"][0]
    assert item["status"] == "downloading" and item["attempts"] == 1

    assert event(env, action["id"], status="downloading",
                 downloaded_bytes=40, total_bytes=100).status_code == 200
    item = env.client.get("/v2/tts/downloads", headers=env.h).json()["items"][0]
    assert (item["downloaded_bytes"], item["total_bytes"]) == (40, 100)

    assert event(env, action["id"], status="validating",
                 downloaded_bytes=100, total_bytes=100).status_code == 200
    assert finish(env, action["id"], status="succeeded",
                  downloaded_bytes=100, total_bytes=100).status_code == 200
    item = env.client.get("/v2/tts/downloads", headers=env.h).json()["items"][0]
    assert item["status"] == "done" and item["downloaded_bytes"] == 100

    # Done items are terminal for the queue: asking again returns the same row.
    assert env.client.post("/v2/tts/downloads", headers=env.h,
                           json={"kind": "separation", "key": KEY}).json()["id"] == first["id"]


def test_failure_is_terminal_and_explicit_retry_requeues(tts_env, tmp_path):
    env = tts_env
    use_manifest(env, tmp_path)
    item = env.client.post("/v2/tts/downloads", headers=env.h,
                           json={"kind": "separation", "key": KEY}).json()
    action = poll(env)
    assert finish(env, action["id"], status="failed", error="网络中断").status_code == 200
    item = env.client.get("/v2/tts/downloads", headers=env.h).json()["items"][0]
    assert item["status"] == "error" and "网络中断" in item["error"]

    retried = env.client.post("/v2/tts/downloads", headers=env.h,
                              json={"kind": "separation", "key": KEY}).json()
    assert retried["id"] == item["id"] and retried["status"] == "queued"
    assert retried["downloaded_bytes"] == 0
    action2 = poll(env)
    assert action2["type"] == "model_download" and action2["id"] != action["id"]


def test_lease_expiry_requeues_then_stops_after_max_attempts(tts_env, tmp_path):
    env = tts_env
    use_manifest(env, tmp_path)
    env.client.post("/v2/tts/downloads", headers=env.h,
                    json={"kind": "separation", "key": KEY})

    for attempt in range(1, 6):
        action = poll(env)
        assert action["type"] == "model_download"
        if attempt < 5:
            env.clock.advance(61)
            item = env.client.get("/v2/tts/downloads", headers=env.h).json()["items"][0]
            assert item["status"] == "queued" and item["attempts"] == attempt
        else:
            env.clock.advance(61)
            item = env.client.get("/v2/tts/downloads", headers=env.h).json()["items"][0]
            assert item["status"] == "error"
            assert "停止自动重试" in item["error"]
            break


def test_bytes_must_be_real_and_bounded(tts_env, tmp_path):
    env = tts_env
    use_manifest(env, tmp_path)
    env.client.post("/v2/tts/downloads", headers=env.h,
                    json={"kind": "separation", "key": KEY})
    action = poll(env)
    assert event(env, action["id"], downloaded_bytes=-1).status_code == 422
    assert event(env, action["id"], downloaded_bytes=10, total_bytes=5).status_code == 422
    assert event(env, action["id"], status="done").status_code == 422


def test_download_routes_require_admin_session(tts_env, tmp_path):
    env = tts_env
    use_manifest(env, tmp_path)
    assert env.client.get("/v2/tts/downloads").status_code == 401
    assert env.client.post("/v2/tts/downloads",
                           json={"kind": "separation", "key": KEY}).status_code == 401
