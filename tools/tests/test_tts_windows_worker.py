from pathlib import Path
import json
import os
import subprocess
import sys
import textwrap
import zipfile
from dataclasses import replace

import pytest

from tools.tts_worker.config import ConfigError, load_config
from tools.tts_worker.manifest import TaskStore, default_file_path
from tools.tts_worker.paths import (
    PathSafetyError,
    WorkerLock,
    resolve_transfer_path,
    sanitize_component,
    task_folder_name,
)
from tools.tts_worker.progress import ProgressParser
from tools.tts_worker.safezip import AUDIO_EXTENSIONS, ZipSafetyError, extract_zip


def test_unicode_upload_has_safe_unique_disk_name(tmp_path):
    first = default_file_path("a" * 32, "声源 音频.wav")
    second = default_file_path("b" * 32, "声源 音频.wav")
    assert first != second
    assert resolve_transfer_path(tmp_path, first).name == f'{"a" * 32}.wav'
    assert sanitize_component("CON").upper() != "CON"
    assert sanitize_component("  练习: 1. ") == "练习_ 1"


def test_new_task_folders_are_ascii_and_ignore_display_name(tmp_path):
    task_id = "a" * 32
    other_id = "b" * 32
    assert task_folder_name("中文 名字", task_id) == f"task-{task_id}"
    assert task_folder_name("完全不同的名字", task_id) == f"task-{task_id}"

    store = TaskStore(tmp_path / "tasks")
    created = store.create_task(task_id, "中文 名字")
    folder = tmp_path / "tasks" / f"task-{task_id}"
    assert folder.is_dir() and (folder / "task.json").is_file()
    # 目录名是纯 ASCII；中文只留在 task.json 的显示名里
    assert folder.name.isascii()
    assert created["name"] == "中文 名字"

    store.create_task(other_id, "中文 名字")
    assert sorted(p.name for p in (tmp_path / "tasks").iterdir()) == [
        f"task-{task_id}", f"task-{other_id}",
    ]


def test_legacy_non_ascii_folder_is_found_by_uuid_suffix(tmp_path):
    task_id, file_id = "c" * 32, "d" * 32
    folder = tmp_path / "tasks" / f"旧 名字-{task_id}"
    (folder / "input").mkdir(parents=True)
    (folder / "input" / "a.wav").write_bytes(b"audio")
    (folder / "task.json").write_text(json.dumps({
        "id": task_id, "name": "旧 名字", "created_at": 1,
        "files": [{
            "id": file_id, "name": "a.wav", "path": "input/a.wav", "size": 5,
            "sha256": "0" * 64, "ready": True, "kind": "input",
        }],
        "jobs": [],
    }, ensure_ascii=False), encoding="utf-8")

    store = TaskStore(tmp_path / "tasks")
    assert store.find_dir(task_id) == folder
    loaded = store.load(task_id)
    assert loaded is not None and loaded["name"] == "旧 名字"
    assert store.resolve_file(loaded, file_id) == folder / "input" / "a.wav"

    # 再按同一 id 取目录仍然返回旧目录，不会另建 task-<id> 把文件拆成两处
    assert store.task_dir(task_id, "新名字") == folder
    assert not (tmp_path / "tasks" / f"task-{task_id}").exists()

    renamed = folder.with_name(f"task-{task_id}")
    folder.rename(renamed)
    restored = store.load(task_id)
    assert restored is not None and restored["name"] == "旧 名字"
    assert store.resolve_file(restored, file_id) == renamed / "input" / "a.wav"


def test_legacy_task_dir_with_mismatched_manifest_is_not_listed(tmp_path):
    task_id = "e" * 32
    folder = tmp_path / "tasks" / f"旧名字-{task_id}"
    folder.mkdir(parents=True)
    (folder / "task.json").write_text(json.dumps({
        "id": "f" * 32, "name": "旧名字", "files": [], "jobs": [],
    }), encoding="utf-8")
    store = TaskStore(tmp_path / "tasks")
    assert store.load(task_id) is None
    assert store.list_tasks() == []


@pytest.mark.parametrize("path", [
    "../input/a.wav", "input/../a.wav", "input/COM¹.wav", "input/NUL.txt",
    "input/disk:a.wav", "C:/input/foo.wav", "input/item. ", "input/a?.wav",
])
def test_worker_rejects_unsafe_windows_paths(tmp_path, path):
    with pytest.raises(PathSafetyError):
        resolve_transfer_path(tmp_path, path)


