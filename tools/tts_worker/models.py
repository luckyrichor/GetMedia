"""Local model inventory, staging and registration.

A trained model is registered only by the explicit ``register`` action, never by
a job automatically.  Every path stored in the registry is relative to the
models directory and re-validated on use.
"""

from __future__ import annotations

import hashlib
import time
from pathlib import Path, PurePosixPath
from typing import Any

from .paths import (
    PathSafetyError,
    assert_chain_safe,
    atomic_write_json,
    copy_file_atomic,
    ensure_dir,
    is_reparse_point,
    read_json,
    resolve_under,
    sha256_file,
)
from .safezip import (
    ZipSafetyError,
    archive_model_files,
)

SEPARATION_EXTENSIONS = frozenset({".onnx", ".ckpt", ".pth", ".pt", ".bin"})
F0_METHODS = [
    "rmvpe",
    "crepe",
    "fcpe",
    "hybrid[crepe+rmvpe]",
    "hybrid[crepe+fcpe]",
    "hybrid[rmvpe+fcpe]",
    "hybrid[crepe+rmvpe+fcpe]",
]
EXPORT_FORMATS = ["WAV", "MP3", "FLAC", "OGG", "M4A"]


class ModelError(ValueError):
    """Model missing, ambiguous, or unsafe."""


def _hash_id(prefix: str, *parts: str) -> str:
    digest = hashlib.sha256("\x00".join(parts).encode("utf-8")).hexdigest()[:12]
    return f"{prefix}_{digest}"


def _safe_model_rel(rel: str) -> PurePosixPath:
    raw = str(rel or "")
    if not raw or "\\" in raw or ":" in raw or raw.startswith("/"):
        raise ModelError(f"invalid model path: {rel!r}")
    parts = raw.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ModelError(f"invalid model path: {rel!r}")
    for part in parts:
        if part != part.strip() or part.endswith("."):
            raise ModelError(f"invalid model path: {rel!r}")
    return PurePosixPath(*parts)


