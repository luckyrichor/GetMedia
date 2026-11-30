"""Filesystem safety helpers shared by every worker component.

Rules enforced here:

* A task lives in ``<tasks>/task-<task id>``.  The id is opaque; the display
  name is stored inside ``task.json`` and never used for the folder.  Legacy
  folders named ``<slug>-<task id>`` are still discovered by their suffix.
* Uploaded/restored files use one of two POSIX-relative shapes:
  ``input/<name>`` or ``jobs/<job id>/output/<name>``.  Backslashes, drive
  letters, empty segments, ``.``/``..`` and Windows reserved names are
  rejected before a path ever reaches the filesystem.
* Every existing component between a trusted base directory and a target is
  checked for symlinks and Windows reparse points.  Junctions and symlinks are
  never followed.
* Writes go through a same-directory temporary file and ``os.replace`` so a
  crash cannot leave a half-written manifest.

The module must stay importable on Linux (CI runs the unit tests there); all
Windows-only branches are guarded by ``os.name``.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import unicodedata
import time
from pathlib import Path, PurePosixPath
from typing import Any

FILE_ATTRIBUTE_REPARSE_POINT = 0x0400

_WINDOWS_BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WINDOWS_RESERVED = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
_SAFE_REL_PATH = re.compile(r"^[A-Za-z0-9._ -]+$")
_TASK_ID = re.compile(r"^[0-9a-f]{8,64}$")
_JOB_ID = re.compile(r"^[0-9a-f]{8,64}$")


class PathSafetyError(ValueError):
    """Raised when a path is not safely contained by the worker root."""


def is_windows() -> bool:
    return os.name == "nt"


def _strip_unicode(value: str) -> str:
    return unicodedata.normalize("NFKC", value)


def sanitize_component(value: str, *, fallback: str = "item", max_len: int = 80) -> str:
    """Return a single safe filename/folder component.

    The result never contains a separator, a trailing dot/space, a control
    character, or a Windows device name.  Unicode letters are preserved; only
    characters Windows rejects are replaced.
    """

    text = _strip_unicode(str(value or ""))
    text = _WINDOWS_BAD_CHARS.sub("_", text)
    text = "".join(ch if ch.isprintable() else "_" for ch in text)
    text = re.sub(r"\s+", " ", text).strip(" .")
    text = text[:max_len].strip(" .")
    if not text:
        text = fallback
    stem = text.split(".", 1)[0].upper()
    if stem in _WINDOWS_RESERVED:
        text = f"_{text}"
    return text


def sanitize_filename(value: str, *, fallback: str = "file", max_len: int = 140) -> str:
    """Sanitize a user-visible file name while keeping its extension."""

    text = _strip_unicode(str(value or "")).replace("\\", "_").replace("/", "_")
    suffix = ""
    if "." in text:
        stem, ext = text.rsplit(".", 1)
        if 0 < len(ext) <= 10 and _SAFE_REL_PATH.match(ext):
            suffix = "." + ext
            text = stem
    stem = sanitize_component(text, fallback=fallback, max_len=max_len - len(suffix))
    if suffix and not stem.lower().endswith(suffix.lower()):
        return f"{stem}{suffix}"
    return stem


def clean_display_name(value: str, *, max_len: int = 120) -> str:
    """Human-readable task/model name; never used directly as a path."""

    text = _strip_unicode(str(value or "")).strip()
    text = "".join(ch for ch in text if ch.isprintable())
    return text[:max_len] or "未命名"


def validate_task_id(task_id: str) -> str:
    value = str(task_id or "").strip().lower()
    if not _TASK_ID.fullmatch(value):
        raise PathSafetyError(f"invalid task id: {task_id!r}")
    return value


def validate_job_id(job_id: str) -> str:
    value = str(job_id or "").strip().lower()
    if not _JOB_ID.fullmatch(value):
        raise PathSafetyError(f"invalid job id: {job_id!r}")
    return value


def task_folder_name(name: str, task_id: str) -> str:
    """Stable ASCII folder name: ``task-<uuid>``.

    The display name is stored only in ``task.json`` so renaming a task never
    moves files.  Legacy folders keep their old ``<slug>-<uuid>`` names; the
    store finds both shapes by the ``-<uuid>`` suffix.
    """

    del name  # kept in the signature for callers that still pass the display name
    return f"task-{validate_task_id(task_id)}"


def is_reparse_point(path: Path) -> bool:
    """True for symlinks and Windows reparse points (junctions included)."""

    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    attrs = getattr(st, "st_file_attributes", 0)
    return bool(int(attrs) & FILE_ATTRIBUTE_REPARSE_POINT)


def assert_chain_safe(base: Path, target: Path) -> None:
    """Reject any symlink/reparse component from ``base`` down to ``target``.

    ``base`` itself must exist and must not be a reparse point.  Missing final
    components are allowed (they are about to be created by the worker).
    """

    base = Path(os.path.abspath(base))
    target = Path(os.path.abspath(target))
    try:
        common = Path(os.path.commonpath([str(base), str(target)]))
    except ValueError as exc:  # different drives on Windows
        raise PathSafetyError(f"path is on a different drive: {target}") from exc
    if os.path.normcase(str(common)) != os.path.normcase(str(base)):
        raise PathSafetyError(f"path escapes base: {target}")
    if is_reparse_point(base):
        raise PathSafetyError(f"base is a reparse point: {base}")

    rel = target.relative_to(base)
    current = base
    for part in rel.parts:
        current = current / part
        if not current.exists():
            continue
        if is_reparse_point(current):
            raise PathSafetyError(f"reparse point is not allowed: {current}")
        if current != target and not current.is_dir():
            raise PathSafetyError(f"not a directory: {current}")


def resolve_under(base: Path, *parts: str) -> Path:
    """Join untrusted parts below ``base`` and verify containment and links."""

    base = Path(os.path.abspath(base))
    if not parts:
        raise PathSafetyError("empty relative path")
    target = base.joinpath(*parts)
    assert_chain_safe(base, target)
    return target


def validate_transfer_relpath(value: str) -> PurePosixPath:
    """Validate a POSIX-relative path received from the server.

    Only ``input/...`` and ``jobs/<id>/output/...`` are accepted.  The result
    is a ``PurePosixPath``; callers must still resolve it below the task root
    with :func:`resolve_under`.
    """

    raw = str(value or "")
    if not raw or "\x00" in raw:
        raise PathSafetyError("empty path")
    if "\\" in raw or ":" in raw:
        raise PathSafetyError(f"illegal character in path: {raw!r}")
    if raw.startswith("/"):
        raise PathSafetyError(f"absolute path is not allowed: {raw!r}")
    if len(raw) > 1024:
        raise PathSafetyError("path is too long")
    parts = raw.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise PathSafetyError(f"illegal path segment: {raw!r}")
    for part in parts:
        if part != part.strip() or part.endswith("."):
            raise PathSafetyError(f"illegal path segment: {part!r}")
        if _WINDOWS_BAD_CHARS.search(part) or len(part) > 128:
            raise PathSafetyError(f"illegal path segment: {part!r}")
        if unicodedata.normalize("NFKC", part.split(".", 1)[0]).rstrip().upper() in _WINDOWS_RESERVED:
            raise PathSafetyError(f"reserved path segment: {part!r}")

    if parts[0] == "input" and len(parts) >= 2:
        return PurePosixPath(*parts)
    if (
        parts[0] == "jobs"
        and len(parts) >= 4
        and parts[2] == "output"
    ):
        validate_job_id(parts[1])
        return PurePosixPath(*parts)
    raise PathSafetyError(f"path is outside input/output: {raw!r}")


def resolve_transfer_path(task_dir: Path, relpath: str) -> Path:
    pure = validate_transfer_relpath(relpath)
    return resolve_under(task_dir, *pure.parts)


def ensure_dir(path: Path) -> Path:
    """Create a directory (and parents) while refusing reparse components."""

    path = Path(os.path.abspath(path))
    missing: list[Path] = []
    current = path
    while not current.exists():
        missing.append(current)
        parent = current.parent
        if parent == current:
            break
        current = parent
    if current.exists() and is_reparse_point(current):
        raise PathSafetyError(f"reparse point is not allowed: {current}")
    for item in reversed(missing):
        try:
            item.mkdir()
        except FileExistsError:
            pass
        if is_reparse_point(item):
            raise PathSafetyError(f"reparse point is not allowed: {item}")
    if not path.is_dir():
        raise PathSafetyError(f"not a directory: {path}")
    return path


def atomic_write_bytes(path: Path, data: bytes) -> None:
    path = Path(path)
    ensure_dir(path.parent)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        replace_file(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def atomic_write_json(path: Path, payload: Any) -> None:
    data = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8")
    atomic_write_bytes(path, data + b"\n")


def read_json(path: Path, *, default: Any = None) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def sha256_file(path: Path, *, chunk: int = 1024 * 1024, cancel: Any = None) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            if cancel is not None and cancel.is_set():
                raise InterruptedError("hashing cancelled")
            block = fh.read(chunk)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def file_size(path: Path) -> int:
    return int(os.path.getsize(path))


def copy_file_atomic(src: Path, dest: Path, *, max_bytes: int | None = None) -> int:
    """Copy a regular file without following symlinks; return bytes copied."""

    src = Path(src)
    if is_reparse_point(src) or not src.is_file():
        raise PathSafetyError(f"not a regular file: {src}")
    ensure_dir(dest.parent)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dest.name}.", dir=str(dest.parent))
    tmp = Path(tmp_name)
    total = 0
    try:
        with open(src, "rb") as rfh, os.fdopen(fd, "wb") as wfh:
            while True:
                block = rfh.read(1024 * 1024)
                if not block:
                    break
                total += len(block)
                if max_bytes is not None and total > max_bytes:
                    raise PathSafetyError(f"file exceeds limit: {src}")
                wfh.write(block)
            wfh.flush()
            os.fsync(wfh.fileno())
        replace_file(tmp, dest)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return total


def remove_tree(path: Path, *, base: Path) -> None:
    """Delete ``path`` only after verifying it is below ``base``.

    Reparse points are unlinked, never traversed, so a malicious junction
    cannot make the worker delete files outside the workspace.
    """

    target = Path(os.path.abspath(path))
    assert_chain_safe(Path(os.path.abspath(base)), target)
    if not target.exists():
        return
    if is_reparse_point(target):
        raise PathSafetyError(f"refusing to delete a reparse point: {target}")
    shutil.rmtree(target)


class WorkerLock:
    """An OS file lock releases automatically when the worker exits."""
    def __init__(self, path: Path):
        self.path = Path(path)
        self.stream = None

    def __enter__(self):
        ensure_dir(self.path.parent)
        assert_chain_safe(self.path.parent, self.path)
        self.stream = self.path.open("a+b")
        try:
            if is_windows():
                import msvcrt
                self.stream.seek(0)
                msvcrt.locking(self.stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self.stream.close()
            raise RuntimeError("another worker already holds the lock") from exc
        return self

    def __exit__(self, *_):
        self.stream.close()


def replace_file(source: Path, destination: Path) -> None:
    """Handle brief antivirus sharing violations without changing os.replace."""
    for retry in range(5):
        try:
            os.replace(source, destination)
            return
        except PermissionError:
            if not is_windows() or retry == 4:
                raise
            time.sleep(0.1)