def test_worker_rejects_directory_symlink(tmp_path):
    task = tmp_path / "task"
    task.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (task / "input").symlink_to(outside, target_is_directory=True)
    with pytest.raises(PathSafetyError):
        resolve_transfer_path(task, "input/escape.wav")


def test_dataset_zip_cannot_write_outside_or_supply_weights(tmp_path):
    for filename in ("../escape.wav", "weights.pth"):
        archive = tmp_path / "dataset.zip"
        with zipfile.ZipFile(archive, "w") as file:
            file.writestr(filename, b"sample")
        with pytest.raises(ZipSafetyError):
            extract_zip(archive, tmp_path / "dataset", allowed_extensions=AUDIO_EXTENSIONS)
        assert not (tmp_path / "escape.wav").exists()


def test_unicode_index_writer_uses_python_path_for_non_ascii_workspace(tmp_path):
    # Windows Faiss opens narrow paths, so the worker runs Applio's index script under a
    # wrapper that serialises the index and writes the real (Unicode) path from Python.
    from tools.tts_worker.engine_tasks import INDEX_ENTRY

    (tmp_path / "faiss.py").write_text(textwrap.dedent("""
        class VectorIOWriter:
            def __init__(self):
                self.data = b""
        def write_index(index, writer):
            writer.data = b"IDX:" + index
        def vector_to_array(data):
            return memoryview(data)
    """), encoding="utf-8")
    workspace = tmp_path / "中文 目录" / "训练"
    workspace.mkdir(parents=True)
    target = workspace / "voice.index"
    source = tmp_path / "extract_entry.py"
    source.write_text(f"import faiss\nfaiss.write_index(b'voice', {str(target)!r})\n", encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-B", "-c", INDEX_ENTRY, str(source), str(workspace), "Auto"],
        capture_output=True, text=True, timeout=30,
        env={**os.environ, "PYTHONPATH": str(tmp_path)},
    )
    assert result.returncode == 0, result.stderr
    assert target.read_bytes() == b"IDX:voice"


def test_actual_applio_batch_logs_measure_epoch_progress():
    parser = ProgressParser(total_epochs=2)
    assert parser.observe("100%|█████| 8/8") is None
    assert parser.observe("voice | epoch=1 | step=4 | batch=4/8") == 25
    assert parser.observe("voice | epoch=1 | step=8 | time=00:01") == 50
    assert parser.observe("voice | epoch=2 | step=12 | batch=4/8") == 75


def test_parallel_worker_lock_is_released(tmp_path):
    path = Path(tmp_path) / "worker.lock"
    with WorkerLock(path):
        with pytest.raises(RuntimeError), WorkerLock(path):
            pass
    with WorkerLock(path):
        pass


def _load(root, **env):
    return load_config({"GETMEDIA_TTS_ROOT": str(root), **env})


def test_directory_defaults_keep_existing_layout(tmp_path):
    config = _load(tmp_path)
    assert config.tasks_dir == tmp_path / "tasks"
    assert config.work_dir == tmp_path / "work"
    assert config.temp_dir == tmp_path / "work" / "temp"
    assert config.imports_dir == tmp_path / "work" / "imports"
    assert config.cache_dir == tmp_path / "work" / "cache"
    assert config.models_dir == tmp_path / "models"
    assert config.run_dir == tmp_path / "run"
    assert config.logs_dir == tmp_path / "logs"


def test_directory_overrides_are_relative_to_root(tmp_path):
    config = _load(
        tmp_path,
        GETMEDIA_TTS_TASKS_DIR="data/tasks",
        GETMEDIA_TTS_MODELS_DIR="data/models",
        GETMEDIA_TTS_RUN_DIR="data/run",
        GETMEDIA_TTS_WORK_DIR="scratch",
        GETMEDIA_TTS_TEMP_DIR="scratch/tmp",
        GETMEDIA_TTS_CACHE_DIR="scratch/hf-cache",
    )
    assert config.tasks_dir == tmp_path / "data" / "tasks"
    assert config.models_dir == tmp_path / "data" / "models"
    assert config.run_dir == tmp_path / "data" / "run"
    assert config.work_dir == tmp_path / "scratch"
    assert config.temp_dir == tmp_path / "scratch" / "tmp"
    assert config.cache_dir == tmp_path / "scratch" / "hf-cache"
    # Not configured: still follows the (overridden) work directory.
    assert config.imports_dir == tmp_path / "scratch" / "imports"


