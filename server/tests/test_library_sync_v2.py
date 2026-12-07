"""Release gates for the typed library protocol and the schema v33 upgrade."""
import hashlib

from sqlalchemy import text

from conftest import hdr, make_owner
from getmedia import db
from test_media import _upload, build

CAPABILITY = {"X-GetMedia-Library": "2"}


def make_env(tmp_path, enabled=True):
    env = build(tmp_path, typed_library_enabled=enabled)
    env.app.state.runtime.write(registration_open=True)
    env.token = make_owner(env)
    return env


def create(env, kind="audio", *, legacy=False, platform="local"):
    headers = hdr(env.token) | ({} if legacy else CAPABILITY)
    return env.client.post("/v2/tracks", headers=headers, json={
        "media_type": kind, "platform": platform, "video_id": "case-1",
        "page": 1, "title": kind, "source_url": "",
    })


def test_typed_sources_and_legacy_tombstone_projection(tmp_path):
    env = make_env(tmp_path)
    audio = create(env, legacy=True).json()["track"]
    rejected = create(env, "video", legacy=True)
    assert rejected.status_code == 409 and rejected.json()["code"] == "sync_upgrade_required"
    video = create(env, "video").json()["track"]
    assert audio["id"] != video["id"] and audio["entry_uuid"] != video["entry_uuid"]
    legacy = hdr(env.token)
    modern = legacy | CAPABILITY
    assert env.client.get(f"/v2/tracks/{video['id']}", headers=legacy).status_code == 409
    assert env.client.get("/v2/sync", headers=legacy).json()["items"] == [audio]
    assert len(env.client.get("/v2/sync", headers=modern).json()["items"]) == 2
    assert env.client.delete(f"/v2/tracks/{audio['id']}", headers=legacy).status_code == 200
    held = env.client.get("/v2/sync", headers=legacy).json()["items"]
    assert len(held) == 1 and held[0]["id"] == audio["id"]
    assert not held[0]["deleted"] and held[0]["availability"] == "legacy_tombstone_held"
    actual = env.client.get("/v2/sync", headers=modern).json()["items"]
    assert {t["id"] for t in actual if t["deleted"]} == {audio["id"]}


def test_generation_and_legacy_only_mode(tmp_path):
    env = make_env(tmp_path, enabled=False)
    entry = create(env).json()["track"]
    assert create(env, "video").status_code == 409
    feed = env.client.get("/v2/sync", headers=hdr(env.token) | CAPABILITY,
                          params={"since_seq": entry["updated_seq"], "generation": "restored"})
    assert feed.json()["reset"] and feed.json()["typed_sources"]
    assert feed.json()["items"][0]["id"] == entry["id"]


def test_meta_content_and_storage_revisions(tmp_path):
    env = make_env(tmp_path)
    entry = create(env).json()["track"]
    tid = entry["id"]
    stored = _upload(env, tid, b"original").json()
    assert stored["content_rev"] == 1 and stored["meta_rev"] == entry["meta_rev"]
    rename = env.client.patch(f"/v2/tracks/{tid}", headers=hdr(env.token), json={"title": "new name"}).json()
    assert rename["meta_rev"] == stored["meta_rev"] + 1 and rename["content_rev"] == stored["content_rev"]
    removal = env.client.delete(f"/v2/tracks/{tid}/file", headers=hdr(env.token)).json()
    assert removal["content_rev"] == stored["content_rev"]
    assert removal["availability"] == "removed"
    assert _upload(env, tid, b"original").json()["content_rev"] == stored["content_rev"]
    rev = env.client.get(f"/v2/tracks/{tid}", headers=hdr(env.token)).json()["updated_seq"]
    result = env.client.put(f"/v2/tracks/{tid}/file", headers=hdr(env.token), params={"expected_seq": rev},
                            files={"file": ("replacement.mp3", b"new content", "audio/mpeg")}).json()
    assert result["content_rev"] == stored["content_rev"] + 1
    assert result["meta_rev"] == rename["meta_rev"]


