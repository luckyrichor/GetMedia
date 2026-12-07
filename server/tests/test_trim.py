"""网页端裁剪（schema v25）：段校验、任务流转、另存 / 覆盖、元数据源、权限。

两类用例分开：``normalize_segments`` 是纯函数，任何时候都能跑；真正调 ffmpeg 的
用例统一挂 ``needs_ffmpeg``——没装 ffmpeg 的机器跳过，而不是伪装成通过。
"""
from __future__ import annotations

import shutil
import subprocess
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import hdr, login, make_owner, register  # noqa: F401
from getmedia import trim as ff
from getmedia.alerts import RecordingAlertSink
from getmedia.api import COOKIE_NAME, create_app
from getmedia.config import testing_settings as make_settings
from getmedia.extractor import FakeResolver

ROOT = Path(__file__).resolve().parents[2]
HAVE_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
needs_ffmpeg = pytest.mark.skipif(not HAVE_FFMPEG, reason="本机没有 ffmpeg")


def build(tmp_path, *, resolver=None, **settings_kw):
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

        def advance(self, s):
            self.t += s

    clock = C()
    app = create_app(settings, clock=clock, alerts=RecordingAlertSink(),
                     media_resolver=resolver or FakeResolver())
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
    return e


# ---------------------------------------------------------------- 素材

def make_video(path: Path, *, seconds: int = 3, gop: int = 10) -> Path:
    """``gop=10`` = 每 1 秒一个关键帧（10 fps）：快速模式只能在关键帧上起切，
    夹具里给足关键帧，切点才可预期；测"关键帧稀疏"的用例传 ``gop=250``。"""
    subprocess.run([ff.binary(), "-v", "error", "-y",
                    "-f", "lavfi", "-i", f"testsrc=duration={seconds}:size=160x120:rate=10",
                    "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", str(gop),
                    "-c:a", "aac", "-shortest", str(path)], check=True, timeout=120)
    return path


def make_audio(path: Path, *, seconds: int = 3) -> Path:
    subprocess.run([ff.binary(), "-v", "error", "-y",
                    "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
                    "-c:a", "aac", str(path)], check=True, timeout=120)
    return path


@pytest.fixture
def video(tmp_path):
    return make_video(tmp_path / "src.mp4")


@pytest.fixture
def audio(tmp_path):
    return make_audio(tmp_path / "src.m4a")


class FileResolver(FakeResolver):
    """把 ``payload`` 换成一段**真的**媒体字节：元数据条目走"现取原件"这条路时，
    ffmpeg 要能真的读出来，假字节会在这一步炸掉。"""

    def __init__(self, path: Path):
        super().__init__()
        self.payload = path.read_bytes()


def _track_file(env, track_id: int) -> Path:
    """查库拿条目在服务器上的真实路径（MediaStore 没挂在 app.state 上，
    测试里不想为了断言一个时长再包一层接口）。"""
    from sqlalchemy import text

    uid = _uid(env)
    with env.app.state.engine.begin() as c:
        row = c.execute(text("SELECT storage, media_path FROM tracks WHERE id=:i AND user_id=:u"),
                        {"i": track_id, "u": uid}).first()
    base = env.settings.media_dir if row[0] == "archive" else env.settings.cache_dir
    return Path(base) / row[1]


def upload_track(env, path: Path, *, media_type: str, title: str = "原始标题",
                 duration: float | None = 3.0) -> int:
    r = env.client.post("/v2/tracks", headers=hdr(env.token), json={
        "media_type": media_type, "platform": "local", "video_id": f"local-{uuid.uuid4().hex}",
        "page": 1, "title": title, "duration_sec": duration})
    assert r.status_code == 200, r.text
    tid = r.json()["track"]["id"]
    with open(path, "rb") as f:
        up = env.client.post(f"/v2/tracks/{tid}/file", headers=hdr(env.token),
                             files={"file": (path.name, f, "application/octet-stream")})
    assert up.status_code == 200, up.text
    assert up.json()["has_file"] is True
    return tid


def submit(env, body: dict):
    return env.client.post("/v2/trim", headers=hdr(env.token), json=body)


def wait(env, job_id: int) -> dict:
    """TestClient 会在响应返回前把 BackgroundTasks 跑完，所以这里通常第一次就拿到终态。"""
    return env.client.get(f"/v2/trim/{job_id}", headers=hdr(env.token)).json()


