"""Goal pipeline on the Windows worker.

These tests drive ``run_engine`` with a fake subprocess runner: no GPU, no
Windows host and no network.  They pin the output names the server relies on,
the channel selection for real UVR model stems, progress monotonicity and the
directory/size guards.
"""

from __future__ import annotations

import sys
import wave
from pathlib import Path
from types import SimpleNamespace
from threading import Event

import pytest

from tools.tts_worker import engine_tasks
from tools.tts_worker.manifest import (
    JOB_KINDS,
    PIPELINE_JOB_KINDS,
    ManifestError,
    TaskStore,
)
from tools.tts_worker.models import ModelRegistry
from tools.tts_worker.paths import PathSafetyError
from tools.tts_worker.process import ProcessResult


# ---------------------------------------------------------------------------
# fixtures / helpers
# ---------------------------------------------------------------------------


def _config(tmp_path: Path, **overrides) -> SimpleNamespace:
    values = {
        "root": tmp_path,
        "ffmpeg": tmp_path / "ffmpeg.exe",
        "python_exe": Path(sys.executable),
        "applio_core": tmp_path / "core.py",
        "applio_root": tmp_path,
        "gpu": "0",
        "child_env": lambda extra: dict(extra),
        "command_timeout": 60,
        "max_output_bytes": 16 * 1024 * 1024,
        "min_free_bytes": 0,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _registry(tmp_path: Path, separations=("generic.onnx",),
              voices=("v1",)) -> ModelRegistry:
    root = tmp_path / "models"
    sep = root / "separation"
    sep.mkdir(parents=True)
    for name in separations:
        (sep / name).write_bytes(b"model:" + name.encode("utf-8"))
    for voice in voices:
        directory = root / "voice" / voice
        directory.mkdir(parents=True)
        (directory / "model.pth").write_bytes(b"voice:" + voice.encode("utf-8"))
    registry = ModelRegistry(root)
    registry.ensure_layout()
    return registry


def _separation_id(registry: ModelRegistry, label: str) -> str:
    caps = registry.capabilities()
    return next(item["id"] for item in caps["separation"] if item["label"] == label)


def _arg(argv: list[str], name: str) -> str:
    return argv[argv.index(name) + 1]


def _output_dir(argv: list[str]) -> Path:
    return Path(_arg(argv, "--output_dir"))


def _install_runner(monkeypatch, handlers, calls):
    class Runner:
        def __init__(self, *, phase, progress_callback=None, **_kwargs):
            self.phase = phase
            self.callback = progress_callback

        def run(self, argv, **_kwargs):
            calls.append((self.phase, list(argv)))
            handler = handlers.get(self.phase)
            if handler is not None:
                handler(argv)
            if self.callback is not None:
                self.callback(100, self.phase)
                self.callback(0, self.phase)  # a reset must never move backwards
            return ProcessResult(argv=list(argv), returncode=0)

    monkeypatch.setattr(engine_tasks, "ProcessRunner", Runner)


def _run(tmp_path: Path, kind: str, params: dict, inputs: list[Path], *,
         registry: ModelRegistry | None = None, config: SimpleNamespace | None = None):
    folder = tmp_path / "job"
    folder.mkdir(exist_ok=True)
    events = []

    def report(value, phase):
        events.append((value, phase))

    outputs = engine_tasks.run_engine(
        config or _config(tmp_path),
        registry or _registry(tmp_path),
        {"kind": kind, "params": params},
        inputs,
        folder,
        Event(),
        report,
    )
    return outputs, events, folder


# ---------------------------------------------------------------------------
# manifest / capabilities
# ---------------------------------------------------------------------------


def test_manifest_keeps_new_job_kinds_across_restart_and_inventory(tmp_path):
    assert PIPELINE_JOB_KINDS <= JOB_KINDS
    store = TaskStore(tmp_path / "tasks")
    task = store.create_task("a" * 32, "pipeline")

    for index, kind in enumerate(sorted(PIPELINE_JOB_KINDS)):
        store.add_or_update_job(task["id"], {
            "id": f"{index:032x}",
            "kind": kind,
            "status": "queued",
            "params": {"model": "m"},
            "input_ids": ["b" * 32],
        })

    # A new TaskStore instance is exactly what the worker builds after a crash.
    restarted = TaskStore(tmp_path / "tasks")
    loaded = restarted.load(task["id"])
    assert loaded is not None
    assert {job["kind"] for job in loaded["jobs"]} == PIPELINE_JOB_KINDS

    inventory = restarted.inventory()
    assert {job["kind"] for job in inventory[0]["jobs"]} == PIPELINE_JOB_KINDS
    assert {job["kind"] for job in inventory[0]["jobs"]} <= JOB_KINDS

    # Legacy kinds still work and unknown kinds are still rejected.
    for index, kind in enumerate(("separate", "convert", "train"), start=20):
        store.add_or_update_job(task["id"], {
            "id": f"{index:032x}", "kind": kind, "status": "queued",
            "params": {}, "input_ids": [],
        })
    with pytest.raises(ManifestError):
        store.add_or_update_job(task["id"], {
            "id": "f" * 32, "kind": "not_a_step", "status": "queued",
            "params": {}, "input_ids": [],
        })


def test_capabilities_classify_real_model_purposes(tmp_path):
    registry = _registry(tmp_path, separations=(
        "5_HP-Karaoke-UVR.pth",
        "UVR-De-Reverb-aufr33-jarredou.pth",
        "UVR-MDX-NET-Inst_HQ_3.onnx",
        "4stem_demo.onnx",
    ))
    caps = {
        item["label"]: item for item in registry.capabilities()["separation"]
    }

    assert caps["5_HP-Karaoke-UVR"]["purpose"] == "backing"
    assert caps["5_HP-Karaoke-UVR"]["purposes"] == ["backing"]
    assert caps["UVR-De-Reverb-aufr33-jarredou"]["purpose"] == "reverb"
    assert caps["UVR-De-Reverb-aufr33-jarredou"]["purposes"] == ["reverb"]
    assert caps["UVR-MDX-NET-Inst_HQ_3"]["purpose"] == "instrumental"
    assert caps["4stem_demo"]["purpose"] == "multi_stem"


# ---------------------------------------------------------------------------
# separate_vocals
# ---------------------------------------------------------------------------


def test_separate_vocals_writes_only_standard_names(tmp_path, monkeypatch):
    registry = _registry(tmp_path)
    model_id = _separation_id(registry, "generic")
    source = tmp_path / "song.wav"
    source.write_bytes(b"source")
    calls = []

    def separate(argv):
        directory = _output_dir(argv)
        # Deliberately write the instrumental first: position is not semantics.
        (directory / "song_(Instrumental)_generic.wav").write_bytes(b"instrumental")
        (directory / "song_(Vocals)_generic.wav").write_bytes(b"vocals")
        (directory / "notes.txt").write_text("ignored", encoding="utf-8")

    _install_runner(monkeypatch, {"GPU 分离": separate}, calls)
    outputs, _events, folder = _run(
        tmp_path, "separate_vocals", {"model": model_id}, [source], registry=registry
    )

    assert [path.name for path in outputs] == ["vocals.wav", "instrumental.wav"]
    assert [path.read_bytes() for path in outputs] == [b"vocals", b"instrumental"]
    assert all(path.parent == folder / "output" for path in outputs)
    assert not (folder / "output" / "notes.txt").exists()


def test_separate_vocals_reuses_mp4_audio_extraction(tmp_path, monkeypatch):
    registry = _registry(tmp_path)
    model_id = _separation_id(registry, "generic")
    source = tmp_path / "song.MP4"
    source.write_bytes(b"video")
    calls = []

    def extract(argv):
        assert argv[0] == str(tmp_path / "ffmpeg.exe")
        assert _arg(argv, "-map") == "0:a:0"
        Path(argv[-1]).write_bytes(b"decoded")

    def separate(argv):
        decoded = tmp_path / "job" / "source-audio.wav"
        assert str(decoded) in argv
        assert str(source) not in argv
        directory = _output_dir(argv)
        (directory / "song_(Vocals)_generic.wav").write_bytes(b"vocals")
        (directory / "song_(Instrumental)_generic.wav").write_bytes(b"instrumental")

    _install_runner(monkeypatch, {"提取视频音轨": extract, "GPU 分离": separate}, calls)
    outputs, events, folder = _run(
        tmp_path, "separate_vocals", {"model": model_id}, [source], registry=registry
    )

    assert [path.name for path in outputs] == ["vocals.wav", "instrumental.wav"]
    assert not (folder / "source-audio.wav").exists()
    phases = []
    for _value, phase in events:
        if phase and (not phases or phases[-1] != phase):
            phases.append(phase)
    assert phases == ["提取视频音轨", "GPU 分离", "整理产物"]


# ---------------------------------------------------------------------------
# remove_backing / remove_reverb
# ---------------------------------------------------------------------------


def test_remove_backing_picks_vocals_from_5hp_karaoke_model(tmp_path, monkeypatch):
    """5_HP-Karaoke-UVR targets the instrumental channel.

    audio-separator writes the primary stem first, so the karaoke backing is
    ``files[0]``.  The step must keep the dry vocal channel instead.
    """
    registry = _registry(tmp_path, separations=("5_HP-Karaoke-UVR.pth",))
    model_id = _separation_id(registry, "5_HP-Karaoke-UVR")
    source = tmp_path / "vocals.wav"
    source.write_bytes(b"source-vocal")
    calls = []

    def separate(argv):
        directory = _output_dir(argv)
        (directory / "vocals_(Instrumental)_5_HP-Karaoke-UVR.wav").write_bytes(b"backing")
        (directory / "vocals_(Vocals)_5_HP-Karaoke-UVR.wav").write_bytes(b"dry-lead")

    _install_runner(monkeypatch, {"GPU 分离": separate}, calls)
    outputs, _events, _folder = _run(
        tmp_path, "remove_backing", {"model": model_id}, [source], registry=registry
    )

    assert [path.name for path in outputs] == ["vocals.wav"]
    assert outputs[0].read_bytes() == b"dry-lead"


def test_remove_reverb_picks_dry_not_no_dry(tmp_path, monkeypatch):
    registry = _registry(tmp_path, separations=("UVR-De-Reverb-aufr33-jarredou.pth",))
    model_id = _separation_id(registry, "UVR-De-Reverb-aufr33-jarredou")
    source = tmp_path / "vocals.wav"
    source.write_bytes(b"source")
    calls = []

    def separate(argv):
        directory = _output_dir(argv)
        (directory / "vocals_(No dry)_UVR-De-Reverb-aufr33-jarredou.wav").write_bytes(b"wet")
        (directory / "vocals_(Dry)_UVR-De-Reverb-aufr33-jarredou.wav").write_bytes(b"dry")

    _install_runner(monkeypatch, {"GPU 分离": separate}, calls)
    outputs, _events, _folder = _run(
        tmp_path, "remove_reverb", {"model": model_id}, [source], registry=registry
    )

    assert [path.name for path in outputs] == ["vocals.wav"]
    assert outputs[0].read_bytes() == b"dry"


def test_step_rejects_a_model_with_the_wrong_purpose(tmp_path, monkeypatch):
    registry = _registry(tmp_path, separations=("UVR-De-Reverb-aufr33-jarredou.pth",))
    model_id = _separation_id(registry, "UVR-De-Reverb-aufr33-jarredou")
    source = tmp_path / "song.wav"
    source.write_bytes(b"source")
    calls = []
    _install_runner(monkeypatch, {}, calls)

    with pytest.raises(ValueError, match="不适用于去和声"):
        _run(tmp_path, "remove_backing", {"model": model_id}, [source], registry=registry)
    assert calls == []


def test_separator_output_symlink_is_rejected(tmp_path, monkeypatch):
    registry = _registry(tmp_path)
    model_id = _separation_id(registry, "generic")
    source = tmp_path / "song.wav"
    source.write_bytes(b"source")
    outside = tmp_path / "outside.wav"
    outside.write_bytes(b"outside")
    calls = []

    def separate(argv):
        directory = _output_dir(argv)
        (directory / "song_(Vocals)_generic.wav").symlink_to(outside)
        (directory / "song_(Instrumental)_generic.wav").write_bytes(b"instrumental")

    _install_runner(monkeypatch, {"GPU 分离": separate}, calls)
    with pytest.raises((PathSafetyError, ValueError)):
        _run(tmp_path, "separate_vocals", {"model": model_id}, [source], registry=registry)


# ---------------------------------------------------------------------------
# preview_clip / mix
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("requested_start", "expected_start"), [(None, "16.0"), (0, "0.0"), (12.5, "12.5")])
def test_preview_clip_trims_then_converts_with_params(tmp_path, monkeypatch, requested_start, expected_start):
    registry = _registry(tmp_path)
    source = tmp_path / "song.wav"
    with wave.open(str(source), "wb") as sound:
        sound.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        sound.writeframes(bytes(2 * 8000 * 40))
    calls = []

    def trim(argv):
        assert _arg(argv, "-ss") == expected_start
        assert _arg(argv, "-t") == "8.0"
        Path(argv[-1]).write_bytes(b"clip")

    def convert(argv):
        clip = tmp_path / "job" / "preview-input.wav"
        assert _arg(argv, "--input-path") == str(clip)
        assert _arg(argv, "--output-path").endswith("converted.wav")
        assert _arg(argv, "--pitch") == "2"
        assert _arg(argv, "--index-rate") == "0.8"
        assert _arg(argv, "--protect") == "0.4"
        assert _arg(argv, "--f0-method") == "crepe"
        Path(_arg(argv, "--output-path")).write_bytes(b"preview")

    _install_runner(monkeypatch, {"裁剪试听片段": trim, "声音转换": convert}, calls)
    outputs, _events, folder = _run(tmp_path, "preview_clip", {
        "model": "v1", "start_seconds": requested_start, "duration_seconds": 8,
        "pitch": 2, "index_rate": 0.8, "protect": 0.4, "f0_method": "crepe",
    }, [source], registry=registry)

    assert [path.name for path in outputs] == ["converted.wav"]
    assert outputs[0].read_bytes() == b"preview"
    assert (folder / "preview-input.wav").is_file()


