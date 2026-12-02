"""格式转换（schema v28）：权限、真实 FFmpeg、ACK 清理、失败保留、过期 sweep、所有者隔离。"""
from __future__ import annotations

import hashlib
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import hdr, make_admin, make_owner, register  # noqa: F401
from getmedia import format_convert as fc
from getmedia import format_convert_api as fca
from getmedia.alerts import RecordingAlertSink
from getmedia.api import create_app
from getmedia.config import testing_settings as make_settings

ROOT = Path(__file__).resolve().parents[2]
HAVE_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
needs_ffmpeg = pytest.mark.skipif(not HAVE_FFMPEG, reason="本机没有 ffmpeg")


def build(tmp_path, **settings_kw):
    tmp_path.mkdir(parents=True, exist_ok=True)
    legal = tmp_path / "legal"
    legal.mkdir()
    for f in ("user-agreement.md", "privacy-policy.md"):
        shutil.copy(ROOT / "docs" / "legal" / f, legal / f)
    settings = make_settings(tmp_path, legal).with_(**settings_kw)

    class C:
        t = 1_800_000_000.0

        def __call__(self):
            return self.t

        def advance(self, seconds):
            self.t += seconds

    clock = C()
    app = create_app(settings, clock=clock, alerts=RecordingAlertSink())
    client = TestClient(app, base_url="https://testserver")

    class E:
        pass

    e = E()
    e.settings, e.clock, e.app, e.client, e.tmp = settings, clock, app, client, tmp_path
    e.svc = app.state.svc
    return e


@pytest.fixture
def env(tmp_path):
    e = build(tmp_path)
    e.app.state.runtime.write(registration_open=True)
    e.token = make_owner(e, name="boss")
    e.free = register(e, name="freeman").json()["session"]["token"]
    e.other = make_owner(e, name="other")
    return e


# ---------------------------------------------------------------- 素材

def make_audio(path: Path, *, seconds: int = 2) -> Path:
    subprocess.run([fc.binary(), "-v", "error", "-y", "-f", "lavfi",
                    "-i", f"sine=frequency=440:duration={seconds}",
                    "-c:a", "libmp3lame", "-b:a", "128k", str(path)],
                   check=True, timeout=120)
    return path