# ---------------------------------------------------------------- 段校验（纯函数）

def test_segments_merge_overlap():
    assert ff.normalize_segments([[0, 1000], [900, 2000]]) == [(0, 2000)]
    assert ff.normalize_segments([[2000, 3000], [0, 1000]]) == [(0, 1000), (2000, 3000)]


def test_segments_reject_bad():
    for bad in ([], [[1]], [[1000, 1000]], [[-5, 1000]], "x", [[0, 100]]):
        with pytest.raises(ff.TrimError):
            ff.normalize_segments(bad)


def test_segments_clamped_to_duration():
    # 超长的段被裁到文件末尾；裁完不足 200 ms 的直接丢掉
    assert ff.normalize_segments([[0, 5000]], 3000) == [(0, 3000)]
    with pytest.raises(ff.TrimError):
        ff.normalize_segments([[2900, 5000]], 3000)


def test_segments_limit():
    raw = [[i * 1000, i * 1000 + 500] for i in range(ff.MAX_SEGMENTS + 1)]
    with pytest.raises(ff.TrimError):
        ff.normalize_segments(raw)


def test_snap_to_keyframes():
    keys = [0.0, 1.0, 2.0, 3.0]
    # 起点退到前一个关键帧、最后一段的终点推到后一个关键帧
    assert ff.snap_to_keyframes([(400, 1400)], keys, duration_ms=4000) == [(0, 2000)]
    assert ff.snap_to_keyframes([(0, 1000)], keys, duration_ms=4000) == [(0, 1000)]
    # 尾巴超出最后一个关键帧：收到文件时长
    assert ff.snap_to_keyframes([(2500, 3900)], keys, duration_ms=4000) == [(2000, 4000)]
    # 两段之间的间隔里有 2.0 这个关键帧：中间段的终点收到前一个关键帧，间隔照样剪得掉
    assert ff.snap_to_keyframes([(0, 2500), (3500, 4000)], keys, duration_ms=4000) == [
        (0, 2000), (3000, 4000)]
    # 间隔比关键帧间隔还短（1.0 与 2.0 之间没有关键帧）：两段会贴上 → 空列表 = 切不了
    assert ff.snap_to_keyframes([(1000, 1400), (1600, 2000)], keys, duration_ms=4000) == []
    # 某一段吸附后不足 200 ms：同样切不了
    assert ff.snap_to_keyframes([(100, 400), (3000, 4000)], keys, duration_ms=4000) == []
    # 没有关键帧信息就原样返回（调用方会退回输出侧 seek）
    assert ff.snap_to_keyframes([(400, 1400)], []) == [(400, 1400)]


# ---------------------------------------------------------------- 权限

def test_free_account_cannot_trim(env):
    r = register(env, name="freebie")
    token = r.json()["session"]["token"]
    resp = env.client.post("/v2/trim", headers=hdr(token),
                           json={"source": {"kind": "track", "track_id": 1},
                                 "segments": [[0, 1000]]})
    assert resp.status_code == 403, resp.text


# ---------------------------------------------------------------- 另存

@needs_ffmpeg
def test_copy_trim_creates_local_track(env, video):
    tid = upload_track(env, video, media_type="video")
    r = submit(env, {"source": {"kind": "track", "track_id": tid},
                     "segments": [[1000, 2000]], "mode": "copy", "title": "剪过的"})
    assert r.status_code == 202, r.text
    job = wait(env, r.json()["id"])
    assert job["status"] == "done", job
    assert job["duration_sec"] == pytest.approx(1.0, abs=0.2)
    new_id = job["result_track_id"]
    assert new_id and new_id != tid

    track = env.client.get(f"/v2/tracks/{new_id}", headers=hdr(env.token)).json()
    assert track["platform"] == "local"
    assert track["title"] == "剪过的"
    assert track["storage"] == "archive"
    assert track["has_file"] is True
    assert track["duration_sec"] == pytest.approx(1.0, abs=0.2)
    # 原条目不动
    origin = env.client.get(f"/v2/tracks/{tid}", headers=hdr(env.token)).json()
    assert origin["bytes"] > 0 and origin["title"] == "原始标题"


