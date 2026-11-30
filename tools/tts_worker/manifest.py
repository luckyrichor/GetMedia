"""Durable task/job manifests on the Windows worker.

The server owns the API objects, but the worker must be able to reconstruct
them after a crash without contacting the server.  Every task folder therefore
contains a ``task.json``; every job contains ``job.json`` plus ``log.txt`` and
``output/``.  Reads validate ids, relative paths and links; invalid manifests
are skipped rather than trusted.
"""

from __future__ import annotations

import os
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
    if kind not in ("separate", "convert", "train"):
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
