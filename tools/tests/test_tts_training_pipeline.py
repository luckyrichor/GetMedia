"""阶段 2 训练步骤的 TX 侧 mock 单测。

不启动 FFmpeg、不加载 Torch / FAISS、不接触真实模型库：所有子进程都走
注入的假 ``run`` 回调，Torch 权重用带有 ``data.pkl`` 的 zip 模拟，FAISS
索引用 ``IxFI`` 文件头模拟。重点验证固定命令、稳定命名、静音/响度元数据、
同一参考音频、只复制不删除、以及大文件只上报元数据。
"""

from __future__ import annotations

import json
import math
import wave
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools.tts_worker import training_pipeline as tp
from tools.tts_worker.paths import PathSafetyError


# ---------------------------------------------------------------------------
# fixtures
# ---------------------------------------------------------------------------


def _config(tmp_path: Path, **overrides) -> SimpleNamespace:
    values = {
        "root": tmp_path,
        "ffmpeg": tmp_path / "ffmpeg.exe",
        "temp_dir": tmp_path / "work" / "temp",
        "applio_root": tmp_path / "applio",
        "applio_core": tmp_path / "applio" / "core.py",
        "max_output_bytes": 64 * 1024 * 1024,
        "min_free_bytes": 0,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _write_wav(path: Path, *, seconds: float = 2.0, rate: int = 8000,
               freq: float = 440.0, amplitude: float = 0.4,
               silent: tuple[float, float] | None = None) -> Path:
    frames = int(round(seconds * rate))
    samples = []
    for index in range(frames):
        moment = index / rate
        if silent and silent[0] <= moment < silent[1]:
            value = 0
        else:
            value = int(amplitude * 32767 * math.sin(2 * math.pi * freq * moment))
        samples.append(value)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as sound:
        sound.setparams((1, 2, rate, frames, "NONE", "not compressed"))
        sound.writeframes(array_bytes(samples))
    return path


def array_bytes(samples: list[int]) -> bytes:
    from array import array

    values = array("h")
    values.extend(samples)
    return values.tobytes()


def _torch_weight(path: Path, payload: bytes = b"torch-weights") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("archive/data.pkl", payload)
        archive.writestr("archive/data/0", payload * 2)
        archive.writestr("archive/version", b"3\n")
    return path


def _faiss_index(path: Path, payload: bytes = b"flat-index") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"IxFI" + payload)
    return path


def _arg(argv: list[str], name: str) -> str:
    return argv[argv.index(name) + 1]


class FakeRun:
    def __init__(self, handler=None):
        self.handler = handler
        self.calls: list[tuple[str, list[str], tuple[float, float]]] = []

    def __call__(self, argv, phase, bounds, *, cwd=None, reporter=None, **_kwargs):
        self.calls.append((phase, list(argv), tuple(bounds)))
        if self.handler is not None:
            self.handler(list(argv), phase)


def _events() -> tuple[list[tuple[float | None, str]], tp.Emit]:
    recorded: list[tuple[float | None, str]] = []

    def emit(value, phase):
        recorded.append((value, phase))

    return recorded, emit


# ---------------------------------------------------------------------------
# extract_audio
# ---------------------------------------------------------------------------


def test_extract_audio_multiple_inputs_uses_fixed_protocol_and_format(tmp_path):
    config = _config(tmp_path)
    video = tmp_path / "song.MP4"
    video.write_bytes(b"video-bytes")
    audio = tmp_path / "voice.wav"
    audio.write_bytes(b"wav-bytes")
    out = tmp_path / "job" / "output"
    folder = tmp_path / "job"
    folder.mkdir()

    def handler(argv, _phase):
        Path(argv[-1]).write_bytes(b"decoded:" + Path(argv[-1]).name.encode())

    runner = FakeRun(handler)
    outputs = tp.extract_audio(config, [video, audio], folder, out,
                               run=runner, emit=lambda *_: None)

    assert [path.name for path in outputs] == ["audio-001.wav", "audio-002.wav"]
    assert [path.read_bytes() for path in outputs] == [
        b"decoded:audio-001.wav", b"decoded:audio-002.wav",
    ]
    first, second = runner.calls
    assert _arg(first[1], "-protocol_whitelist") == "file"
    assert _arg(first[1], "-f") == "mov"
    assert _arg(first[1], "-map") == "0:a:0"
    assert first[1][-3:-1] == ["-f", "wav"]
    assert _arg(second[1], "-f") == "wav"
    # 解码产物先落在作业目录，再复制进 output；原件不动。
    assert (folder / "extract" / "audio-001.wav").is_file()
    assert video.read_bytes() == b"video-bytes"
    assert audio.read_bytes() == b"wav-bytes"