def test_preview_clip_needs_ffmpeg(tmp_path, monkeypatch):
    registry = _registry(tmp_path)
    source = tmp_path / "song.wav"
    source.write_bytes(b"source")
    calls = []
    _install_runner(monkeypatch, {}, calls)

    with pytest.raises(RuntimeError, match="FFmpeg"):
        _run(tmp_path, "preview_clip", {"model": "v1"}, [source],
             registry=registry, config=_config(tmp_path, ffmpeg=None))
    assert calls == []


def test_mix_builds_a_fixed_filter_graph(tmp_path, monkeypatch):
    converted = tmp_path / "converted.wav"
    converted.write_bytes(b"voice")
    instrumental = tmp_path / "instrumental.wav"
    instrumental.write_bytes(b"music")
    calls = []

    def mix(argv):
        graph = _arg(argv, "-filter_complex")
        assert "volume=3dB" in graph
        assert "volume=-2.5dB" in graph
        assert "aecho=" in graph
        assert "amix=inputs=2:duration=longest:normalize=0" in graph
        assert "loudnorm=I=-16" in graph
        assert _arg(argv, "-map") == "[mix]"
        Path(argv[-1]).write_bytes(b"mix")

    _install_runner(monkeypatch, {"混音": mix}, calls)
    outputs, _events, _folder = _run(
        tmp_path, "mix",
        {"vocals_db": 3, "instrumental_db": -2.5, "reverb": True, "normalize": True},
        [converted, instrumental], registry=_registry(tmp_path),
    )

    assert [path.name for path in outputs] == ["mix.wav"]
    assert outputs[0].read_bytes() == b"mix"