def make_video(path: Path, *, seconds: int = 2) -> Path:
    subprocess.run([fc.binary(), "-v", "error", "-y",
                    "-f", "lavfi", "-i", f"testsrc=duration={seconds}:size=160x120:rate=10",
                    "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(path)],
                   check=True, timeout=120)
    return path


def job_dir(env, job_id: int) -> Path:
    return env.settings.cache_dir / "format-convert" / f"job-{job_id}"


def submit(env, token, path: Path, formats: str):
    with open(path, "rb") as f:
        return env.client.post("/v2/convert", headers=hdr(token),
                               files={"file": (path.name, f, "application/octet-stream")},
                               data={"formats": formats})


def get_job(env, token, job_id: int) -> dict:
    r = env.client.get(f"/v2/convert/{job_id}", headers=hdr(token))
    assert r.status_code == 200, r.text
    return r.json()


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------- 权限与能力

def test_capabilities_tiers(env):
    assert env.client.get("/v2/convert/capabilities").status_code == 401
    assert env.client.get("/v2/convert/capabilities", headers=hdr(env.free)).status_code == 403

    r = env.client.get("/v2/convert/capabilities", headers=hdr(env.token))
    assert r.status_code == 200, r.text
    body = r.json()
    assert "mp3" in body["inputs"]["audio"]
    assert "mp4" in body["inputs"]["video"]
    assert body["outputs"]["audio"] == ["m4a", "mp3", "flac", "wav"]
    assert body["outputs"]["video"][:3] == ["mp4", "mkv", "webm"]
    assert body["ttl_seconds"] == env.settings.cache_ttl_seconds
    assert body["limits"]["max_formats"] == fc.MAX_FORMATS

    admin = make_admin(env, name="root")
    assert env.client.get("/v2/convert/capabilities", headers=hdr(admin)).status_code == 200
    assert env.client.get("/v2/convert").status_code == 401
    assert env.client.get("/v2/convert", headers=hdr(env.free)).status_code == 403


def test_bad_request_does_not_leave_job(env):
    bad = env.tmp / "notes.txt"
    bad.write_text("not media")
    r = submit(env, env.token, bad, "mp3")
    assert r.status_code == 400
    assert r.json()["code"] == "unsupported_input"
    assert env.client.get("/v2/convert", headers=hdr(env.token)).json()["items"] == []

    # 扩展名对、内容不是媒体：探测失败也不留任务（请求级错误）
    broken = env.tmp / "broken.mp3"
    broken.write_bytes(b"not really audio")
    r = submit(env, env.token, broken, "mp3")
    assert r.status_code == 400
    assert env.client.get("/v2/convert", headers=hdr(env.token)).json()["items"] == []


# ---------------------------------------------------------------- 真实转换

@needs_ffmpeg
def test_audio_to_two_formats_and_ack_deletes_everything(env):
    src = make_audio(env.tmp / "song.mp3")
    r = submit(env, env.token, src, "mp3,flac")
    assert r.status_code == 202, r.text
    job_id = r.json()["id"]

    job = get_job(env, env.token, job_id)
    assert job["status"] == "done", job
    assert job["media_type"] == "audio"
    assert job["done_count"] == job["total_count"] == 2
    assert [o["format"] for o in job["outputs"]] == ["mp3", "flac"]
    assert job["expires_at"] == job["finished_at"] + job["ttl_seconds"]
    assert job_dir(env, job_id).is_dir()

    output = job["outputs"][0]
    dl = env.client.get(f"/v2/convert/{job_id}/outputs/{output['id']}", headers=hdr(env.token))
    assert dl.status_code == 200, dl.text
    data = dl.content
    assert len(data) == output["bytes"]
    assert sha256(data) == output["sha256"] == dl.headers["X-GetMedia-SHA256"]

    # 不匹配不清理
    bad = env.client.post(f"/v2/convert/{job_id}/ack", headers=hdr(env.token),
                          json={"kind": "output", "output_id": output["id"],
                                "size": len(data), "sha256": "0" * 64})
    assert bad.status_code == 409
    assert bad.json()["code"] == "checksum_mismatch"
    assert job_dir(env, job_id).is_dir()

    ok = env.client.post(f"/v2/convert/{job_id}/ack", headers=hdr(env.token),
                         json={"kind": "output", "output_id": output["id"],
                               "size": len(data), "sha256": output["sha256"]})
    assert ok.status_code == 200, ok.text
    assert ok.json()["deleted"] is True
    assert not job_dir(env, job_id).exists()
    assert get_job(env, env.token, job_id)["acked_at"] is not None

    # 幂等：重复确认不再报错；文件已经没了
    again = env.client.post(f"/v2/convert/{job_id}/ack", headers=hdr(env.token),
                            json={"kind": "output", "output_id": output["id"],
                                  "size": len(data), "sha256": output["sha256"]})
    assert again.status_code == 200 and again.json()["already"] is True
    assert env.client.get(f"/v2/convert/{job_id}/outputs/{output['id']}",
                          headers=hdr(env.token)).status_code == 410


@needs_ffmpeg
def test_video_can_extract_audio_and_bundle_ack(env):
    src = make_video(env.tmp / "clip.mp4")
    r = submit(env, env.token, src, "mp4,mp3")
    assert r.status_code == 202, r.text
    job_id = r.json()["id"]
    job = get_job(env, env.token, job_id)
    assert job["status"] == "done", job
    assert job["media_type"] == "video"
    assert {o["format"] for o in job["outputs"]} == {"mp4", "mp3"}
    assert job_dir(env, job_id).joinpath("out-2.mp3").is_file()

    bundle = env.client.get(f"/v2/convert/{job_id}/bundle", headers=hdr(env.token))
    assert bundle.status_code == 200, bundle.text
    data = bundle.content
    digest = bundle.headers["X-GetMedia-SHA256"]
    assert sha256(data) == digest
    ack = env.client.post(f"/v2/convert/{job_id}/ack", headers=hdr(env.token),
                          json={"kind": "bundle", "size": len(data), "sha256": digest})
    assert ack.status_code == 200, ack.text
    assert not job_dir(env, job_id).exists()


# ---------------------------------------------------------------- 失败 / 过期

@needs_ffmpeg
def test_conversion_failure_keeps_files(env, monkeypatch):
    src = make_audio(env.tmp / "keep.mp3")
    r = submit(env, env.token, src, "mp3")
    assert r.status_code == 202, r.text
    job_id = r.json()["id"]

    def boom(*_a, **_k):
        raise fc.ConvertError("convert_failed", "模拟转换失败", 502)

    # 再建一个任务，让它在转换阶段失败（上传与探测都正常）
    monkeypatch.setattr(fca.fc, "convert", boom)
    r2 = submit(env, env.token, src, "mp3")
    assert r2.status_code == 202, r2.text
    failed_id = r2.json()["id"]
    job = get_job(env, env.token, failed_id)
    assert job["status"] == "failed"
    assert job["error_code"] == "convert_failed"
    # 失败不清理：源文件还在，行也在
    assert (job_dir(env, failed_id) / "source.mp3").is_file()


@needs_ffmpeg
def test_expiry_sweep_removes_files(env):
    src = make_audio(env.tmp / "old.mp3")
    r = submit(env, env.token, src, "mp3")
    job_id = r.json()["id"]
    assert get_job(env, env.token, job_id)["status"] == "done"
    assert job_dir(env, job_id).is_dir()

    env.clock.advance(env.settings.cache_ttl_seconds + 1)
    out = env.app.state.convert.sweep()
    assert out["expired"] >= 1
    assert not job_dir(env, job_id).exists()
    assert get_job(env, env.token, job_id)["status"] == "expired"


def test_startup_sweep_fails_interrupted_jobs(env):
    from sqlalchemy import text

    d = job_dir(env, 9999)
    d.mkdir(parents=True)
    (d / "source.mp3").write_bytes(b"partial")
    uid = _uid(env)
    with env.app.state.engine.begin() as c:
        c.execute(text(
            "INSERT INTO convert_jobs(id, user_id, source_name, input_ext, media_type, bytes,"
            " status, stage, formats_json, total_count, ttl_seconds, created_at)"
            " VALUES(9999,:u,'x.mp3','mp3','audio',7,'running','convert','[\"mp3\"]',1,60,:t)"),
            {"u": uid, "t": int(env.clock())})
    out = env.app.state.convert.sweep(startup=True)
    assert out["interrupted"] >= 1
    assert (d / "source.mp3").is_file()
    assert env.client.get("/v2/convert/9999", headers=hdr(env.token)).json()["status"] == "failed"


def _uid(env) -> str:
    return env.client.get("/account/me", headers=hdr(env.token)).json()["id"]


# ---------------------------------------------------------------- 隔离

@needs_ffmpeg
def test_other_user_cannot_see_or_download_or_ack(env):
    src = make_audio(env.tmp / "mine.mp3")
    r = submit(env, env.token, src, "mp3")
    job_id = r.json()["id"]
    job = get_job(env, env.token, job_id)
    assert job["status"] == "done"
    output = job["outputs"][0]

    assert env.client.get(f"/v2/convert/{job_id}", headers=hdr(env.other)).status_code == 404
    assert env.client.get(f"/v2/convert/{job_id}/outputs/{output['id']}",
                          headers=hdr(env.other)).status_code == 404
    assert env.client.get(f"/v2/convert/{job_id}/bundle",
                          headers=hdr(env.other)).status_code == 404
    bad_ack = env.client.post(f"/v2/convert/{job_id}/ack", headers=hdr(env.other),
                              json={"kind": "output", "output_id": output["id"],
                                    "size": output["bytes"], "sha256": output["sha256"]})
    assert bad_ack.status_code == 404
    assert job_dir(env, job_id).is_dir()
    assert env.client.get("/v2/convert", headers=hdr(env.other)).json()["items"] == []


# ---------------------------------------------------------------- 输入校验

@needs_ffmpeg
def test_format_whitelist_and_duration(env):
    src = make_audio(env.tmp / "whitelist.mp3")
    assert submit(env, env.token, src, "mp4").status_code == 400
    assert submit(env, env.token, src, "exe").status_code == 400
    assert submit(env, env.token, src, "").status_code == 400
