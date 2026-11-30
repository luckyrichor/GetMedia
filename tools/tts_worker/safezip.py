"""Zip handling that cannot escape the target directory.

Used for pretrained/model archives.  The extractor is conservative:

* no absolute paths, drive letters, backslashes, ``..`` or empty segments;
* no symlinks, hardlinks, device files or encrypted entries;
* extension allow-list, per-entry/total/count limits and a compression-ratio
  guard (zip bombs);
* extraction happens in a sibling staging directory and is published with
  ``os.replace`` only after every entry passed validation.
"""

from __future__ import annotations

import os
import shutil
import stat
import tempfile
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Iterable

from .paths import (
    PathSafetyError,
    assert_chain_safe,
    ensure_dir,
    is_reparse_point,
    sanitize_filename,
)


class ZipSafetyError(PathSafetyError):
    """The archive is malformed, too large, or escapes its directory."""


@dataclass(frozen=True)
class ZipLimits:
    max_entries: int = 128
    max_entry_bytes: int = 2 * 1024**3
    max_total_bytes: int = 4 * 1024**3
    max_archive_bytes: int = 4 * 1024**3
    max_ratio: float = 250.0


AUDIO_EXTENSIONS = frozenset(
    {".wav", ".flac", ".mp3", ".ogg", ".m4a", ".aac", ".opus", ".wma", ".aiff", ".aif"}
)
MODEL_EXTENSIONS = frozenset(
    {".pth", ".pt", ".ckpt", ".index", ".onnx", ".bin", ".safetensors", ".json", ".yaml", ".yml"}
)


def _safe_member_name(name: str) -> PurePosixPath:
    raw = str(name or "")
    if not raw or "\x00" in raw:
        raise ZipSafetyError("empty zip member name")
    if "\\" in raw or ":" in raw:
        raise ZipSafetyError(f"illegal zip member name: {raw!r}")
    if raw.startswith("/"):
        raise ZipSafetyError(f"absolute zip member: {raw!r}")
    parts = [part for part in raw.split("/") if part not in ("", ".")]
    if any(part == ".." for part in parts):
        raise ZipSafetyError(f"zip member escapes: {raw!r}")
    if not parts:
        raise ZipSafetyError("empty zip member name")
    for part in parts:
        if part != part.strip() or part.endswith(".") or part.endswith(" "):
            raise ZipSafetyError(f"illegal zip member segment: {part!r}")
    return PurePosixPath(*parts)


def _is_symlink(info: zipfile.ZipInfo) -> bool:
    mode = (info.external_attr >> 16) & 0xFFFF
    return stat.S_ISLNK(mode)


def _is_regular(info: zipfile.ZipInfo) -> bool:
    if info.is_dir():
        return False
    mode = (info.external_attr >> 16) & 0xFFFF
    if mode == 0:
        return True  # typical Windows/zipfile-created entry
    return stat.S_ISREG(mode)


def _check_extension(name: str, allowed: Iterable[str]) -> None:
    suffix = PurePosixPath(name).suffix.lower()
    if suffix not in {ext.lower() for ext in allowed}:
        raise ZipSafetyError(f"file type is not allowed: {name}")