@needs_ffmpeg
def test_multi_segment_copy_concatenates(env, video):
    tid = upload_track(env, video, media_type="video")
    r = submit(env, {"source": {"kind": "track", "track_id": tid},
                     "segments": [[0, 1000], [2000, 3000]]})
    job = wait(env, r.json()["id"])
    assert job["status"] == "done", job
    assert job["duration_sec"] == pytest.approx(2.0, abs=0.25)
    # 两段各 1 秒，拼出来也必须是 2 秒左右——吸附之后不能翻倍（曾经因为输入侧 -ss 被
    # ffmpeg 拉回前一个关键帧，4 秒的请求切出过 10 秒，而接口还报 4 秒）
    found = _track_file(env, job["result_track_id"])
    actual = ff.probe_duration(found)
    assert actual == pytest.approx(2.0, abs=0.35), actual


@needs_ffmpeg
def test_copy_trim_snaps_to_keyframes(env, video):
    """切点不落在关键帧上：起点退到前一个、终点推到后一个，返回的时长是吸附后的真实值。"""
    tid = upload_track(env, video, media_type="video")
    r = submit(env, {"source": {"kind": "track", "track_id": tid},
                     "segments": [[400, 1400]]})
    job = wait(env, r.json()["id"])
    assert job["status"] == "done", job
    # 关键帧在 0/1/2/3 秒：400 ms 退到 0，1400 ms 推到 2000 ms。
    # 容差 0.35 是因为 -c copy 的产物还要算上 B 帧重排的零点几秒（10 fps 下 2 帧 = 0.2 秒）。
    assert job["duration_sec"] == pytest.approx(2.0, abs=0.35)


@needs_ffmpeg
def test_gap_shorter_than_keyframe_interval_asks_for_precise(env, video):
    """两段之间的间隔比关键帧间隔还短：吸附后两段会并成一段，等于没剪掉——
    这时候必须报错让用户勾「精确」，不能默默返回一个"间隔还在"的文件。"""
    tid = upload_track(env, video, media_type="video")
    r = submit(env, {"source": {"kind": "track", "track_id": tid},
                     "segments": [[1000, 2000], [2200, 3000]]})
    job = wait(env, r.json()["id"])
    assert job["status"] == "failed", job
    assert job["error_code"] == "need_precise"
    ok = submit(env, {"source": {"kind": "track", "track_id": tid},
                      "segments": [[1000, 2000], [2200, 3000]], "precise": True})
    done = wait(env, ok.json()["id"])
    assert done["status"] == "done", done
    # 精确模式是逐段重编码，间隔真的剪掉了：两段各 1 秒、去掉 0.2 秒的间隔
    assert done["duration_sec"] == pytest.approx(1.8, abs=0.25)


@needs_ffmpeg
def test_gap_wider_than_keyframe_interval_is_really_cut(env, tmp_path):
    """间隔里有关键帧时，快速模式真的能把它剪掉：中间段的终点收到前一个关键帧，
    最后一段照常往后推，两段之间留下真正的间隔。"""
    src = make_video(tmp_path / "gop2.mp4", seconds=6, gop=20)   # 关键帧 0 / 2 / 4 秒
    tid = upload_track(env, src, media_type="video", duration=6.0)
    r = submit(env, {"source": {"kind": "track", "track_id": tid},
                     "segments": [[0, 2500], [4500, 5000]]})
    job = wait(env, r.json()["id"])
    assert job["status"] == "done", job
    # 吸附成 (0,2000) + (4000,6000)：去掉的 2–4 秒是真的没了，不是并成一段
    assert job["duration_sec"] == pytest.approx(4.0, abs=0.4)
    assert ff.probe_duration(_track_file(env, job["result_track_id"])) == pytest.approx(4.0, abs=0.5)


@needs_ffmpeg
def test_sparse_keyframes_ask_for_precise(env, tmp_path):
    """整个文件只有开头一个关键帧：快速模式根本切不动，要明说要勾「精确到帧」。"""
    src = make_video(tmp_path / "sparse.mp4", gop=250)
    tid = upload_track(env, src, media_type="video")
    r = submit(env, {"source": {"kind": "track", "track_id": tid},
                     "segments": [[500, 1500]]})
    job = wait(env, r.json()["id"])
    assert job["status"] == "failed", job
    assert job["error_code"] == "need_precise"
    # 勾上精确就能剪
    ok = submit(env, {"source": {"kind": "track", "track_id": tid},
                      "segments": [[500, 1500]], "precise": True})
    assert wait(env, ok.json()["id"])["status"] == "done"