def test_directory_override_accepts_absolute_path_below_root(tmp_path):
    target = tmp_path / "data" / "tasks"
    config = _load(tmp_path, GETMEDIA_TTS_TASKS_DIR=str(target))
    assert config.tasks_dir == target


@pytest.mark.parametrize("variable", [
    "GETMEDIA_TTS_TASKS_DIR",
    "GETMEDIA_TTS_MODELS_DIR",
    "GETMEDIA_TTS_RUN_DIR",
    "GETMEDIA_TTS_WORK_DIR",
    "GETMEDIA_TTS_TEMP_DIR",
    "GETMEDIA_TTS_CACHE_DIR",
])
@pytest.mark.parametrize("value", ["../outside", "data/../../outside"])
def test_directory_override_cannot_escape_root(tmp_path, variable, value):
    root = tmp_path / "root"
    root.mkdir()
    with pytest.raises(ConfigError):
        _load(root, **{variable: value})
    with pytest.raises(ConfigError):
        _load(root, **{variable: str(tmp_path / "outside")})
    with pytest.raises(ConfigError):
        _load(root, **{variable: str(root)})
    assert not (tmp_path / "outside").exists()


def test_directory_override_rejects_links_before_creating_anything(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "jump").symlink_to(outside, target_is_directory=True)
    (root / "linked-tasks").symlink_to(outside, target_is_directory=True)

    with pytest.raises(ConfigError):
        _load(root, GETMEDIA_TTS_TASKS_DIR="jump/tasks")
    with pytest.raises(ConfigError):
        _load(root, GETMEDIA_TTS_CACHE_DIR="linked-tasks")

    assert list(outside.iterdir()) == []
    assert sorted(p.name for p in root.iterdir()) == ["jump", "linked-tasks"]