def test_extract_audio_rejects_bad_counts_and_types_before_running(tmp_path):
    config = _config(tmp_path)
    folder = tmp_path / "job"
    folder.mkdir()
    out = folder / "output"
    runner = FakeRun()
    many = []
    for index in range(17):
        path = tmp_path / f"in-{index}.wav"
        path.write_bytes(b"x")
        many.append(path)
    with pytest.raises(tp.TrainingPipelineError, match="1 到 16"):
        tp.extract_audio(config, many, folder, out, run=runner)
    assert runner.calls == []

    text = tmp_path / "notes.txt"
    text.write_text("not audio", encoding="utf-8")
    with pytest.raises(tp.TrainingPipelineError, match="不支持的文件类型"):
        tp.extract_audio(config, [text], folder, out, run=runner)
    assert runner.calls == []


# ---------------------------------------------------------------------------
# prepare_dataset
# ---------------------------------------------------------------------------


def test_prepare_dataset_slices_on_silence_and_records_metadata(tmp_path):
    config = _config(tmp_path)
    source = _write_wav(tmp_path / "ref.wav", seconds=3.0, silent=(1.0, 2.0))
    original = source.read_bytes()
    out = tmp_path / "job" / "output"
    folder = tmp_path / "job"
    folder.mkdir()
    _recorded, emit = _events()

    result = tp.prepare_dataset(
        config, [source], folder, out,
        params={"clip_seconds": 1.0, "min_seconds": 0.5, "silence_threshold_db": -45},
        emit=emit, input_ids=["input-ref"],
    )

    names = [clip.file.name for clip in result.clips]
    assert names == [f"{'silence' if clip.silent else 'clip'}-{index:03d}.wav"
                     for index, clip in enumerate(result.clips, 1)]
    assert len(names) >= 3
    assert all(clip.file.is_file() for clip in result.clips)
    assert result.metadata_path == folder / "dataset.json"
    assert result.files == [clip.file for clip in result.clips]
    assert not (out / "dataset.json").exists()
    payload = json.loads(result.metadata_path.read_text(encoding="utf-8"))
    assert payload["total_clips"] == len(result.clips)
    assert payload["excluded_ids"] == []
    assert any(entry["silent"] for entry in payload["clips"])
    for entry in payload["clips"]:
        assert entry["source_input_id"] == "input-ref"
        assert entry["source_ids"] == ["input-ref"]
        assert entry["duration"] == entry["duration_seconds"] > 0
        assert entry["loudness_dbfs"] == entry["loudness_db"] <= 0
        assert entry["excluded"] is False
    assert source.read_bytes() == original  # 原件保留


def test_prepare_dataset_names_are_stable_and_silent_files_are_kept(tmp_path):
    config = _config(tmp_path)
    source = _write_wav(tmp_path / "silent.wav", seconds=2.0, amplitude=0.0)
    first = tp.prepare_dataset(config, [source], tmp_path / "a" / "job",
                               tmp_path / "a" / "job" / "output",
                               params={"clip_seconds": 1.0, "min_seconds": 0.5})
    second = tp.prepare_dataset(config, [source], tmp_path / "b" / "job",
                                tmp_path / "b" / "job" / "output",
                                params={"clip_seconds": 1.0, "min_seconds": 0.5})
    assert [clip.file.name for clip in first.clips] == [clip.file.name for clip in second.clips]
    assert first.silent_ids and all(clip.silent for clip in first.clips)
    assert all(clip.file.is_file() for clip in first.clips)
    assert all(entry["excluded"] is False for entry in
               json.loads(first.metadata_path.read_text(encoding="utf-8"))["clips"])


def test_prepare_dataset_rejects_non_wav(tmp_path):
    config = _config(tmp_path)
    source = tmp_path / "ref.mp3"
    source.write_bytes(b"mp3")
    with pytest.raises(tp.TrainingPipelineError, match="只接受 WAV"):
        tp.prepare_dataset(config, [source], tmp_path / "job", tmp_path / "job" / "output")


# ---------------------------------------------------------------------------
# checkpoint_compare
# ---------------------------------------------------------------------------