@needs_ffmpeg
def test_audio_trim_outputs_m4a(env, audio):
    tid = upload_track(env, audio, media_type="audio")
    r = submit(env, {"source": {"kind": "track", "track_id": tid},
                     "segments": [[0, 1200]], "title": "音频片段"})
    job = wait(env, r.json()["id"])
    assert job["status"] == "done", job
    track = env.client.get(f"/v2/tracks/{job['result_track_id']}", headers=hdr(env.token)).json()
    assert track["media_type"] == "audio"
    assert track["has_file"] is True
    assert job["bytes"] > 0


@needs_ffmpeg
def test_precise_video_trim(env, video):
    tid = upload_track(env, video, media_type="video")
    r = submit(env, {"source": {"kind": "track", "track_id": tid},
                     "segments": [[700, 1300]], "precise": True})
    job = wait(env, r.json()["id"])
    assert job["status"] == "done", job
    assert job["duration_sec"] == pytest.approx(0.6, abs=0.2)


# ---------------------------------------------------------------- 多格式

@needs_ffmpeg
def test_copy_with_two_formats_makes_one_entry_each(env, video):
    """视频勾 mp4 + mp3：两个文件、两条条目，视频那条拿原名，音频那条带后缀。"""
    tid = upload_track(env, video, media_type="video")
    r = submit(env, {"source": {"kind": "track", "track_id": tid},
                     "segments": [[0, 2000]], "mode": "copy", "title": "剪过的",
                     "formats": ["mp4", "mp3"]})
    assert r.status_code == 202, r.text
    job = wait(env, r.json()["id"])
    assert job["status"] == "done", job
    assert [x["format"] for x in job["results"]] == ["mp4", "mp3"]
    assert [x["media_type"] for x in job["results"]] == ["video", "audio"]
    assert job["result_track_id"] == job["results"][0]["track_id"]
    assert job["bytes"] == sum(x["bytes"] for x in job["results"])

    got = []
    for res in job["results"]:
        t = env.client.get(f"/v2/tracks/{res['track_id']}", headers=hdr(env.token)).json()
        got.append((t["title"], t["media_type"], t["storage"]))
    assert got == [("剪过的", "video", "archive"), ("剪过的（mp3）", "audio", "archive")]


@needs_ffmpeg
def test_copy_default_format_keeps_source_container(env, audio):
    """不传 formats：沿用切出来的容器，只有一条条目。"""
    tid = upload_track(env, audio, media_type="audio")
    r = submit(env, {"source": {"kind": "track", "track_id": tid}, "segments": [[0, 1000]]})
    job = wait(env, r.json()["id"])
    assert job["status"] == "done", job
    assert len(job["results"]) == 1
    assert job["results"][0]["format"] == "source"
    assert job["results"][0]["media_type"] == "audio"


@needs_ffmpeg
def test_overwrite_writes_same_type_back_and_copies_the_rest(env, video):
    """覆盖 + mp4/mp3：mp4 写回原条目，mp3 另存成一条音频条目。"""
    tid = upload_track(env, video, media_type="video")
    r = submit(env, {"source": {"kind": "track", "track_id": tid},
                     "segments": [[0, 2000]], "mode": "overwrite", "title": "改过的",
                     "formats": ["mp4", "mp3"]})
    job = wait(env, r.json()["id"])
    assert job["status"] == "done", job
    assert job["result_track_id"] == tid

    origin = env.client.get(f"/v2/tracks/{tid}", headers=hdr(env.token)).json()
    assert origin["title"] == "改过的" and origin["media_type"] == "video"
    assert origin["duration_sec"] == pytest.approx(2.0, abs=0.25)

    extra = [x for x in job["results"] if x["format"] == "mp3"]
    assert len(extra) == 1 and extra[0]["track_id"] not in (None, tid)
    copy = env.client.get(f"/v2/tracks/{extra[0]['track_id']}", headers=hdr(env.token)).json()
    assert copy["media_type"] == "audio" and copy["title"] == "改过的（mp3）"