def test_load_config_creates_nothing_and_layout_creates_dirs(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    config = _load(root, GETMEDIA_TTS_TASKS_DIR="data/tasks")
    assert not config.tasks_dir.exists()
    assert not config.work_dir.exists()

    config.ensure_layout()
    for path in (config.tasks_dir, config.work_dir, config.temp_dir, config.imports_dir,
                 config.cache_dir, config.models_dir, config.run_dir, config.logs_dir):
        assert path.is_dir()


def test_ensure_layout_validates_all_directories_before_mkdir(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "jump").symlink_to(outside, target_is_directory=True)
    config = replace(_load(root), dir_overrides={"tasks": root / "jump" / "tasks"})

    with pytest.raises(PathSafetyError):
        config.ensure_layout()
    assert not config.work_dir.exists()
    assert not config.models_dir.exists()
    assert list(outside.iterdir()) == []


def test_blank_directory_override_keeps_default(tmp_path):
    config = _load(tmp_path, GETMEDIA_TTS_TASKS_DIR="   ")
    assert config.tasks_dir == tmp_path / "tasks"


@pytest.mark.parametrize(("variable", "value"), [
    # tasks and models must not equal, contain, or sit inside each other
    ("GETMEDIA_TTS_TASKS_DIR", "models"),
    ("GETMEDIA_TTS_TASKS_DIR", "models/voice"),
    ("GETMEDIA_TTS_MODELS_DIR", "tasks"),
    ("GETMEDIA_TTS_MODELS_DIR", "tasks/voice"),
    # ...nor share a directory with any other writable location
    ("GETMEDIA_TTS_TASKS_DIR", "work/tasks"),
    ("GETMEDIA_TTS_TASKS_DIR", "run/tasks"),
    ("GETMEDIA_TTS_TASKS_DIR", "work/temp/hold"),
    ("GETMEDIA_TTS_TASKS_DIR", "work/cache/hold"),
    ("GETMEDIA_TTS_TASKS_DIR", "logs/hold"),
    ("GETMEDIA_TTS_MODELS_DIR", "work/models"),
    ("GETMEDIA_TTS_MODELS_DIR", "run/models"),
    ("GETMEDIA_TTS_MODELS_DIR", "work/temp/hold"),
    ("GETMEDIA_TTS_MODELS_DIR", "work/cache/hold"),
    ("GETMEDIA_TTS_MODELS_DIR", "work/imports/hold"),
    # models must not contain the run/work/temp/cache locations either
    ("GETMEDIA_TTS_RUN_DIR", "models/run"),
    ("GETMEDIA_TTS_WORK_DIR", "models/work"),
    ("GETMEDIA_TTS_TEMP_DIR", "models/temp"),
    ("GETMEDIA_TTS_CACHE_DIR", "models/cache"),
])
def test_tasks_and_models_cannot_overlap_writable_directories(tmp_path, variable, value):
    root = tmp_path / "root"
    root.mkdir()
    with pytest.raises(ConfigError):
        _load(root, **{variable: value})
    assert list(root.iterdir()) == []


def test_tasks_and_models_cannot_nest_when_both_are_configured(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    with pytest.raises(ConfigError):
        _load(root, GETMEDIA_TTS_TASKS_DIR="data", GETMEDIA_TTS_MODELS_DIR="data/models")
    with pytest.raises(ConfigError):
        _load(root, GETMEDIA_TTS_TASKS_DIR="data/models", GETMEDIA_TTS_MODELS_DIR="data")


def test_tasks_and_models_cannot_contain_other_writable_directories(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    with pytest.raises(ConfigError):
        _load(root, GETMEDIA_TTS_TASKS_DIR="data", GETMEDIA_TTS_TEMP_DIR="data/tmp")
    with pytest.raises(ConfigError):
        _load(root, GETMEDIA_TTS_MODELS_DIR="data", GETMEDIA_TTS_RUN_DIR="data/run")
    assert list(root.iterdir()) == []


def test_work_local_temp_and_cache_stay_legal(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    config = _load(
        root,
        GETMEDIA_TTS_WORK_DIR="scratch",
        GETMEDIA_TTS_TEMP_DIR="scratch/temp",
        GETMEDIA_TTS_CACHE_DIR="scratch/cache",
        GETMEDIA_TTS_TASKS_DIR="data/tasks",
        GETMEDIA_TTS_MODELS_DIR="data/models",
    )
    config.ensure_layout()
    assert config.tasks_dir.is_dir()
    assert config.models_dir.is_dir()
    assert config.temp_dir.is_dir()
    assert config.cache_dir.is_dir()


def test_directory_target_that_is_a_file_fails_before_creation(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    (root / "tasks").write_text("not a directory", encoding="utf-8")
    with pytest.raises(ConfigError):
        _load(root)
    assert not (root / "work").exists()

    (root / "data").mkdir()
    (root / "data" / "tasks").write_text("not a directory", encoding="utf-8")
    with pytest.raises(ConfigError):
        _load(root, GETMEDIA_TTS_TASKS_DIR="data/tasks")
    assert not (root / "work").exists()


def test_ensure_layout_rechecks_overlap_before_mkdir(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    config = replace(_load(root), dir_overrides={"tasks": root / "models"})
    with pytest.raises(ConfigError):
        config.ensure_layout()
    assert not config.work_dir.exists()
    assert not config.models_dir.exists()


def _failed(tail="", returncode=1, timed_out=False):
    from tools.tts_worker.process import ProcessResult
    return ProcessResult(argv=["x"], returncode=returncode, timed_out=timed_out, tail=tail)


@pytest.mark.parametrize("tail,returncode,timed_out,want", [
    # 显存不足必须排在"CUDAExecutionProvider"之前：真实 OOM 日志里两者常常一起出现
    ("torch.OutOfMemoryError: CUDA out of memory. Tried to allocate 2.00 GiB\n"
     "Failed to create CUDAExecutionProvider", 1, False, "显存不足"),
    ("Failed to allocate memory for requested buffer of size 67108864", 1, False,
     "显存不足以分配推理缓冲区"),
    ("... Failed to create CUDAExecutionProvider ...", 1, False, "GPU 初始化失败"),
    ("CUDAExecutionProvider is not in available providers", 1, False, "GPU 初始化失败"),
    ("OSError: [Errno 28] No space left on device", 1, False, "磁盘空间不足"),
    ("CPU fallback", 1, False, "拒绝退回 CPU"),
    ("FileNotFoundError: [Errno 2] No such file or directory: 'model.pth'", 1, False,
     "模型或输入文件缺失"),
    ("Error: Training worker process failed", 1, False, "训练进程异常退出"),
    ("Traceback (most recent call last):\n  File ...", 1, False, "作业日志末尾有完整堆栈"),
    ("", 2, False, "退出码 2"),
    ("", 0, False, "请查看日志"),
])
def test_failure_message_names_the_cause(tail, returncode, timed_out, want):
    from tools.tts_worker.engine_tasks import explain_failure
    message = explain_failure("GPU 分离", _failed(tail, returncode, timed_out))
    assert want in message
    assert message.startswith("GPU 分离失败")


def test_timeout_message_is_not_a_generic_log_hint():
    from tools.tts_worker.engine_tasks import explain_failure
    message = explain_failure("训练模型", _failed("", 1, timed_out=True))
    assert "超过允许的最长时间" in message
    assert "日志" not in message


def test_start_failure_points_at_the_configured_path():
    from tools.tts_worker.engine_tasks import explain_failure
    message = explain_failure("声音转换", _failed("", 127))
    assert "worker.env" in message


def _failed(tail="", returncode=1, timed_out=False):
    from tools.tts_worker.process import ProcessResult
    return ProcessResult(argv=["x"], returncode=returncode, timed_out=timed_out, tail=tail)


@pytest.mark.parametrize("tail,returncode,timed_out,want", [
    # 显存不足必须排在"CUDAExecutionProvider"之前：真实 OOM 日志里两者常常一起出现
    ("torch.OutOfMemoryError: CUDA out of memory. Tried to allocate 2.00 GiB\n"
     "Failed to create CUDAExecutionProvider", 1, False, "显存不足"),
    ("Failed to allocate memory for requested buffer of size 67108864", 1, False,
     "显存不足以分配推理缓冲区"),
    ("... Failed to create CUDAExecutionProvider ...", 1, False, "GPU 初始化失败"),
    ("CUDAExecutionProvider is not in available providers", 1, False, "GPU 初始化失败"),
    ("OSError: [Errno 28] No space left on device", 1, False, "磁盘空间不足"),
    ("CPU fallback", 1, False, "拒绝退回 CPU"),
    ("FileNotFoundError: [Errno 2] No such file or directory: 'model.pth'", 1, False,
     "模型或输入文件缺失"),
    ("Error: Training worker process failed", 1, False, "训练进程异常退出"),
    ("Traceback (most recent call last):\n  File ...", 1, False, "作业日志末尾有完整堆栈"),
    ("", 2, False, "退出码 2"),
    ("", 0, False, "请查看日志"),
])
def test_failure_message_names_the_cause(tail, returncode, timed_out, want):
    from tools.tts_worker.engine_tasks import explain_failure
    message = explain_failure("GPU 分离", _failed(tail, returncode, timed_out))
    assert want in message
    assert message.startswith("GPU 分离失败")


def test_timeout_message_is_not_a_generic_log_hint():
    from tools.tts_worker.engine_tasks import explain_failure
    message = explain_failure("训练模型", _failed("", 1, timed_out=True))
    assert "超过允许的最长时间" in message
    assert "日志" not in message


def test_start_failure_points_at_the_configured_path():
    from tools.tts_worker.engine_tasks import explain_failure
    message = explain_failure("声音转换", _failed("", 127))
    assert "worker.env" in message


@pytest.mark.parametrize("kind, phase", [("separate", "GPU 分离"), ("convert", "声音转换")])
def test_mp4_audio_is_extracted_before_gpu_processing(tmp_path, monkeypatch, kind, phase):
    from types import SimpleNamespace
    from threading import Event
    from tools.tts_worker import engine_tasks
    from tools.tts_worker.process import ProcessResult

    source = tmp_path / "声源.MP4"
    source.write_bytes(b"fixture")
    folder = tmp_path / "job"
    folder.mkdir()
    model = tmp_path / "model.onnx"
    config = SimpleNamespace(
        root=tmp_path, ffmpeg=tmp_path / "ffmpeg", python_exe=Path(sys.executable),
        applio_core=tmp_path / "core.py", applio_root=tmp_path, gpu="0",
        child_env=lambda args: args, command_timeout=20,
    )
    models = SimpleNamespace(
        resolve_separation=lambda _: {"resolved_path": model, "stems": []},
        resolve_voice=lambda _: {"resolved_path": model, "resolved_index": None},
    )
    calls = []

    class Runner:
        def __init__(self, *, phase, **kwargs):
            self.phase = phase

        def run(self, argv, **kwargs):
            calls.append((self.phase, argv))
            if self.phase == "提取视频音轨":
                assert argv[0] == str(config.ffmpeg)
                assert argv[argv.index("-i") + 1] == str(source)
                assert argv[argv.index("-map") + 1] == "0:a:0"
                Path(argv[-1]).write_bytes(b"decoded")
            else:
                wav = folder / "source-audio.wav"
                assert str(wav) in argv
                assert wav.read_bytes() == b"decoded"
                assert str(source) not in argv
                (folder / "output" / "result.wav").write_bytes(b"result")
            return ProcessResult(argv=argv, returncode=0)

    monkeypatch.setattr(engine_tasks, "ProcessRunner", Runner)
    outputs = engine_tasks.run_engine(config, models, {"kind": kind, "params": {"model": "example"}},
                                      [source], folder, Event(), lambda *_: None)
    assert [name for name, _ in calls] == ["提取视频音轨", phase]
    assert outputs == [folder / "output" / "result.wav"]
    assert not (folder / "source-audio.wav").exists()
    assert source.read_bytes() == b"fixture"


def test_video_without_audio_reports_a_clear_error():
    from tools.tts_worker.engine_tasks import explain_failure
    from tools.tts_worker.process import ProcessResult

    result = ProcessResult(argv=["ffmpeg"], returncode=1, tail="Stream map '0:a:0' matches no streams.")
    assert "没有可用的音轨" in explain_failure("提取视频音轨", result)


def test_confirmed_checkpoint_cleanup_keeps_selected_and_stops_on_mismatch(tmp_path):
    from tools.tts_worker.paths import sha256_file

    store = TaskStore(tmp_path / "tasks")
    tid, train_id, cleanup_id = "a" * 32, "b" * 32, "c" * 32
    store.create_task(tid, "训练验收")
    store.add_or_update_job(tid, {"id": train_id, "kind": "train", "status": "succeeded"})
    store.add_or_update_job(tid, {"id": cleanup_id, "kind": "register_checkpoint", "status": "running"})
    task = store.find_dir(tid)
    outputs = store.job_dir(tid, train_id) / "output"
    names = ("voice_1e_8s.pth", "voice.index", "G_8.pth", "D_8.pth",
             "voice_2e_16s.pth", "G_16.pth", "D_16.pth")
    entries = []
    for number, name in enumerate(names, start=1):
        asset = outputs / name
        asset.write_bytes(name.encode())
        entry = {"id": f"{number:032x}", "name": name, "path": asset.relative_to(task).as_posix(),
                 "size": asset.stat().st_size, "sha256": sha256_file(asset), "ready": True,
                 "kind": "output", "job_id": train_id}
        store.add_or_update_file(tid, entry)
        entries.append(entry)
    store.update_job(tid, train_id, outputs=entries)
    keep = [file["id"] for file in entries[:4]]
    remove = [file["id"] for file in entries[4:]]
    wrong = outputs / names[-1]
    wrong.write_bytes(b"changed")
    with pytest.raises(ValueError, match="确认清单"):
        store.clean_checkpoints(tid, cleanup_id, keep, remove, confirmed_by="luckyrichor")
    assert all((outputs / name).is_file() for name in names)

    wrong.write_bytes(names[-1].encode())
    irrelevant = outputs / "comparison.wav"
    irrelevant.write_bytes(b"preserve")
    receipt, = store.clean_checkpoints(tid, cleanup_id, keep, remove, confirmed_by="luckyrichor")
    audit = json.loads(receipt.read_text(encoding="utf-8"))
    assert audit["bytes"] == sum(file["size"] for file in entries[4:])
    assert audit["kept"] == names[0]
    assert all((outputs / name).is_file() for name in names[:4])
    assert not any((outputs / name).exists() for name in names[4:])
    assert irrelevant.is_file()
    assert set(item["id"] for item in store.load(tid)["files"]) == set(keep)