def test_mix_rejects_non_audio_inputs(tmp_path, monkeypatch):
    _install_runner(monkeypatch, {}, [])
    first = tmp_path / "converted.wav"
    first.write_bytes(b"voice")
    second = tmp_path / "instrumental.txt"
    second.write_bytes(b"not audio")
    with pytest.raises(ValueError, match="音频"):
        _run(tmp_path, "mix", {"vocals_db": 0}, [first, second],
             registry=_registry(tmp_path))


# ---------------------------------------------------------------------------
# progress, disk and size guards
# ---------------------------------------------------------------------------


def test_pipeline_progress_never_moves_backwards(tmp_path, monkeypatch):
    registry = _registry(tmp_path)
    model_id = _separation_id(registry, "generic")
    source = tmp_path / "song.MP4"
    source.write_bytes(b"video")
    calls = []

    def extract(argv):
        Path(argv[-1]).write_bytes(b"decoded")

    def separate(argv):
        directory = _output_dir(argv)
        (directory / "song_(Vocals)_generic.wav").write_bytes(b"vocals")
        (directory / "song_(Instrumental)_generic.wav").write_bytes(b"instrumental")

    _install_runner(monkeypatch, {"提取视频音轨": extract, "GPU 分离": separate}, calls)
    _outputs, events, _folder = _run(
        tmp_path, "separate_vocals", {"model": model_id}, [source], registry=registry
    )

    values = [value for value, _phase in events if value is not None]
    assert values
    assert values == sorted(values)