@needs_ffmpeg
def test_overwrite_video_with_other_containers_writes_back_the_first(env, video):
    """视频条目覆盖，勾 mkv + mp3 + wav（都没勾原容器 mp4）：mkv 写回原条目，
    两条音频另存成新条目。原条目 id 不变、背后文件换成 .mkv，旧的 mp4 被删。"""
    tid = upload_track(env, video, media_type="video")
    before = sorted(p.name for p in (Path(env.settings.media_dir)).glob(f"{tid}-*"))
    assert len(before) == 1 and before[0].endswith(".mp4")

    r = submit(env, {"source": {"kind": "track", "track_id": tid},
                     "segments": [[0, 2000]], "mode": "overwrite", "title": "改过的",
                     "formats": ["mkv", "mp3", "wav"]})
    job = wait(env, r.json()["id"])
    assert job["status"] == "done", job
    assert job["result_track_id"] == tid

    # 原条目：id / 类型 / 名称不变，文件换成 mkv，旧的 mp4 没了
    origin = env.client.get(f"/v2/tracks/{tid}", headers=hdr(env.token)).json()
    assert origin["media_type"] == "video" and origin["title"] == "改过的"
    after = sorted(p.name for p in (Path(env.settings.media_dir)).glob(f"{tid}-*"))
    assert len(after) == 1 and after[0].endswith(".mkv"), after

    # 两条音频另存成独立条目，名字带后缀
    assert [x["format"] for x in job["results"]] == ["mkv", "mp3", "wav"]
    assert job["results"][0]["track_id"] == tid
    for item, suffix, mtype in ((job["results"][1], "mp3", "audio"),
                                (job["results"][2], "wav", "audio")):
        assert item["track_id"] not in (None, tid)
        copy = env.client.get(f"/v2/tracks/{item['track_id']}", headers=hdr(env.token)).json()
        assert copy["media_type"] == mtype and copy["title"] == f"改过的（{suffix}）"


@needs_ffmpeg
def test_overwrite_prefers_the_source_container(env, video):
    """覆盖优先写回和源文件同容器的那份：源是 mkv、勾了 mp4 + mkv，
    写回的是 mkv（覆盖不该顺手把条目换成别的容器），mp4 另存成一条新条目。"""
    mkv = video.with_suffix(".mkv")
    subprocess.run([ff.binary(), "-v", "error", "-y", "-i", str(video), "-c", "copy", str(mkv)],
                   check=True, timeout=120)
    tid = upload_track(env, mkv, media_type="video")

    r = submit(env, {"source": {"kind": "track", "track_id": tid},
                     "segments": [[0, 1000]], "mode": "overwrite", "title": "改过的",
                     "formats": ["mp4", "mkv"]})
    job = wait(env, r.json()["id"])
    assert job["status"] == "done", job
    assert job["result_track_id"] == tid
    # mkv 是写回原条目的那份，排最前
    assert [x["format"] for x in job["results"]] == ["mkv", "mp4"]

    after = sorted(p.name for p in Path(env.settings.media_dir).glob(f"{tid}-*"))
    assert len(after) == 1 and after[0].endswith(".mkv"), after

    extra = job["results"][1]
    assert extra["track_id"] not in (None, tid)
    copy = env.client.get(f"/v2/tracks/{extra['track_id']}", headers=hdr(env.token)).json()
    assert copy["title"] == "改过的（mp4）" and copy["media_type"] == "video"


@needs_ffmpeg
def test_overwrite_with_two_video_containers_only_the_first_is_written_back(env, video):
    """视频条目覆盖，勾两个视频容器（mkv + webm）：**只有排最前那份**写回原条目，
    另一个视频格式也另存成新条目——一条曲库条目背后只有一个文件。"""
    tid = upload_track(env, video, media_type="video")
    r = submit(env, {"source": {"kind": "track", "track_id": tid},
                     "segments": [[0, 1000]], "mode": "overwrite", "title": "改过的",
                     "formats": ["mkv", "webm"]})
    job = wait(env, r.json()["id"])
    assert job["status"] == "done", job
    assert [x["format"] for x in job["results"]] == ["mkv", "webm"]
    assert job["results"][0]["track_id"] == tid

    extra = job["results"][1]
    assert extra["track_id"] not in (None, tid) and extra["media_type"] == "video"
    copy = env.client.get(f"/v2/tracks/{extra['track_id']}", headers=hdr(env.token)).json()
    assert copy["media_type"] == "video" and copy["title"] == "改过的（webm）"


