"""Durable task/job manifests on the Windows worker.

The server owns the API objects, but the worker must be able to reconstruct
them after a crash without contacting the server.  Every task folder therefore
contains a ``task.json``; every job contains ``job.json`` plus ``log.txt`` and
``output/``.  Reads validate ids, relative paths and links; invalid manifests
are skipped rather than trusted.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Iterable

from .paths import (
    PathSafetyError,
    assert_chain_safe,
    atomic_write_json,
    ensure_dir,
    is_reparse_point,
    read_json,
    remove_tree,
    resolve_transfer_path,
    resolve_under,
    sanitize_component,
    sanitize_filename,
    task_folder_name,
    validate_job_id,
    validate_task_id,
    validate_transfer_relpath,
)

SCHEMA = 1
ACTIVE_JOB_STATUSES = frozenset({"queued", "preparing", "running", "uploading_result"})
TERMINAL_JOB_STATUSES = frozenset({"succeeded", "failed", "cancelled", "interrupted"})
JOB_STATUSES = ACTIVE_JOB_STATUSES | TERMINAL_JOB_STATUSES

# The goal pipeline reuses the same queue and lease as the three original job
# kinds.  They are listed here so a manifest written before a restart (or sent
# back as inventory) is still accepted instead of being silently skipped.
PIPELINE_JOB_KINDS = frozenset({
    "separate_vocals",
    "remove_backing",
    "remove_reverb",
    "preview_clip",
    "convert",
    "mix",
})
LEGACY_JOB_KINDS = frozenset({"separate", "convert", "train"})
JOB_KINDS = LEGACY_JOB_KINDS | PIPELINE_JOB_KINDS

# Run snapshots live next to task.json as ``runs/<run uuid>.json``.  They are a
# durable mirror of the server's Run/Step/decision state, used only when the
# server index is lost.  Everything below one task folder stays inside it.
RUN_SCHEMA = 1
RUN_STATUSES = frozenset({"queued", "running", "paused", "waiting_user",
                          "succeeded", "failed", "cancelled", "interrupted"})
STEP_STATUSES = frozenset({"pending", "queued", "running", "waiting_user",
                           "succeeded", "failed", "skipped", "cancelled", "interrupted"})
SNAPSHOT_MAX_STEPS = 32
SNAPSHOT_MAX_BYTES = 512 * 1024
_RUN_ID = re.compile(r"^[0-9a-f]{32}$")
_HEX_ID = re.compile(r"^[0-9a-f]{8,64}$")


class ManifestError(ValueError):
    """A manifest exists but cannot be trusted."""


def now_epoch() -> int:
    return int(time.time())


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    if result != result:  # NaN
        return None
    return max(0.0, min(100.0, result))


def default_file_path(file_id: str, name: str, *, kind: str = "input", job_id: str | None = None) -> str:
    filename = f"{sanitize_component(file_id, fallback='file', max_len=32)}__{sanitize_filename(name, max_len=48)}"
    if kind == "input":
        return f"input/{filename}"
    if not job_id:
        raise ManifestError("output file requires a job id")
    return f"jobs/{validate_job_id(job_id)}/output/{filename}"


def normalize_file(raw: dict[str, Any], *, job_id: str | None = None) -> dict[str, Any]:
    file_id = str(raw.get("id") or "").strip().lower()
    if not file_id:
        raise ManifestError("file id is required")
    name = str(raw.get("name") or file_id)
    kind = str(raw.get("kind") or "input")
    if kind not in ("input", "output"):
        raise ManifestError(f"invalid file kind: {kind}")
    rel = raw.get("path") or default_file_path(
        file_id, name, kind=kind, job_id=job_id or raw.get("job_id")
    )
    pure = validate_transfer_relpath(str(rel))
    result = {
        "id": file_id,
        "name": name,
        "path": pure.as_posix(),
        "size": max(0, _as_int(raw.get("size"), 0)),
        "sha256": str(raw.get("sha256") or "").lower(),
        "ready": bool(raw.get("ready", False)),
        "kind": kind,
        "job_id": (str(raw.get("job_id")) if raw.get("job_id") else job_id),
        "staged": bool(raw.get("staged", False)),
    }
    if result["job_id"]:
        result["job_id"] = validate_job_id(result["job_id"])
    return result


def normalize_job(raw: dict[str, Any], *, task_id: str) -> dict[str, Any]:
    job_id = validate_job_id(raw.get("id", ""))
    status = str(raw.get("status") or "queued")
    if status not in JOB_STATUSES:
        raise ManifestError(f"invalid job status: {status}")
    kind = str(raw.get("kind") or "")
    if kind not in JOB_KINDS:
        raise ManifestError(f"invalid job kind: {kind}")
    inputs = [str(item).lower() for item in (raw.get("input_ids") or []) if str(item)]
    outputs = [normalize_file(item, job_id=job_id) for item in (raw.get("outputs") or [])]
    result = {
        "id": job_id,
        "task_id": validate_task_id(task_id),
        "kind": kind,
        "status": status,
        "progress": _as_float(raw.get("progress")),
        "phase": str(raw.get("phase") or ""),
        "created_at": _as_int(raw.get("created_at"), now_epoch()),
        "started_at": raw.get("started_at"),
        "ended_at": raw.get("ended_at"),
        "error": raw.get("error"),
        "params": dict(raw.get("params") or {}),
        "input_ids": inputs,
        "outputs": outputs,
        "cancel_requested": bool(raw.get("cancel_requested", False)),
        "report_pending": bool(raw.get("report_pending", False)),
    }
    for key in ("started_at", "ended_at"):
        if result[key] is not None:
            result[key] = _as_int(result[key])
    return result


def validate_run_id(run_id: Any) -> str:
    value = str(run_id or "").strip().lower()
    if not _RUN_ID.fullmatch(value):
        raise ManifestError(f"invalid run id: {run_id!r}")
    return value


def _hex_id(value: Any, field: str) -> str:
    text = str(value or "").strip().lower()
    if not _HEX_ID.fullmatch(text):
        raise ManifestError(f"invalid {field}: {value!r}")
    return text


def _hex_list(value: Any, field: str, limit: int) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > limit:
        raise ManifestError(f"invalid {field} list")
    return [_hex_id(item, field) for item in value]


def _bounded_int(value: Any, *, low: int, high: int, field: str) -> int:
    if isinstance(value, bool):
        raise ManifestError(f"invalid {field}")
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ManifestError(f"invalid {field}") from None
    if not low <= number <= high:
        raise ManifestError(f"invalid {field}")
    return number


def normalize_run_snapshot(raw: dict[str, Any], *, task_id: str | None = None) -> dict[str, Any]:
    """Validate a server Run snapshot before it touches ``runs/<uuid>.json``.

    Only ids, statuses and bounded JSON values are accepted; there is no path
    field anywhere in the payload, so a snapshot can never address a file.
    """
    if not isinstance(raw, dict):
        raise ManifestError("run snapshot must be an object")
    if _as_int(raw.get("schema"), 0) != RUN_SCHEMA:
        raise ManifestError("unsupported run snapshot schema")
    run = raw.get("run")
    if not isinstance(run, dict):
        raise ManifestError("run snapshot is missing run data")
    run_id = validate_run_id(run.get("id"))
    try:
        reported_task = validate_task_id(run.get("task_id"))
        expected_task = validate_task_id(task_id) if task_id is not None else reported_task
    except PathSafetyError as exc:
        raise ManifestError("invalid run snapshot task id") from exc
    if reported_task != expected_task:
        raise ManifestError("run snapshot task mismatch")
    version = _bounded_int(raw.get("version", run.get("version")), low=0, high=2_000_000_000,
                           field="run version")
    status = str(run.get("status") or "")
    if status not in RUN_STATUSES:
        raise ManifestError(f"invalid run status: {status}")
    target = str(run.get("target") or "")
    preset = str(run.get("preset") or "")
    gate = run.get("gate_enabled", True)
    if not isinstance(gate, bool):
        raise ManifestError("invalid gate flag")
    inputs = _hex_list(run.get("input_ids"), "input id", 1)
    if len(inputs) != 1:
        raise ManifestError("run snapshot needs exactly one input")
    params = run.get("params") or {}
    if not isinstance(params, dict):
        raise ManifestError("invalid run params")
    created = _bounded_int(run.get("created_at", 0), low=0, high=4_000_000_000, field="created_at")
    updated = _bounded_int(run.get("updated_at", created), low=0, high=4_000_000_000, field="updated_at")
    raw_steps = run.get("steps")
    if not isinstance(raw_steps, list) or not 1 <= len(raw_steps) <= SNAPSHOT_MAX_STEPS:
        raise ManifestError("invalid run step list")
    steps: list[dict[str, Any]] = []
    positions: set[int] = set()
    kinds: set[str] = set()
    step_ids: set[str] = set()
    for item in raw_steps:
        if not isinstance(item, dict):
            raise ManifestError("invalid run step")
        step_id = _hex_id(item.get("id"), "step id")
        kind = str(item.get("kind") or "")
        if kind not in PIPELINE_JOB_KINDS:
            raise ManifestError(f"invalid step kind: {kind}")
        position = _bounded_int(item.get("position"), low=0, high=SNAPSHOT_MAX_STEPS - 1,
                                field="step position")
        step_status = str(item.get("status") or "")
        if step_status not in STEP_STATUSES:
            raise ManifestError(f"invalid step status: {step_status}")
        if step_id in step_ids or kind in kinds or position in positions:
            raise ManifestError("duplicate run step")
        step_params = item.get("params") or {}
        if not isinstance(step_params, dict):
            raise ManifestError("invalid step params")
        job_id = item.get("job_id")
        if job_id is not None:
            job_id = _hex_id(job_id, "job id")
        decision = item.get("decision")
        if decision is not None:
            decision = str(decision)[:16] or None
        error = item.get("error")
        if error is not None:
            error = str(error)[:2000] or None
        step_created = _bounded_int(item.get("created_at", created), low=0, high=4_000_000_000,
                                    field="step created_at")
        step_updated = _bounded_int(item.get("updated_at", step_created), low=0,
                                    high=4_000_000_000, field="step updated_at")
        steps.append({
            "id": step_id, "kind": kind, "position": position, "status": step_status,
            "params": step_params,
            "input_ids": _hex_list(item.get("input_ids"), "input id", 16),
            "output_ids": _hex_list(item.get("output_ids"), "output id", 32),
            "job_id": job_id, "error": error, "decision": decision,
            "created_at": step_created, "updated_at": step_updated,
        })
        step_ids.add(step_id)
        kinds.add(kind)
        positions.add(position)
    snapshot = {
        "schema": RUN_SCHEMA, "run_id": run_id, "task_id": expected_task, "version": version,
        "run": {
            "id": run_id, "task_id": expected_task, "target": target[:16], "preset": preset[:16],
            "status": status, "gate_enabled": gate, "input_ids": inputs, "params": params,
            "error": (str(run.get("error"))[:2000] or None) if run.get("error") is not None else None,
            "created_at": created, "updated_at": updated, "steps": steps,
        },
    }
    if len(json.dumps(snapshot, ensure_ascii=False).encode("utf-8")) > SNAPSHOT_MAX_BYTES:
        raise ManifestError("run snapshot is too large")
    return snapshot


class TaskStore:
    def __init__(self, tasks_dir: Path):
        self.tasks_dir = Path(tasks_dir)
        self._lock = threading.RLock()

    # ---- lookup ------------------------------------------------------------
    def _task_dirs(self) -> list[Path]:
        if not self.tasks_dir.is_dir():
            return []
        result: list[Path] = []
        for entry in sorted(self.tasks_dir.iterdir()):
            if is_reparse_point(entry) or not entry.is_dir():
                continue
            result.append(entry)
        return result

    def find_dir(self, task_id: str) -> Path | None:
        task_id = validate_task_id(task_id)
        suffix = f"-{task_id}"
        for entry in self._task_dirs():
            if entry.name.lower().endswith(suffix):
                return entry
        return None

    def task_dir(self, task_id: str, name: str = "task") -> Path:
        existing = self.find_dir(task_id)
        if existing is not None:
            return existing
        path = self.tasks_dir / task_folder_name(name, task_id)
        ensure_dir(path)
        return path

    def list_tasks(self) -> list[dict[str, Any]]:
        tasks: list[dict[str, Any]] = []
        for entry in self._task_dirs():
            manifest = read_json(entry / "task.json")
            if not isinstance(manifest, dict):
                continue
            try:
                tasks.append(self._validate_task(manifest, expected_dir=entry))
            except (ManifestError, PathSafetyError):
                continue
        return tasks

    def load(self, task_id: str) -> dict[str, Any] | None:
        entry = self.find_dir(task_id)
        if entry is None:
            return None
        manifest = read_json(entry / "task.json")
        if not isinstance(manifest, dict):
            return None
        try:
            return self._validate_task(manifest, expected_dir=entry)
        except (ManifestError, PathSafetyError):
            return None

    def _validate_task(self, raw: dict[str, Any], *, expected_dir: Path | None = None) -> dict[str, Any]:
        task_id = validate_task_id(str(raw.get("id") or ""))
        name = str(raw.get("name") or "task")
        if expected_dir is not None:
            if is_reparse_point(expected_dir):
                raise ManifestError("task directory is a reparse point")
            if not expected_dir.name.lower().endswith(f"-{task_id}"):
                raise ManifestError("task directory/id mismatch")
        files = [normalize_file(item) for item in (raw.get("files") or [])]
        jobs = [normalize_job(item, task_id=task_id) for item in (raw.get("jobs") or [])]
        return {
            "id": task_id,
            "name": name,
            "created_at": _as_int(raw.get("created_at"), now_epoch()),
            "files": files,
            "jobs": jobs,
            "status": str(raw.get("status") or "queued"),
            "schema": _as_int(raw.get("schema"), SCHEMA),
            "updated_at": _as_int(raw.get("updated_at"), now_epoch()),
        }

    # ---- create/update -----------------------------------------------------
    def upsert_task(self, raw: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            task = self._validate_task(raw)
            directory = self.task_dir(task["id"], task["name"])
            ensure_dir(directory / "input")
            task["updated_at"] = now_epoch()
            atomic_write_json(directory / "task.json", task)
            return task

    def save(self, task: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            task = self._validate_task(task)
            directory = self.task_dir(task["id"], task["name"])
            task["status"] = self.compute_status(task)
            task["updated_at"] = now_epoch()
            atomic_write_json(directory / "task.json", task)
            return task

    def create_task(self, task_id: str, name: str) -> dict[str, Any]:
        return self.upsert_task(
            {
                "id": validate_task_id(task_id),
                "name": str(name or "task"),
                "created_at": now_epoch(),
                "files": [],
                "jobs": [],
                "status": "queued",
            }
        )

    def add_or_update_file(self, task_id: str, raw: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            task = self._require(task_id)
            job_id = raw.get("job_id")
            entry = normalize_file(raw, job_id=str(job_id) if job_id else None)
            existing = next((item for item in task["files"] if item["id"] == entry["id"]), None)
            if existing is None:
                task["files"].append(entry)
            else:
                existing.update(entry)
            self.save(task)
            return entry

    def update_file(self, task_id: str, file_id: str, **changes: Any) -> dict[str, Any]:
        with self._lock:
            task = self._require(task_id)
            for item in task["files"]:
                if item["id"] == file_id:
                    item.update(changes)
                    normalized = normalize_file(item)
                    item.update(normalized)
                    self.save(task)
                    return item
            raise ManifestError(f"unknown file: {file_id}")

    def add_or_update_job(self, task_id: str, raw: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            task = self._require(task_id)
            job = normalize_job(raw, task_id=task_id)
            existing = next((item for item in task["jobs"] if item["id"] == job["id"]), None)
            if existing is None:
                task["jobs"].append(job)
            else:
                existing.update(job)
            self.save(task)
            directory = self.job_dir(task_id, job["id"], create=True)
            atomic_write_json(directory / "job.json", job)
            return job

    def update_job(self, task_id: str, job_id: str, **changes: Any) -> dict[str, Any]:
        with self._lock:
            task = self._require(task_id)
            current = None
            for item in task["jobs"]:
                if item["id"] == job_id:
                    current = item
                    break
            if current is None:
                raise ManifestError(f"unknown job: {job_id}")
            current.update(changes)
            normalized = normalize_job(current, task_id=task_id)
            current.clear()
            current.update(normalized)
            self.save(task)
            directory = self.job_dir(task_id, job_id, create=True)
            atomic_write_json(directory / "job.json", normalized)
            return normalized

    def find_file(self, task: dict[str, Any], file_id: str) -> dict[str, Any] | None:
        return next((item for item in task.get("files", []) if item["id"] == file_id), None)

    def find_job(self, task: dict[str, Any], job_id: str) -> dict[str, Any] | None:
        return next((item for item in task.get("jobs", []) if item["id"] == job_id), None)

    def _require(self, task_id: str) -> dict[str, Any]:
        task = self.load(task_id)
        if task is None:
            raise ManifestError(f"unknown task: {task_id}")
        return task

    # ---- locations ---------------------------------------------------------
    def job_dir(self, task_id: str, job_id: str, *, create: bool = False) -> Path:
        task_dir = self.find_dir(task_id)
        if task_dir is None:
            raise ManifestError(f"unknown task: {task_id}")
        path = task_dir / "jobs" / validate_job_id(job_id)
        if create:
            ensure_dir(path / "output")
        assert_chain_safe(task_dir, path)
        return path

    def resolve_file(self, task: dict[str, Any], file_id: str) -> Path:
        entry = self.find_file(task, file_id)
        if entry is None:
            raise ManifestError(f"unknown file: {file_id}")
        task_dir = self.find_dir(task["id"])
        if task_dir is None:
            raise ManifestError(f"unknown task folder: {task['id']}")
        return resolve_transfer_path(task_dir, entry["path"])

    # ---- run snapshots -----------------------------------------------------
    def runs_dir(self, task_id: str, *, create: bool = False) -> Path:
        task_dir = self.find_dir(task_id)
        if task_dir is None:
            raise ManifestError(f"unknown task: {task_id}")
        path = task_dir / "runs"
        assert_chain_safe(task_dir, path)
        if create:
            ensure_dir(path)
        return path

    def save_run_snapshot(self, raw: dict[str, Any], *, task_id: str | None = None) -> dict[str, Any]:
        """Persist one snapshot atomically; never let a stale version win.

        Returns the version that is now on disk.  A snapshot whose version is
        not newer than the existing file is acknowledged but not rewritten.
        """
        snapshot = normalize_run_snapshot(raw, task_id=task_id)
        directory = self.runs_dir(snapshot["task_id"], create=True)
        path = resolve_under(directory, f"{snapshot['run_id']}.json")
        with self._lock:
            existing = read_json(path)
            if isinstance(existing, dict):
                try:
                    current = normalize_run_snapshot(existing, task_id=snapshot["task_id"])
                except (ManifestError, PathSafetyError):
                    current = None
                if current is not None and current["version"] >= snapshot["version"]:
                    return {"run_id": current["run_id"], "task_id": current["task_id"],
                            "version": current["version"], "saved": False}
            atomic_write_json(path, snapshot)
        return {"run_id": snapshot["run_id"], "task_id": snapshot["task_id"],
                "version": snapshot["version"], "saved": True}

    def save_run_snapshot_payload(self, raw: dict[str, Any]) -> dict[str, Any]:
        snapshot = normalize_run_snapshot(raw)
        return self.save_run_snapshot(snapshot, task_id=snapshot["task_id"])

    def load_run_snapshots(self, task_id: str) -> list[dict[str, Any]]:
        directory = self.runs_dir(task_id)
        if not directory.is_dir():
            return []
        result: list[dict[str, Any]] = []
        for entry in sorted(directory.iterdir()):
            if is_reparse_point(entry) or not entry.is_file() or entry.suffix.lower() != ".json":
                continue
            try:
                snapshot = normalize_run_snapshot(read_json(entry), task_id=task_id)
            except (ManifestError, PathSafetyError):
                continue
            if entry.stem.lower() != snapshot["run_id"]:
                continue
            result.append(snapshot)
        return result

    # ---- status/inventory --------------------------------------------------
    @staticmethod
    def compute_status(task: dict[str, Any]) -> str:
        jobs = task.get("jobs") or []
        statuses = [job.get("status") for job in jobs]
        if any(status in ("preparing", "running", "uploading_result") for status in statuses):
            return "running"
        if any(status == "queued" for status in statuses):
            return "queued"
        if any(status == "failed" for status in statuses):
            return "failed"
        if any(status == "cancelled" for status in statuses):
            return "cancelled"
        if any(status == "interrupted" for status in statuses):
            return "interrupted"
        if statuses and all(status == "succeeded" for status in statuses):
            return "succeeded"
        return str(task.get("status") or "queued")

    def inventory(self) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for task in self.list_tasks():
            task = dict(task)
            task["status"] = self.compute_status(task)
            task.pop("schema", None)
            task.pop("updated_at", None)
            # Older servers ignore the extra key; new servers rebuild Runs from it.
            task["runs"] = self.load_run_snapshots(task["id"])
            result.append(task)
        return result

    def recover_interrupted(self) -> list[str]:
        """Mark jobs that were active when the worker died as interrupted.

        A job is never silently restarted: the server sees ``interrupted`` in
        the next inventory/finish and the user has to queue it again.
        """

        changed: list[str] = []
        stamp = now_epoch()
        with self._lock:
            for task in self.list_tasks():
                touched = False
                for job in task["jobs"]:
                    if job["status"] in ("preparing", "running", "uploading_result"):
                        job["status"] = "interrupted"
                        job["ended_at"] = stamp
                        job["phase"] = "interrupted"
                        job["error"] = "worker restarted before the job finished"
                        job["report_pending"] = True
                        touched = True
                        changed.append(job["id"])
                        directory = self.job_dir(task["id"], job["id"])
                        try:
                            atomic_write_json(directory / "job.json", job)
                        except OSError:
                            pass
                if touched:
                    self.save(task)
        return changed

    # ---- deletion ----------------------------------------------------------
    def job_references(self, task: dict[str, Any], file_id: str) -> list[dict[str, Any]]:
        result = []
        for job in task.get("jobs", []):
            if file_id in (job.get("input_ids") or []) or any(
                item["id"] == file_id for item in (job.get("outputs") or [])
            ):
                result.append(job)
        return result

    def delete_file(self, task_id: str, file_id: str) -> None:
        with self._lock:
            task = self._require(task_id)
            entry = self.find_file(task, file_id)
            if entry is None:
                return
            blocking = [
                job
                for job in self.job_references(task, file_id)
                if job["status"] in ACTIVE_JOB_STATUSES
            ]
            if blocking:
                raise ManifestError("file is used by an active job")
            path = self.resolve_file(task, file_id)
            if path.exists():
                if is_reparse_point(path):
                    raise PathSafetyError(f"refusing to delete reparse point: {path}")
                path.unlink()
            task["files"] = [item for item in task["files"] if item["id"] != file_id]
            self.save(task)

    def delete_task(self, task_id: str) -> None:
        with self._lock:
            task = self._require(task_id)
            if any(job["status"] in ACTIVE_JOB_STATUSES for job in task["jobs"]):
                raise ManifestError("task has an active job")
            directory = self.find_dir(task_id)
            if directory is not None:
                remove_tree(directory, base=self.tasks_dir)


def build_task_payload(
    task_id: str,
    name: str,
    *,
    created_at: int | None = None,
    files: Iterable[dict[str, Any]] = (),
    jobs: Iterable[dict[str, Any]] = (),
    status: str = "queued",
) -> dict[str, Any]:
    return {
        "id": validate_task_id(task_id),
        "name": str(name),
        "created_at": _as_int(created_at, now_epoch()),
        "files": list(files),
        "jobs": list(jobs),
        "status": status,
        "schema": SCHEMA,
        "updated_at": now_epoch(),
    }


def ensure_job_layout(store: TaskStore, task_id: str, job_id: str) -> Path:
    directory = store.job_dir(task_id, job_id, create=True)
    ensure_dir(directory / "output")
    _ = (directory / "log.txt")
    return directory


def safe_rmtree_child(parent: Path, child: Path) -> None:
    """Remove one known child, never traversing a reparse point."""

    parent = Path(os.path.abspath(parent))
    child = Path(os.path.abspath(child))
    assert_chain_safe(parent, child)
    if not child.exists():
        return
    if is_reparse_point(child):
        raise PathSafetyError(f"refusing to delete reparse point: {child}")
    if child.is_dir():
        shutil.rmtree(child)
    else:
        child.unlink()