def test_low_disk_refuses_before_starting_gpu(tmp_path, monkeypatch):
    registry = _registry(tmp_path)
    model_id = _separation_id(registry, "generic")
    source = tmp_path / "song.wav"
    source.write_bytes(b"source")
    calls = []
    _install_runner(monkeypatch, {}, calls)

    with pytest.raises(RuntimeError, match="磁盘空间不足"):
        _run(tmp_path, "separate_vocals", {"model": model_id}, [source],
             registry=registry, config=_config(tmp_path, min_free_bytes=10**18))
    assert calls == []


def test_oversized_pipeline_output_is_refused(tmp_path, monkeypatch):
    registry = _registry(tmp_path)
    model_id = _separation_id(registry, "generic")
    source = tmp_path / "song.wav"
    source.write_bytes(b"source")
    calls = []

    def separate(argv):
        directory = _output_dir(argv)
        (directory / "song_(Vocals)_generic.wav").write_bytes(b"0123456789")
        (directory / "song_(Instrumental)_generic.wav").write_bytes(b"instrumental")

    _install_runner(monkeypatch, {"GPU 分离": separate}, calls)
    with pytest.raises(RuntimeError, match="单文件上限"):
        _run(tmp_path, "separate_vocals", {"model": model_id}, [source],
             registry=registry, config=_config(tmp_path, max_output_bytes=4))


def test_mdx_two_passes_report_combined_progress():
    from tools.tts_worker.progress import ProgressParser

    parser = ProgressParser(passes=2)
    sequence = [0, 20, 90, 100, 100, 0, 14, 42, 100]
    observed = [parser.observe(f"{value}%| data") for value in sequence]
    assert observed == [0, 10, 45, 50, 50, 50, 57, 71, 100]