@needs_ffmpeg
def test_overwrite_without_matching_format_is_rejected(env, video):
    """视频条目只勾 mp3：没有能写回原条目的产物，提交时就 409。"""
    tid = upload_track(env, video, media_type="video")
    r = submit(env, {"source": {"kind": "track", "track_id": tid},
                     "segments": [[0, 1000]], "mode": "overwrite", "formats": ["mp3"]})
    assert r.status_code == 409
    assert r.json()["code"] == "no_matching_format"


@needs_ffmpeg
def test_format_not_allowed_for_audio(env, audio):
    """音频剪辑不给视频容器。"""
    tid = upload_track(env, audio, media_type="audio")
    r = submit(env, {"source": {"kind": "track", "track_id": tid},
                     "segments": [[0, 1000]], "formats": ["mp4"]})
    assert r.status_code == 400
    assert r.json()["code"] == "bad_format"


@needs_ffmpeg
def test_waveform_reports_source_format(env, audio):
    """前端拿这个值当"默认输出格式"（和原文件一样）。"""
    tid = upload_track(env, audio, media_type="audio")
    data = env.client.get(f"/v2/trim/waveform?track_id={tid}", headers=hdr(env.token)).json()
    assert data["format"] == "m4a"


# ---------------------------------------------------------------- 覆盖

@needs_ffmpeg
def test_overwrite_replaces_file_and_keeps_id(env, video):
    tid = upload_track(env, video, media_type="video")
    before = env.client.get(f"/v2/tracks/{tid}", headers=hdr(env.token)).json()
    r = submit(env, {"source": {"kind": "track", "track_id": tid},
                     "segments": [[0, 1000]], "mode": "overwrite", "title": "改名了"})
    job = wait(env, r.json()["id"])
    assert job["status"] == "done", job
    assert job["result_track_id"] == tid

    after = env.client.get(f"/v2/tracks/{tid}", headers=hdr(env.token)).json()
    assert after["title"] == "改名了"
    assert after["has_file"] is True
    assert after["bytes"] != before["bytes"]
    assert after["duration_sec"] == pytest.approx(1.0, abs=0.35)


@needs_ffmpeg
def test_metadata_only_track_can_archive_a_copy_or_overwrite(env, video, tmp_path):
    """从可解析来源剪辑后，另存和覆盖都归档。"""
    resolver = FileResolver(video)
    e = build(tmp_path / "meta", resolver=resolver)
    e.app.state.runtime.write(registration_open=True)
    e.token = make_owner(e, name="boss")

    r = e.client.post("/v2/tracks", headers=hdr(e.token), json={
        "media_type": "video", "platform": "bilibili", "video_id": "BVmeta1", "page": 1,
        "title": "只有元数据", "duration_sec": 3.0,
        "source_url": "https://www.bilibili.com/video/BVmeta1"})
    tid = r.json()["track"]["id"]

    ok = submit(e, {"source": {"kind": "track", "track_id": tid}, "segments": [[0, 1000]]})
    assert ok.status_code == 202, ok.text
    job = wait(e, ok.json()["id"])
    assert job["status"] == "done", job
    assert job["result_track_id"] and job["result_track_id"] != tid
    copied = e.client.get(f"/v2/tracks/{job['result_track_id']}", headers=hdr(e.token)).json()
    assert copied["storage"] == "archive"
    overwrite = submit(e, {"source": {"kind": "track", "track_id": tid},
                           "segments": [[0, 1000]], "mode": "overwrite"})
    assert overwrite.status_code == 202, overwrite.text
    applied = wait(e, overwrite.json()["id"])
    assert applied["status"] == "done" and applied["result_track_id"] == tid
    current = e.client.get(f"/v2/tracks/{tid}", headers=hdr(e.token)).json()
    assert current["storage"] == "archive" and current["content_rev"] == 1
    # 临时文件用完就删：cache 池子里不该留下这次取回的原件
    leftovers = list(Path(e.settings.cache_dir).glob("trim-tmp/*")) if Path(e.settings.cache_dir).exists() else []
    assert leftovers == []


# ---------------------------------------------------------------- 时间轴派生数据