def test_v32_upgrade_preserves_ids_highwater_and_creates_recoverable_snapshot(tmp_path, monkeypatch):
    location, snapshots = tmp_path / "test.db", tmp_path / "snapshots"
    engine = db.make_engine(location)
    all_migrations = db.MIGRATIONS
    with monkeypatch.context() as patch:
        patch.setattr(db, "MIGRATIONS", [migration for migration in all_migrations if migration[0] <= 32])
        assert db.migrate(engine, location, snapshots, now=100) == 32
    with engine.begin() as c:
        c.execute(text("""INSERT INTO users(id,login_name,login_name_norm,password_hash,created_at)
                          VALUES('test','test','test','hash',1)"""))
        c.execute(text("""INSERT INTO tracks(id,user_id,media_type,platform,video_id,
                          sha256,updated_seq,created_at,updated_at)
                          VALUES(7,'test','audio','local','x','digest',11,1,1)"""))
        c.execute(text("UPDATE sqlite_sequence SET seq=123 WHERE name='tracks'"))
    assert db.migrate(engine, location, snapshots, now=200) == all_migrations[-1][0]
    with engine.begin() as c:
        row = c.execute(text("SELECT id,legacy_visible,updated_seq,content_rev,content_sha256 FROM tracks")).one()
        assert tuple(row) == (7, 1, 11, 1, "digest")
        assert c.execute(text("PRAGMA quick_check")).scalar() == "ok"
        assert c.execute(text("PRAGMA foreign_key_check")).all() == []
        assert c.execute(text("SELECT seq FROM sqlite_sequence WHERE name='tracks'")).scalar() == 123
    assert (snapshots / "pre-migrate-v32-200.db").is_file()
    assert db.migrate(engine, location, snapshots, now=201) == all_migrations[-1][0]


def test_legacy_extraction_preserves_source_and_fails_hidden_type(tmp_path):
    env = make_env(tmp_path)
    body = {"input": "https://www.bilibili.com/video/BVtest0001", "storage": "metadata"}
    legacy = hdr(env.token)
    modern = legacy | CAPABILITY

    def run(kind, headers):
        job = env.client.post("/v2/extract", headers=headers, json=body | {"media_type": kind})
        return env.client.get(f"/v2/extraction-jobs/{job.json()['id']}", headers=headers).json()

    first = run("audio", legacy)
    assert first["status"] == "done"
    tid = first["track_id"]
    assert env.client.patch(f"/v2/tracks/{tid}", headers=modern, json={"title": "retitled"}).status_code == 200
    assert run("audio", legacy)["track_id"] == tid
    assert env.client.get(f"/v2/tracks/{tid}", headers=legacy).json()["title"] == "retitled"
    assert run("video", legacy)["error_code"] == "sync_upgrade_required"
    second = run("video", modern)
    assert second["status"] == "done" and second["track_id"] != tid
    assert run("video", legacy)["error_code"] == "sync_upgrade_required"


def test_device_recovery_inventory_is_scoped_to_active_devices(tmp_path):
    from conftest import login

    env = make_env(tmp_path)
    tid = create(env).json()["track"]["id"]
    _upload(env, tid, b"the file")
    other = make_owner(env, name="separate")
    other_tid = env.client.post("/v2/tracks", headers=hdr(other) | CAPABILITY, json={
        "media_type": "audio", "platform": "local", "video_id": "separate",
        "page": 1, "title": "separate",
    }).json()["track"]["id"]
    token = login(env, name="boss", device="Second phone").json()["session"]["token"]
    headers = hdr(token) | CAPABILITY
    digest = hashlib.sha256(b"the file").hexdigest()
    response = env.client.put("/v2/sync/device-files", headers=headers, json={"items": [
        {"track_id": tid, "sha256": digest}, {"track_id": other_tid, "sha256": digest},
    ]})
    assert response.json() == {"reported": 1}
    devices = env.client.get(f"/v2/tracks/{tid}/devices", headers=headers).json()["devices"]
    assert len(devices) == 1 and devices[0]["device"] == "Second phone" and devices[0]["content_matches"]
    assert env.client.get(f"/v2/tracks/{tid}/devices", headers=hdr(other) | CAPABILITY).status_code == 404


def test_restore_history_requires_current_version_and_preserves_identity(tmp_path):
    env = make_env(tmp_path)
    headers = hdr(env.token) | CAPABILITY
    tid = create(env).json()["track"]["id"]
    first = _upload(env, tid, b"old revision").json()
    replaced = env.client.put(f"/v2/tracks/{tid}/file", headers=headers,
                              params={"expected_seq": first["updated_seq"]},
                              files={"file": ("edited.mp3", b"edited revision", "audio/mpeg")}).json()
    history = env.client.get(f"/v2/tracks/{tid}/history", headers=headers).json()["versions"]
    assert len(history) == 1
    path = f"/v2/tracks/{tid}/history/{history[0]['id']}/restore"
    stale = env.client.post(path, headers=headers, params={"expected_seq": first["updated_seq"]})
    assert stale.status_code == 412
    restored = env.client.post(path, headers=headers, params={"expected_seq": replaced["updated_seq"]}).json()
    assert restored["id"] == tid and restored["entry_uuid"] == first["entry_uuid"]
    assert restored["content_rev"] == replaced["content_rev"] + 1
    assert restored["content_sha256"] == first["content_sha256"]
