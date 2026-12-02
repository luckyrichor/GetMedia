"""Worker 侧 Run 快照：原子保存、版本比较、越界拒绝与 inventory 回传。"""
from __future__ import annotations

import copy
import json

import pytest

from tools.tts_worker.daemon import store_run_snapshots
from tools.tts_worker.manifest import (
    ManifestError,
    TaskStore,
    normalize_run_snapshot,
)
from tools.tts_worker.paths import PathSafetyError

TASK = "a" * 32
RUN = "b" * 32
STEP = "c" * 32
FILE = "d" * 32
JOB = "e" * 32


def _snapshot(*, version=2, status="queued", step_status="queued",
              run_id=RUN, task_id=TASK):
    return {
        "schema": 1,
        "version": version,
        "run": {
            "id": run_id, "task_id": task_id, "target": "cover", "preset": "standard",
            "status": status, "gate_enabled": True, "input_ids": [FILE],
            "params": {"convert": {"pitch": 1}},
            "error": None, "created_at": 1700000000, "updated_at": 1700000001,
            "steps": [{
                "id": STEP, "kind": "separate_vocals", "position": 0,
                "status": step_status, "params": {"model": "sep-generic"},
                "input_ids": [FILE], "output_ids": [], "job_id": JOB,
                "error": None, "decision": None,
                "created_at": 1700000000, "updated_at": 1700000001,
            }],
        },
    }


def _store(tmp_path):
    store = TaskStore(tmp_path / "tasks")
    store.create_task(TASK, "demo")
    return store


def test_save_load_and_inventory_round_trip(tmp_path):
    store = _store(tmp_path)
    saved = store.save_run_snapshot_payload(_snapshot())
    assert saved == {"run_id": RUN, "task_id": TASK, "version": 2, "saved": True}
    path = store.runs_dir(TASK) / f"{RUN}.json"
    assert path.is_file()
    assert json.loads(path.read_text(encoding="utf-8"))["version"] == 2

    loaded = store.load_run_snapshots(TASK)
    assert len(loaded) == 1
    assert loaded[0]["run_id"] == RUN
    assert loaded[0]["run"]["steps"][0]["decision"] is None

    inventory = store.inventory()
    assert inventory[0]["id"] == TASK
    assert inventory[0]["runs"][0]["version"] == 2
    # 任务清单本身仍只含一个作业，快照是单独目录，不污染 task.json。
    assert "runs" not in json.loads((store.find_dir(TASK) / "task.json").read_text(encoding="utf-8"))


def test_newer_version_wins_and_equal_version_is_not_rewritten(tmp_path):
    store = _store(tmp_path)
    store.save_run_snapshot_payload(_snapshot(version=3, status="running", step_status="running"))
    stale = store.save_run_snapshot_payload(_snapshot(version=2, status="succeeded",
                                                      step_status="succeeded"))
    assert stale["saved"] is False and stale["version"] == 3
    assert store.load_run_snapshots(TASK)[0]["version"] == 3
    assert store.load_run_snapshots(TASK)[0]["run"]["status"] == "running"

    same = store.save_run_snapshot_payload(_snapshot(version=3, status="failed",
                                                     step_status="failed"))
    assert same["saved"] is False and same["version"] == 3
    assert store.load_run_snapshots(TASK)[0]["run"]["status"] == "running"


def test_run_id_traversal_and_task_mismatch_are_rejected(tmp_path):
    store = _store(tmp_path)
    for bad_id in ("../evil", "..\\evil", "/etc/passwd", "0" * 31, "g" * 32, "abc"):
        with pytest.raises(ManifestError):
            store.save_run_snapshot_payload(_snapshot(run_id=bad_id))
    with pytest.raises(ManifestError):
        store.save_run_snapshot_payload(_snapshot(task_id="f" * 32))
    # 目录里只有合法任务与 runs，没有任何文件被写到任务目录之外。
    files = [path.relative_to(tmp_path).as_posix() for path in tmp_path.rglob("*.json")]
    assert files == ["tasks/task-" + TASK + "/task.json"]


def test_invalid_payload_fields_are_rejected(tmp_path):
    store = _store(tmp_path)
    bad_schema = _snapshot()
    bad_schema["schema"] = 99
    with pytest.raises(ManifestError):
        store.save_run_snapshot_payload(bad_schema)

    bad_status = _snapshot()
    bad_status["run"]["status"] = "exploded"
    with pytest.raises(ManifestError):
        store.save_run_snapshot_payload(bad_status)

    bad_step_status = _snapshot()
    bad_step_status["run"]["steps"][0]["status"] = "exploded"
    with pytest.raises(ManifestError):
        store.save_run_snapshot_payload(bad_step_status)

    duplicate = copy.deepcopy(_snapshot())
    duplicate["run"]["steps"].append(copy.deepcopy(duplicate["run"]["steps"][0]))
    with pytest.raises(ManifestError):
        store.save_run_snapshot_payload(duplicate)

    bad_position = _snapshot()
    bad_position["run"]["steps"][0]["position"] = 99
    with pytest.raises(ManifestError):
        store.save_run_snapshot_payload(bad_position)

    no_input = _snapshot()
    no_input["run"]["input_ids"] = []
    with pytest.raises(ManifestError):
        store.save_run_snapshot_payload(no_input)


def test_snapshot_with_unknown_task_is_not_written(tmp_path):
    store = _store(tmp_path)
    with pytest.raises(ManifestError):
        store.save_run_snapshot_payload(_snapshot(task_id="f" * 32))
    assert store.load_run_snapshots(TASK) == []


def test_store_run_snapshots_returns_acks_and_skips_invalid(tmp_path):
    store = _store(tmp_path)
    acks = store_run_snapshots(store, [_snapshot(), {"schema": 1}, None, _snapshot(version=5)])
    assert acks == [{"run_id": RUN, "version": 5}]
    assert store.load_run_snapshots(TASK)[0]["version"] == 5

    missing = copy.deepcopy(_snapshot(version=6))
    missing["run"]["task_id"] = "f" * 32
    assert store_run_snapshots(store, [missing]) == []
    assert store.load_run_snapshots(TASK)[0]["version"] == 5


def test_task_without_runs_still_inventories(tmp_path):
    store = _store(tmp_path)
    # 旧工作机写的任务目录没有 runs/，新 server 读到的 runs 应为空列表而不是报错。
    inventory = store.inventory()
    assert inventory[0]["runs"] == []


def test_snapshot_validation_is_pure_and_bounded():
    with pytest.raises(ManifestError):
        normalize_run_snapshot({"schema": 1, "version": 1, "run": {"id": RUN}})
    snap = normalize_run_snapshot(_snapshot())
    assert snap["run_id"] == RUN and snap["task_id"] == TASK
    huge = _snapshot()
    huge["run"]["params"] = {"blob": "x" * (600 * 1024)}
    with pytest.raises(ManifestError):
        normalize_run_snapshot(huge)
    anon = _snapshot()
    anon["run"]["id"] = "../evil"
    with pytest.raises((ManifestError, PathSafetyError)):
        normalize_run_snapshot(anon)