@needs_ffmpeg
def test_waveform_endpoint(env, audio):
    tid = upload_track(env, audio, media_type="audio")
    r = env.client.get(f"/v2/trim/waveform?track_id={tid}&buckets=128", headers=hdr(env.token))
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["available"] is True
    assert len(data["buckets"]) == 128
    assert max(data["buckets"]) == 1000          # 归一化到 0–1000
    # 第二次走缓存
    again = env.client.get(f"/v2/trim/waveform?track_id={tid}&buckets=128", headers=hdr(env.token)).json()
    assert again["cached"] is True


@needs_ffmpeg
def test_thumbs_endpoint(env, video):
    tid = upload_track(env, video, media_type="video")
    r = env.client.get(f"/v2/trim/thumbs?track_id={tid}&count=8", headers=hdr(env.token))
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "image/jpeg"
    assert len(r.content) > 500


def test_thumbs_refuses_audio(env, audio):
    tid = upload_track(env, audio, media_type="audio")
    r = env.client.get(f"/v2/trim/thumbs?track_id={tid}", headers=hdr(env.token))
    assert r.status_code == 409
    assert r.json()["code"] == "no_file"


def test_waveform_without_file_is_available_false(env):
    r = env.client.post("/v2/tracks", headers=hdr(env.token), json={
        "media_type": "audio", "platform": "bilibili", "video_id": "BVnofile", "page": 1,
        "title": "没有文件", "duration_sec": 10.0})
    tid = r.json()["track"]["id"]
    data = env.client.get(f"/v2/trim/waveform?track_id={tid}", headers=hdr(env.token)).json()
    assert data == {"available": False, "buckets": [], "duration_sec": 10.0,
                    "cached": False, "format": None}


# ---------------------------------------------------------------- 批量条目

def _seed_creator_item(env, path: Path, *, media_type: str = "video") -> tuple[int, str]:
    """直接插行：建任务要走平台扫描（联网），裁剪只需要"库里有一条带文件的作品"。"""
    from sqlalchemy import text

    video_id = "BVtrim1"
    uid = _uid(env)          # 事务外取：事务里发 HTTP 请求会另开连接，SQLite 立刻 locked
    with env.app.state.engine.begin() as c:
        c.execute(text(
            "INSERT INTO creator_jobs(user_id, platform, creator_id, creator_name, source_url,"
            " mode, storage, media_type, status, cursor_json, created_at, updated_at)"
            " VALUES(:u,'bilibili','1','测试博主','','latest_n','archive',:mt,'done','{}',1,1)"),
            {"u": uid, "mt": media_type})
        job_id = int(c.execute(text("SELECT last_insert_rowid()")).scalar_one())
        c.execute(text(
            "INSERT INTO creator_items(job_id, platform, video_id, page, title, duration_sec,"
            " source_url, download_state, media_path, files_json, bytes, stored_at, updated_at)"
            " VALUES(:j,'bilibili',:v,1,'批量里的这条',3.0,'','done',:p,:f,:b,1,1)"),
            {"j": job_id, "v": video_id, "p": path.name,
             "f": f'{{"source": {{"path": "{path.name}", "bytes": {path.stat().st_size}}}}}',
             "b": path.stat().st_size})
    return job_id, video_id


def _uid(env) -> str:
    return env.client.get("/account/me", headers=hdr(env.token)).json()["id"]


@needs_ffmpeg
def test_creator_item_trim(env, video):
    archive = Path(env.settings.media_dir)
    archive.mkdir(parents=True, exist_ok=True)
    dest = archive / f"c1-BVtrim1-{uuid.uuid4().hex[:6]}.mp4"
    shutil.copy(video, dest)
    job_id, video_id = _seed_creator_item(env, dest)

    r = submit(env, {"source": {"kind": "creator", "job_id": job_id, "video_id": video_id},
                     "segments": [[0, 1000]]})
    assert r.status_code == 202, r.text
    job = wait(env, r.json()["id"])
    assert job["status"] == "done", job
    assert job["result_track_id"]