def test_checkpoint_compare_uses_one_reference_and_one_parameter_set(tmp_path):
    config = _config(tmp_path)
    reference = _write_wav(tmp_path / "ref.wav", seconds=1.0)
    index = _faiss_index(tmp_path / "voice.index")
    first = _torch_weight(tmp_path / "voice_1e_4s.pth")
    second = _torch_weight(tmp_path / "voice_2e_9s.pth")
    out = tmp_path / "job" / "output"
    folder = tmp_path / "job"
    folder.mkdir()
    seen: list[dict] = []

    def handler(argv, _phase):
        seen.append({
            "input": _arg(argv, "--input-path"),
            "output": _arg(argv, "--output-path"),
            "weight": _arg(argv, "--pth-path"),
            "index": _arg(argv, "--index-path"),
            "pitch": _arg(argv, "--pitch"),
            "index_rate": _arg(argv, "--index-rate"),
            "protect": _arg(argv, "--protect"),
            "f0": _arg(argv, "--f0-method"),
        })
        Path(_arg(argv, "--output-path")).write_bytes(b"preview")

    runner = FakeRun(handler)
    files = tp.checkpoint_compare(
        config, [reference, index, first, second], folder, out,
        params={"pitch": 3, "index_rate": 0.8, "protect": 0.4, "f0_method": "crepe"},
        run=runner, emit=lambda *_: None,
        app_command=["python", "-B", "-u", str(config.applio_core)],
        input_ids=["ref", "idx", "w1", "w2"],
    )

    assert [path.name for path in files] == [
        "preview-001.wav", "preview-002.wav",
    ]
    assert not (out / "checkpoint_compare.json").exists()
    assert (folder / "checkpoint_compare.json").is_file()
    assert len(seen) == 2
    assert {entry["input"] for entry in seen} == {str(reference)}
    assert [entry["weight"] for entry in seen] == [str(first), str(second)]
    assert {entry["index"] for entry in seen} == {str(index)}
    assert {entry["pitch"] for entry in seen} == {"3"}
    assert {entry["index_rate"] for entry in seen} == {"0.8"}
    assert {entry["protect"] for entry in seen} == {"0.4"}
    assert {entry["f0"] for entry in seen} == {"crepe"}
    payload = json.loads((folder / "checkpoint_compare.json").read_text(encoding="utf-8"))
    assert payload["reference_sha256"]
    assert [item["weight"] for item in payload["previews"]] == [
        "voice_1e_4s.pth", "voice_2e_9s.pth",
    ]
    assert [item["epoch"] for item in payload["previews"]] == [1, 2]
    assert [item["step"] for item in payload["previews"]] == [4, 9]
    assert [item["weight_input_id"] for item in payload["previews"]] == ["w1", "w2"]


def test_checkpoint_compare_validates_everything_before_starting_gpu(tmp_path):
    config = _config(tmp_path)
    reference = _write_wav(tmp_path / "ref.wav", seconds=0.5)
    index = _faiss_index(tmp_path / "voice.index")
    good = _torch_weight(tmp_path / "good.pth")
    empty = tmp_path / "empty.pth"
    empty.write_bytes(b"")
    folder = tmp_path / "job"
    folder.mkdir()
    runner = FakeRun()

    with pytest.raises(tp.TrainingPipelineError, match="为空"):
        tp.checkpoint_compare(config, [reference, index, good, empty], folder,
                              folder / "output", run=runner, app_command=["python"])
    assert runner.calls == []

    bad_index = tmp_path / "bad.index"
    bad_index.write_bytes(b"not-a-faiss-index")
    with pytest.raises(tp.TrainingPipelineError, match="FAISS"):
        tp.checkpoint_compare(config, [reference, bad_index, good], folder,
                              folder / "output", run=runner, app_command=["python"])
    assert runner.calls == []

    mp3 = tmp_path / "ref.mp3"
    mp3.write_bytes(b"mp3")
    with pytest.raises(tp.TrainingPipelineError, match="WAV"):
        tp.checkpoint_compare(config, [mp3, index, good], folder,
                              folder / "output", run=runner, app_command=["python"])
    assert runner.calls == []


# ---------------------------------------------------------------------------
# register_checkpoint
# ---------------------------------------------------------------------------


def test_parse_checkpoint_names_matches_applio_output():
    assert tp.parse_checkpoint_name("G_4.pth") == {
        "role": "generator", "epoch": None, "step": 4, "model": None,
    }
    assert tp.parse_checkpoint_name("D_4.pth") == {
        "role": "discriminator", "epoch": None, "step": 4, "model": None,
    }
    assert tp.parse_checkpoint_name("voice_1e_4s.pth") == {
        "role": "inference", "epoch": 1, "step": 4, "model": "voice",
    }
    assert tp.parse_checkpoint_name("voice_12e.pth") == {
        "role": "inference", "epoch": 12, "step": None, "model": "voice",
    }
    assert tp.parse_checkpoint_name("my-model_3e_18s.pth") == {
        "role": "inference", "epoch": 3, "step": 18, "model": "my-model",
    }
    assert tp.parse_checkpoint_name("voice_e1_s4.pth") == {
        "role": "inference", "epoch": 1, "step": 4, "model": "voice",
    }
    assert tp.parse_checkpoint_name("voice.index")["role"] == "index"
    assert tp.parse_checkpoint_name("f0G40k.pth")["epoch"] is None