def extract_zip(
    archive: Path,
    dest: Path,
    *,
    allowed_extensions: Iterable[str] = MODEL_EXTENSIONS,
    limits: ZipLimits | None = None,
    base: Path | None = None,
) -> list[Path]:
    """Safely extract ``archive`` to a new ``dest`` directory.

    ``dest`` must not exist.  Returns extracted file paths (relative to
    ``dest``).  ``base`` defaults to ``dest.parent`` and is the containment
    root for links checks.
    """

    limits = limits or ZipLimits()
    archive = Path(archive)
    dest = Path(dest)
    if not archive.is_file() or is_reparse_point(archive):
        raise ZipSafetyError(f"not a regular archive: {archive}")
    if dest.exists() or dest.is_symlink():
        raise ZipSafetyError(f"destination already exists: {dest}")
    if archive.stat().st_size > limits.max_archive_bytes:
        raise ZipSafetyError("archive is too large")
    ensure_dir(dest.parent)
    containment = Path(os.path.abspath(base or dest.parent))
    assert_chain_safe(containment, dest)

    staging = dest.parent / f".{dest.name}.extract-{uuid.uuid4().hex}"
    extracted: list[Path] = []
    total = 0
    seen: set[str] = set()
    try:
        ensure_dir(staging)
        with zipfile.ZipFile(archive, "r") as zf:
            infos = zf.infolist()
            if len(infos) > limits.max_entries:
                raise ZipSafetyError("archive has too many entries")
            for info in infos:
                if info.flag_bits & 0x1:
                    raise ZipSafetyError(f"encrypted entry: {info.filename}")
                pure = _safe_member_name(info.filename)
                if info.is_dir():
                    target = staging.joinpath(*pure.parts)
                    assert_chain_safe(staging, target)
                    ensure_dir(target)
                    continue
                if _is_symlink(info) or not _is_regular(info):
                    raise ZipSafetyError(f"special file in archive: {info.filename}")
                _check_extension(info.filename, allowed_extensions)
                if info.file_size > limits.max_entry_bytes:
                    raise ZipSafetyError(f"entry is too large: {info.filename}")
                if info.file_size > 0 and info.compress_size > 0:
                    ratio = info.file_size / max(1, info.compress_size)
                    if ratio > limits.max_ratio:
                        raise ZipSafetyError(f"suspicious compression ratio: {info.filename}")
                key = str(pure).casefold()
                if key in seen:
                    raise ZipSafetyError(f"duplicate entry: {info.filename}")
                seen.add(key)

                target = staging.joinpath(*pure.parts)
                assert_chain_safe(staging, target)
                ensure_dir(target.parent)
                written = 0
                with zf.open(info, "r") as src, open(target, "xb") as out:
                    while True:
                        block = src.read(1024 * 1024)
                        if not block:
                            break
                        written += len(block)
                        total += len(block)
                        if written > limits.max_entry_bytes:
                            raise ZipSafetyError(f"entry grew beyond limit: {info.filename}")
                        if total > limits.max_total_bytes:
                            raise ZipSafetyError("archive expands beyond limit")
                        out.write(block)
                if written != info.file_size:
                    raise ZipSafetyError(f"truncated entry: {info.filename}")
                extracted.append(Path(*pure.parts))

        # A malicious archive can contain a file followed by a directory with
        # the same name; rejecting the whole archive avoids type-confusion.
        for item in extracted:
            if not (staging / item).is_file():
                raise ZipSafetyError(f"entry disappeared: {item}")
        os.replace(staging, dest)
        return extracted
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def create_zip(
    entries: Iterable[tuple[Path, str]],
    dest: Path,
    *,
    allowed_extensions: Iterable[str] = MODEL_EXTENSIONS,
    limits: ZipLimits | None = None,
) -> Path:
    """Create a deterministic zip from regular files only.

    ``entries`` is ``(source path, archive name)``.  The archive is written to
    a temporary sibling and published with ``os.replace``.
    """

    limits = limits or ZipLimits()
    dest = Path(dest)
    ensure_dir(dest.parent)
    staging = dest.parent / f".{dest.name}.create-{uuid.uuid4().hex}"
    total = 0
    used: set[str] = set()
    try:
        with zipfile.ZipFile(staging, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            count = 0
            for src, arcname in entries:
                count += 1
                if count > limits.max_entries:
                    raise ZipSafetyError("too many entries")
                src = Path(src)
                pure = _safe_member_name(arcname)
                _check_extension(str(pure), allowed_extensions)
                key = str(pure).casefold()
                if key in used:
                    raise ZipSafetyError(f"duplicate archive name: {arcname}")
                used.add(key)
                if not src.is_file() or is_reparse_point(src):
                    raise ZipSafetyError(f"not a regular file: {src}")
                size = src.stat().st_size
                if size > limits.max_entry_bytes:
                    raise ZipSafetyError(f"entry is too large: {src}")
                total += size
                if total > limits.max_total_bytes:
                    raise ZipSafetyError("archive exceeds total size limit")
                info = zipfile.ZipInfo(str(pure), date_time=(2020, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = (stat.S_IFREG | 0o644) << 16
                with open(src, "rb") as fh, zf.open(info, "w") as out:
                    while True:
                        block = fh.read(1024 * 1024)
                        if not block:
                            break
                        out.write(block)
        os.replace(staging, dest)
        return dest
    except BaseException:
        try:
            staging.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def stage_archive(
    archive: Path,
    dest_dir: Path,
    *,
    allowed_extensions: Iterable[str] = MODEL_EXTENSIONS,
    limits: ZipLimits | None = None,
) -> list[Path]:
    """Extract into a temporary directory and return the new directory path.

    Convenience wrapper used by the model registry; the caller decides when to
    publish it into the registry.
    """

    parent = dest_dir.parent
    ensure_dir(parent)
    staging = Path(tempfile.mkdtemp(prefix=f".{dest_dir.name}.inspect-", dir=str(parent)))
    try:
        files = extract_zip(
            archive,
            staging / "content",
            allowed_extensions=allowed_extensions,
            limits=limits,
            base=parent,
        )
        return [staging / "content" / item for item in files]
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def archive_model_files(
    files: Iterable[Path],
    dest_zip: Path,
    *,
    arcnames: Iterable[str] | None = None,
    limits: ZipLimits | None = None,
) -> Path:
    files = [Path(item) for item in files]
    if not files:
        raise ZipSafetyError("no model files to archive")
    names = list(arcnames) if arcnames is not None else [
        sanitize_filename(item.name) for item in files
    ]
    if len(names) != len(files):
        raise ZipSafetyError("arcnames length mismatch")
    return create_zip(zip(files, names), dest_zip, limits=limits)