@needs_ffmpeg
def test_creator_item_overwrite(env, video):
    archive = Path(env.settings.media_dir)
    archive.mkdir(parents=True, exist_ok=True)
    dest = archive / f"c1-BVtrim1-{uuid.uuid4().hex[:6]}.mp4"
    shutil.copy(video, dest)
    job_id, video_id = _seed_creator_item(env, dest)
    before = env.client.get(f"/v2/creators/jobs/{job_id}/items?limit=5",
                            headers=hdr(env.token)).json()["items"][0]

    r = submit(env, {"source": {"kind": "creator", "job_id": job_id, "video_id": video_id},
                     "segments": [[0, 1000]], "mode": "overwrite"})
    job = wait(env, r.json()["id"])
    assert job["status"] == "done", job

    after = env.client.get(f"/v2/creators/jobs/{job_id}/items?limit=5",
                           headers=hdr(env.token)).json()["items"][0]
    assert after["files"]["source"]["path"] != before["files"]["source"]["path"]
    assert not dest.exists()                      # 旧文件删掉了
    assert (archive / after["files"]["source"]["path"]).is_file()


# ---------------------------------------------------------------- 归属与校验

def test_other_users_job_is_404(env, video):
    tid = upload_track(env, video, media_type="video")
    r = submit(env, {"source": {"kind": "track", "track_id": tid}, "segments": [[0, 1000]]})
    job_id = r.json()["id"]
    other = register(env, name="other")
    token = other.json()["session"]["token"]
    from sqlalchemy import text
    with env.app.state.engine.begin() as c:
        c.execute(text("UPDATE users SET tier='full' WHERE login_name='other'"))
    assert env.client.get(f"/v2/trim/{job_id}", headers=hdr(token)).status_code == 404


def test_bad_segments_rejected_at_submit(env, video):
    tid = upload_track(env, video, media_type="video")
    r = submit(env, {"source": {"kind": "track", "track_id": tid}, "segments": [[1000, 1000]]})
    assert r.status_code == 400
    assert r.json()["code"] == "bad_segments"


@needs_ffmpeg
def test_track_trim_rejects_a_write_during_encoding_and_keeps_old_file(env, video, monkeypatch):
    tid = upload_track(env, video, media_type="video")
    path = f"/v2/tracks/{tid}"
    headers = hdr(env.token)
    seq = env.client.get(path, headers=headers).json()["updated_seq"]
    original = env.client.get(f"/v2/media/{tid}", headers=headers).content
    concurrent_login = login(env, name="boss", channel="web")
    assert concurrent_login.status_code == 200, concurrent_login.text
    browser_token = concurrent_login.cookies[COOKIE_NAME]
    assert browser_token != env.token
    concurrent_headers = {
        "Cookie": f"{COOKIE_NAME}={browser_token}",
        "Origin": "https://testserver",
        "X-GetMedia-CSRF": "1",
    }
    encode = ff.run

    def encode_and_rename(*args, **kwargs):
        output = encode(*args, **kwargs)
        changed = env.client.patch(path, headers=concurrent_headers, params={"expected_seq": seq},
                                   json={"title": "并发修改"})
        assert changed.status_code == 200, changed.text
        return output

    monkeypatch.setattr(ff, "run", encode_and_rename)
    payload = {"source": {"kind": "track", "track_id": tid}, "segments": [[0, 1000]],
               "mode": "overwrite", "title": "过期剪辑", "expected_seq": seq}
    submitted = submit(env, payload)
    assert submitted.status_code == 202, submitted.text
    job = wait(env, submitted.json()["id"])
    assert job["status"] == "failed" and job["error_code"] == "track_version_conflict", job
    assert job["result_track_id"] is None and job["results"] == []
    assert job["recovery_available"]
    assert env.client.get("/v2/trim", headers=headers).json()["items"][0]["recovery_available"]
    recovered = env.client.post(f"/v2/trim/{job['id']}/save-copy", headers=headers)
    assert recovered.status_code == 200, recovered.text
    output = recovered.json()
    assert output["mode"] == "copy" and output["status"] == "done"
    assert output["result_track_id"] not in (tid, None)
    retried = env.client.post(f"/v2/trim/{job['id']}/save-copy", headers=headers)
    assert retried.json()["result_track_id"] == output["result_track_id"]
    assert list((Path(env.settings.cache_dir) / "trim-tmp").glob("*")) == []
    assert submit(env, payload).status_code == 412
    assert env.client.get(path, headers=headers).json()["title"] == "并发修改"
    assert env.client.get(f"/v2/media/{tid}", headers=headers).content == original