class ModelRegistry:
    def __init__(self, models_dir: Path):
        self.models_dir = Path(models_dir)
        self.separation_dir = self.models_dir / "separation"
        self.voice_dir = self.models_dir / "voice"
        self.pretrained_dir = self.models_dir / "pretrained"
        self.registry_path = self.models_dir / "models.json"

    # ---- persistence -------------------------------------------------------
    def ensure_layout(self) -> None:
        for path in (self.models_dir, self.separation_dir, self.voice_dir, self.pretrained_dir):
            ensure_dir(path)
            assert_chain_safe(self.models_dir, path)

    def _load(self) -> dict[str, dict[str, Any]]:
        raw = read_json(self.registry_path, default={})
        entries: dict[str, dict[str, Any]] = {}
        if isinstance(raw, dict):
            items = raw.get("models")
        elif isinstance(raw, list):
            items = raw
        else:
            items = None
        if isinstance(items, list):
            for item in items:
                if not isinstance(item, dict):
                    continue
                model_id = str(item.get("id") or "").strip()
                if not model_id:
                    continue
                entries[model_id] = dict(item)
        return entries

    def _save(self, entries: dict[str, dict[str, Any]]) -> None:
        ensure_dir(self.models_dir)
        payload = {
            "schema": 1,
            "updated_at": int(time.time()),
            "models": [entries[key] for key in sorted(entries)],
        }
        atomic_write_json(self.registry_path, payload)

    def _resolve(self, rel: str) -> Path:
        pure = _safe_model_rel(rel)
        return resolve_under(self.models_dir, *pure.parts)

    # ---- discovery ---------------------------------------------------------
    def refresh(self) -> dict[str, dict[str, Any]]:
        self.ensure_layout()
        entries = self._load()

        files = list(self.separation_dir.iterdir())
        for family in ("MDX_Net_Models", "VR_Models"):
            directory = self.separation_dir / family
            assert_chain_safe(self.models_dir, directory)
            if directory.is_dir():
                files.extend(directory.iterdir())
        for path in sorted(files):
            if is_reparse_point(path) or not path.is_file():
                continue
            if path.suffix.lower() not in SEPARATION_EXTENSIONS:
                continue
            assert_chain_safe(self.models_dir, path)
            rel = path.relative_to(self.models_dir).as_posix()
            existing = next((e for e in entries.values() if e.get("path") == rel), None)
            if existing is not None:
                existing.update(self._file_metadata(path, existing))
                existing["kind"] = "separation"
                existing.setdefault("label", path.stem)
                existing.setdefault("stems", self._infer_stems(path.name))
                continue
            model_id = _hash_id("sep", rel)
            entries[model_id] = {
                "id": model_id,
                "kind": "separation",
                "label": path.stem,
                "path": rel,
                "stems": self._infer_stems(path.name),
                "created_at": int(time.time()),
                **self._file_metadata(path),
            }

        # Voice models are directories with model.pth and an optional index.
        for directory in sorted(self.voice_dir.iterdir()):
            if is_reparse_point(directory) or not directory.is_dir():
                continue
            model = directory / "model.pth"
            if not model.is_file():
                continue
            index = next((path for path in (directory / "model.index", directory / "index.index")
                          if path.is_file() and not is_reparse_point(path)), None)
            rel = f"voice/{directory.name}/model.pth"
            existing = next((e for e in entries.values() if e.get("path") == rel), None)
            meta = self._file_metadata(model, existing)
            if existing is None:
                entries[directory.name] = {
                    "id": directory.name,
                    "kind": "voice",
                    "label": directory.name,
                    "path": rel,
                    "index_path": index.relative_to(self.models_dir).as_posix() if index else None,
                    "sample_rate": None,
                    "created_at": int(time.time()),
                    **meta,
                }
            else:
                existing.update(meta)
                existing["kind"] = "voice"
                existing["index_path"] = (
                    index.relative_to(self.models_dir).as_posix() if index else None
                )

        # Pretrained entries are directories with g.pth/d.pth.
        for directory in sorted(self.pretrained_dir.iterdir()):
            if is_reparse_point(directory) or not directory.is_dir():
                continue
            if not (directory / "g.pth").is_file() or not (directory / "d.pth").is_file():
                continue
            rel = f"pretrained/{directory.name}/g.pth"
            existing = next((e for e in entries.values() if e.get("path") == rel), None)
            if existing is not None:
                existing.update(self._file_metadata(directory / "g.pth", existing))
                existing["kind"] = "pretrained"
                continue
            entries[directory.name] = {
                "id": directory.name,
                "kind": "pretrained",
                "label": directory.name,
                "path": rel,
                "d_path": f"pretrained/{directory.name}/d.pth",
                "sample_rate": None,
                "created_at": int(time.time()),
                **self._file_metadata(directory / "g.pth"),
            }

        # Drop entries whose files vanished; keep the registry authoritative
        # for voice/pretrained registrations only while files are present.
        valid: dict[str, dict[str, Any]] = {}
        for model_id, entry in entries.items():
            try:
                path = self._resolve(str(entry.get("path") or ""))
            except (ModelError, PathSafetyError):
                continue
            if not path.is_file() or is_reparse_point(path):
                continue
            valid[model_id] = entry
        self._save(valid)
        return valid

    @staticmethod
    def _file_metadata(path: Path, existing: dict[str, Any] | None = None) -> dict[str, Any]:
        stat = path.stat()
        size = int(stat.st_size)
        mtime = int(stat.st_mtime)
        sha = ""
        if (
            existing is not None
            and int(existing.get("size") or -1) == size
            and int(existing.get("updated_at") or -1) == mtime
        ):
            sha = str(existing.get("sha256") or "")
        if not sha:
            sha = sha256_file(path)
        return {"size": size, "sha256": sha, "updated_at": mtime}

    @staticmethod
    def _infer_stems(filename: str) -> list[str]:
        lowered = filename.lower()
        if "dereverb" in lowered:
            return ["No Reverb", "Reverb"]
        if "denoise" in lowered:
            return ["No Noise", "Noise"]
        if any(token in lowered for token in ("4stem", "4-stem", "drums", "bass")):
            return ["Vocals", "Drums", "Bass", "Other"]
        return ["Vocals", "Instrumental"]

    # ---- public views ------------------------------------------------------
    def entries(self) -> dict[str, dict[str, Any]]:
        return self.refresh()

    def capabilities(self) -> dict[str, Any]:
        entries = self.refresh()
        separation = []
        voice = []
        pretrained = []
        for model_id, entry in sorted(entries.items()):
            kind = entry.get("kind")
            if kind == "separation":
                separation.append(
                    {
                        "id": model_id,
                        "label": str(entry.get("label") or model_id),
                        "stems": list(entry.get("stems") or ["Vocals", "Instrumental"]),
                    }
                )
            elif kind == "voice":
                voice.append(
                    {
                        "id": model_id,
                        "label": str(entry.get("label") or model_id),
                        "index": bool(entry.get("index_path")),
                    }
                )
            elif kind == "pretrained":
                pretrained.append(
                    {
                        "id": model_id,
                        "label": str(entry.get("label") or model_id),
                        "sample_rate": int(entry.get("sample_rate") or 0),
                    }
                )
        return {
            "separation": separation,
            "voice": voice,
            "pretrained": pretrained,
            "f0_methods": list(F0_METHODS),
            "formats": list(EXPORT_FORMATS),
        }

    def resolve_separation(self, model_id: str) -> dict[str, Any]:
        entry = self._require(model_id, "separation")
        path = self._resolve(entry["path"])
        if not path.is_file() or is_reparse_point(path):
            raise ModelError(f"separation model file is missing: {model_id}")
        result = dict(entry)
        result["resolved_path"] = path
        return result

    def resolve_voice(self, model_id: str) -> dict[str, Any]:
        entry = self._require(model_id, "voice")
        path = self._resolve(entry["path"])
        if not path.is_file() or is_reparse_point(path):
            raise ModelError(f"voice model file is missing: {model_id}")
        index_path = None
        if entry.get("index_path"):
            candidate = self._resolve(str(entry["index_path"]))
            if candidate.is_file() and not is_reparse_point(candidate):
                index_path = candidate
        result = dict(entry)
        result["resolved_path"] = path
        result["resolved_index"] = index_path
        return result

    def resolve_pretrained(self, model_id: str) -> dict[str, Any]:
        entry = self._require(model_id, "pretrained")
        g_path = self._resolve(entry["path"])
        d_path = self._resolve(entry.get("d_path") or "")
        if not g_path.is_file() or not d_path.is_file():
            raise ModelError(f"pretrained files are missing: {model_id}")
        result = dict(entry)
        result["g_path"] = g_path
        result["d_path"] = d_path
        return result

    def _require(self, model_id: str, kind: str) -> dict[str, Any]:
        entries = self.refresh()
        entry = entries.get(str(model_id))
        if entry is None or entry.get("kind") != kind:
            raise ModelError(f"unknown {kind} model: {model_id}")
        return entry

    def register_voice(
        self,
        pth: Path,
        index: Path | None,
        *,
        label: str,
        sample_rate: int | None,
    ) -> dict[str, Any]:
        pth = Path(pth)
        if pth.suffix.lower() != ".pth" or not pth.is_file() or is_reparse_point(pth):
            raise ModelError("voice model must be a regular .pth file")
        if index is not None:
            index = Path(index)
            if index.suffix.lower() != ".index" or not index.is_file() or is_reparse_point(index):
                raise ModelError("voice index must be a regular .index file")
        model_id = _hash_id("voice", label, pth.name, sha256_file(pth))
        destination = self.voice_dir / model_id
        ensure_dir(destination)
        model_path = destination / "model.pth"
        copy_file_atomic(pth, model_path)
        index_path = None
        if index is not None:
            index_path = destination / "index.index"
            copy_file_atomic(index, index_path)
        try:
            archive_model_files(
                [model_path] + ([index_path] if index_path else []),
                destination / "model.zip",
                arcnames=["model.pth"] + (["index.index"] if index_path else []),
            )
        except ZipSafetyError as exc:
            raise ModelError(f"cannot package voice model: {exc}") from exc

        entries = self.refresh()
        entries[model_id] = {
            "id": model_id,
            "kind": "voice",
            "label": str(label),
            "path": f"voice/{model_id}/model.pth",
            "index_path": f"voice/{model_id}/index.index" if index_path else None,
            "sample_rate": int(sample_rate) if sample_rate else None,
            "created_at": int(time.time()),
            **self._file_metadata(model_path),
        }
        self._save(entries)
        return entries[model_id]
