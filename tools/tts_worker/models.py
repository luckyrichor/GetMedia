"""Local model inventory, staging and registration.

A trained model is registered only by the explicit ``register`` action, never by
a job automatically.  Every path stored in the registry is relative to the
models directory and re-validated on use.
"""

from __future__ import annotations

import hashlib
import json
import logging
import shutil
import re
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
log = logging.getLogger(__name__)

# HiFi-GAN f0 checkpoints shipped with the local Applio tree.  They live
# outside the model library, so they are reported from a fixed logical
# directory and never copied or persisted into models.json.
BUILTIN_PRETRAINED_RATES = (32000, 40000, 48000)
BUILTIN_PRETRAINED_REL = PurePosixPath("rvc/models/pretraineds/hifi-gan")
BUILTIN_PRETRAINED_DIR_LABEL = "applio/rvc/models/pretraineds/hifi-gan"
BUILTIN_PRETRAINED_ID_PREFIX = "builtin-hifigan-f0-"
PRETRAINED_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")


class ModelError(ValueError):
    """Model missing, ambiguous, or unsafe."""


def _hash_id(prefix: str, *parts: str) -> str:
    digest = hashlib.sha256("\x00".join(parts).encode("utf-8")).hexdigest()[:12]
    return f"{prefix}_{digest}"


def _infer_sample_rate(name: str) -> int | None:
    """Best-effort rate from a directory name; None means genuinely unknown."""
    lowered = str(name).lower()
    for rate in BUILTIN_PRETRAINED_RATES:
        if re.search(rf"(?<![0-9])(?:{rate}|{rate // 1000}k)(?![0-9])", lowered):
            return rate
    return None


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
    def __init__(self, models_dir: Path, *, applio_root: Path | None = None,
                 root: Path | None = None):
        self.models_dir = Path(models_dir)
        # ``applio_root`` enables the read-only built-in inventory.  ``root``
        # is the containment base for that scan; it only defaults to
        # applio_root so existing callers/tests keep their old behaviour.
        self.applio_root = Path(applio_root) if applio_root is not None else None
        self.root = Path(root) if root is not None else (
            self.applio_root if self.applio_root is not None else self.models_dir
        )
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
    @staticmethod
    def _download_meta(directory: Path) -> dict[str, Any]:
        """Metadata written by the catalogue downloader, if present."""
        path = directory / "download.json"
        try:
            if not path.is_file() or is_reparse_point(path):
                return {}
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return raw if isinstance(raw, dict) else {}

    def refresh(self) -> dict[str, dict[str, Any]]:
        self.ensure_layout()
        entries = self._load()

        files = list(self.separation_dir.iterdir())
        for family in ("MDX_Net_Models", "VR_Models"):
            directory = self.separation_dir / family
            assert_chain_safe(self.models_dir, directory)
            if directory.is_dir():
                files.extend(directory.iterdir())
        # Catalogue downloads publish a whole unit (weight + sidecars) in its own
        # directory; scan one level so audio-separator still finds the sidecar
        # next to the weight file.
        units_dir = self.separation_dir / "units"
        assert_chain_safe(self.models_dir, units_dir)
        if units_dir.is_dir():
            for unit in sorted(units_dir.iterdir()):
                if unit.name.startswith(".") or is_reparse_point(unit) or not unit.is_dir():
                    continue
                assert_chain_safe(self.models_dir, unit)
                files.extend(unit.iterdir())
        for path in sorted(files):
            if is_reparse_point(path) or not path.is_file():
                continue
            if path.suffix.lower() not in SEPARATION_EXTENSIONS:
                continue
            assert_chain_safe(self.models_dir, path)
            rel = path.relative_to(self.models_dir).as_posix()
            meta = self._download_meta(path.parent)
            stems = self._infer_stems(path.name)
            purpose = self._infer_purpose(path.name, stems)
            existing = next((e for e in entries.values() if e.get("path") == rel), None)
            if existing is not None:
                existing.update(self._file_metadata(path, existing))
                existing["kind"] = "separation"
                existing.setdefault("label", path.stem)
                if meta.get("label"):
                    existing["label"] = str(meta["label"])
                existing.setdefault("stems", stems)
                existing["purpose"] = purpose
                existing["purposes"] = self._infer_purposes(purpose)
                if meta.get("architecture"):
                    existing["architecture"] = str(meta["architecture"])
                continue
            model_id = _hash_id("sep", rel)
            entries[model_id] = {
                "id": model_id,
                "kind": "separation",
                "label": str(meta.get("label") or path.stem),
                "path": rel,
                "stems": stems,
                "purpose": purpose,
                "purposes": self._infer_purposes(purpose),
                "created_at": int(time.time()),
                **({"architecture": str(meta["architecture"])} if meta.get("architecture") else {}),
                **self._file_metadata(path),
            }

        # Voice models are directories with model.pth and an optional index.
        for directory in sorted(self.voice_dir.iterdir()):
            if directory.name.startswith(".") or is_reparse_point(directory) or not directory.is_dir():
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

        # Pretrained entries are directories with g.pth/d.pth.  A directory
        # with only one side still shows up so the page can name the missing
        # file; it is never reported as selectable.
        for directory in sorted(self.pretrained_dir.iterdir()):
            if directory.name.startswith(".") or is_reparse_point(directory) or not directory.is_dir():
                continue
            g_file = directory / "g.pth"
            d_file = directory / "d.pth"
            g_exists = self._regular_file(g_file)
            d_exists = self._regular_file(d_file)
            if not (g_exists or d_exists):
                continue
            g_rel = f"pretrained/{directory.name}/g.pth"
            d_rel = f"pretrained/{directory.name}/d.pth"
            existing = next(
                (e for e in entries.values()
                 if e.get("kind") == "pretrained"
                 and (e.get("g_path") or e.get("path")) == g_rel),
                None,
            )
            meta_file = g_file if g_exists else d_file
            meta = self._download_meta(directory)
            fields = {
                "kind": "pretrained",
                "path": g_rel if g_exists else d_rel,
                "g_path": g_rel,
                "d_path": d_rel,
                "g_present": g_exists and g_file.stat().st_size > 0,
                "d_present": d_exists and d_file.stat().st_size > 0,
                "sample_rate": (meta.get("sample_rate") if type(meta.get("sample_rate")) is int
                                else (existing or {}).get("sample_rate")
                                or _infer_sample_rate(directory.name)),
                "label": str(meta.get("label") or (existing or {}).get("label") or directory.name),
            }
            if meta.get("architecture"):
                fields["architecture"] = str(meta["architecture"])
            if existing is not None:
                existing.update(self._file_metadata(meta_file, existing))
                existing.update(fields)
                continue
            model_id = self._claim_id(entries, directory.name, g_rel)
            entries[model_id] = {
                "id": model_id,
                "created_at": int(time.time()),
                **fields,
                **self._file_metadata(meta_file),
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
        # Read-only inventory from Applio; report it but never persist it.
        valid.update(self._builtin_entries(valid))
        return valid

    # ---- built-in pretrained inventory -------------------------------------
    @staticmethod
    def _regular_file(path: Path) -> bool:
        try:
            return path.is_file() and not is_reparse_point(path)
        except OSError:
            return False

    @classmethod
    def _usable_file(cls, path: Path) -> bool:
        if not cls._regular_file(path):
            return False
        try:
            return path.stat().st_size > 0
        except OSError:
            return False

    @staticmethod
    def _claim_id(entries: dict[str, dict[str, Any]], base: str, rel: str) -> str:
        """Keep a stable directory-name id unless it is taken or reserved."""
        candidate = str(base)
        if (PRETRAINED_ID.fullmatch(candidate) and candidate not in entries
                and candidate not in ("default", "none")
                and not candidate.lower().startswith(BUILTIN_PRETRAINED_ID_PREFIX)):
            return candidate
        digest = hashlib.sha256(rel.encode("utf-8")).hexdigest()[:8]
        candidate = f"custom-pretrain-{digest}"
        suffix = 1
        while candidate in entries:
            candidate = f"custom-pretrain-{digest}-{suffix}"
            suffix += 1
        return candidate

    def _builtin_dir(self, rel: PurePosixPath = BUILTIN_PRETRAINED_REL) -> Path | None:
        if self.applio_root is None:
            return None
        directory = self.applio_root.joinpath(*rel.parts)
        try:
            assert_chain_safe(self.root, directory)
        except PathSafetyError:
            return None
        if is_reparse_point(directory):
            return None
        return directory

    def _builtin_entries(self, existing: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
        """Describe the shipped model pairs without copying weights."""
        result: dict[str, dict[str, Any]] = {}
        variants = (
            ("HiFi-GAN", BUILTIN_PRETRAINED_ID_PREFIX, BUILTIN_PRETRAINED_REL, BUILTIN_PRETRAINED_RATES),
            ("RefineGAN", "builtin-refinegan-f0-", PurePosixPath("rvc/models/pretraineds/refinegan"), (24000, 32000)),
        )
        for architecture, prefix, relative, rates in variants:
            directory = self._builtin_dir(relative)
            if directory is None:
                continue
            for rate in rates:
                kilo = rate // 1000
                g_name, d_name = f"f0G{kilo}k.pth", f"f0D{kilo}k.pth"
                model_id = f"{prefix}{kilo}k"
                while model_id in existing:
                    model_id += "-builtin"
                result[model_id] = {
                    "id": model_id,
                    "kind": "pretrained",
                    "label": f"{architecture} f0 {kilo} kHz",
                    "builtin": True,
                    "architecture": architecture,
                    "compatible": architecture == "HiFi-GAN" or (architecture == "RefineGAN" and rate == 32000),
                    "f0": True,
                    "sample_rate": rate,
                    "g_name": g_name,
                    "d_name": d_name,
                    "g_present": self._usable_file(directory / g_name),
                    "d_present": self._usable_file(directory / d_name),
                    "directory": directory.relative_to(self.root).as_posix(),
                }
        return result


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

    @staticmethod
    def _compact_name(filename: str) -> str:
        """Lower-case a model name with separators removed for token checks."""
        return re.sub(r"[\s._-]+", "", str(filename).lower())

    @classmethod
    def _infer_purpose(cls, filename: str, stems: list[str]) -> str:
        """Classify a separation model by the pipeline step it can serve.

        Values match the server contract: ``separation`` (vocals/backing
        split), ``backing`` (karaoke/backing removal), ``reverb`` (de-reverb)
        and ``denoise`` for noise removal.  The mapping is
        derived from the model file name and its inferred stems on every
        refresh, so replacing a model updates the exposed purpose without a
        registry migration.
        """
        compact = cls._compact_name(filename)
        if "dereverb" in compact or "dereverber" in compact:
            return "reverb"
        if "denoise" in compact or "denoiser" in compact:
            return "denoise"
        if "karaoke" in compact or "backing" in compact:
            return "backing"
        if compact.startswith(("uvrmdxnetinst", "inst", "instrumental")):
            return "instrumental"
        if len(stems) > 2:
            return "multi_stem"
        return "separation"

    @classmethod
    def _infer_purposes(cls, purpose: str) -> list[str]:
        """Steps that may use this model; the first is the canonical purpose."""
        return [purpose]

    # ---- public views ------------------------------------------------------
    def entries(self) -> dict[str, dict[str, Any]]:
        return self.refresh()

    def _model_asset(self, relative: str, role: str) -> dict[str, Any]:
        name = PurePosixPath(relative).name
        size = None
        try:
            actual = self._resolve(relative)
            if self._regular_file(actual):
                size = actual.stat().st_size
        except (ModelError, PathSafetyError, OSError):
            pass
        if size is None:
            log.warning("Cannot read model asset size: %s", name)
        return {"name": name, "bytes": size, "role": role}

    @staticmethod
    def _asset_total(assets: list[dict[str, Any]]) -> int | None:
        values = [asset["bytes"] for asset in assets]
        return None if None in values else sum(values)

    @staticmethod
    def _separation_architecture(filename: str) -> tuple[str, str]:
        name = filename.casefold()
        if "roformer" in name:
            return "Roformer", "通常较慢，显存需求较高"
        if "demucs" in name:
            return "Demucs", "通常较慢，显存需求视轨道数而定"
        suffix = Path(filename).suffix.lower()
        return {
            ".onnx": ("MDX-Net", "中等速度，显存视分段而定"),
            ".pth": ("VR", "通常较快，显存视窗口而定"),
            ".ckpt": ("MDX-C", "显存视模型和分段而定"),
        }.get(suffix, ("未知", "暂无速度和显存参考"))

    def capabilities(self) -> dict[str, Any]:
        entries = self.refresh()
        separation = []
        voice = []
        pretrained = []
        inventory_assets = []
        for model_id, entry in sorted(entries.items()):
            kind = entry.get("kind")
            if kind == "separation":
                stems = list(entry.get("stems") or ["Vocals", "Instrumental"])
                filename = PurePosixPath(str(entry.get("path") or "")).name
                purpose = str(entry.get("purpose") or self._infer_purpose(filename, stems))
                purposes = list(entry.get("purposes") or self._infer_purposes(purpose))
                architecture, usage_hint = self._separation_architecture(filename)
                if entry.get("architecture"):
                    architecture = str(entry["architecture"])
                asset = self._model_asset(entry["path"], "weight")
                inventory_assets.append(asset)
                separation.append(
                    {
                        "id": model_id,
                        "label": str(entry.get("label") or model_id),
                        "stems": stems,
                        "purpose": purpose,
                        "purposes": purposes,
                        "architecture": architecture,
                        "usage_hint": usage_hint,
                        "size_bytes": asset["bytes"],
                        "files": [asset],
                    }
                )
            elif kind == "voice":
                inference = [self._model_asset(entry["path"], "weight")]
                if entry.get("index_path"):
                    inference.append(self._model_asset(entry["index_path"], "index"))
                training = [self._model_asset(path, "training")
                            for path in entry.get("training_state_paths", []) if isinstance(path, str)]
                inventory_assets.extend(inference + training)
                voice.append(
                    {
                        "id": model_id,
                        "label": str(entry.get("label") or model_id),
                        "index": bool(entry.get("index_path")),
                        "reviewed": entry.get("reviewed"),
                        "inference_bytes": self._asset_total(inference),
                        "training_bytes": self._asset_total(training),
                        "total_bytes": self._asset_total(inference + training),
                        "files": inference + training,
                    }
                )
            elif kind == "pretrained":
                g_present = bool(entry.get("g_present", True))
                d_present = bool(entry.get("d_present", True))
                sample_rate = int(entry.get("sample_rate") or 0)
                f0_value = entry.get("f0")
                directory = (entry["directory"] if entry.get("builtin") else
                             (self.pretrained_dir.relative_to(self.root) if self.pretrained_dir.is_relative_to(self.root)
                              else Path("models/pretrained")) / PurePosixPath(str(entry.get("g_path") or entry["path"])).parent.name)
                pretrained.append(
                    {
                        "id": model_id,
                        "label": str(entry.get("label") or model_id),
                        "sample_rate": sample_rate,
                        "f0": None if f0_value is None else bool(f0_value),
                        "builtin": bool(entry.get("builtin")),
                        "architecture": entry.get("architecture"),
                        "compatible": entry.get("compatible", True),
                        "g_present": g_present,
                        "d_present": d_present,
                        "available": bool(
                            g_present and d_present and entry.get("compatible", True)
                            and sample_rate in BUILTIN_PRETRAINED_RATES
                            and PRETRAINED_ID.fullmatch(model_id)
                            and model_id not in ("default", "none")
                        ),
                        "files": {
                            "g": str(entry.get("g_name") or "g.pth"),
                            "d": str(entry.get("d_name") or "d.pth"),
                        },
                        "directory": str(directory).replace("\\", "/"),
                    }
                )
        try:
            disk_free = shutil.disk_usage(self.root).free
        except OSError:
            disk_free = None
            log.warning("Cannot read disk space for TTS root")
        return {
            "separation": separation,
            "voice": voice,
            "pretrained": pretrained,
            "model_library_bytes": self._asset_total(inventory_assets),
            "disk_free_bytes": disk_free,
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
        if entry.get("builtin"):
            if not entry.get("compatible", True):
                raise ModelError("该架构的底模只供盘点，当前训练流程尚未启用")
            architecture = entry.get("architecture", "HiFi-GAN")
            relative = (PurePosixPath("rvc/models/pretraineds/refinegan") if architecture == "RefineGAN"
                        else BUILTIN_PRETRAINED_REL)
            directory = self._builtin_dir(relative)
            if directory is None:
                raise ModelError(
                    "内置底模目录不可用"
                    f"（E:\\TTS 内目录：{BUILTIN_PRETRAINED_DIR_LABEL}）"
                )
            g_path = directory / str(entry.get("g_name") or "")
            d_path = directory / str(entry.get("d_name") or "")
            missing = [path.name for path in (g_path, d_path)
                       if not self._usable_file(path)]
            if missing:
                raise ModelError(
                    "内置底模不完整：缺少 " + "、".join(missing)
                    + f"（E:\\TTS 内目录：{BUILTIN_PRETRAINED_DIR_LABEL}）"
                )
            result = dict(entry)
            result["g_path"] = g_path
            result["d_path"] = d_path
            return result
        g_path = self._resolve(str(entry.get("g_path") or entry["path"]))
        d_rel = entry.get("d_path")
        d_path = self._resolve(str(d_rel)) if d_rel else self.models_dir / "__missing_d__.pth"
        missing = [path.name for path in (g_path, d_path)
                   if not self._usable_file(path)]
        if missing:
            raise ModelError(
                "底模文件不完整：缺少 " + "、".join(missing)
                + f"（E:\\TTS 内目录：models/pretrained/{model_id}）"
            )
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


    def register_training_checkpoint(
        self, sources: list[Path], *, model_id: str, label: str, sample_rate: int,
        reviewed: bool, verify,
    ) -> dict[str, Any]:
        if not re.fullmatch(r"trained-[0-9a-f]{32}", model_id) or len(sources) != 4:
            raise ModelError("检查点登记编号或组成不合法")
        names = ("model.pth", "index.index", sources[2].name, sources[3].name)
        if not re.fullmatch(r"G_\d+\.pth", names[2]) or names[3] != "D_" + names[2][2:]:
            raise ModelError("必须登记同一保存点的完整 G/D")
        match = re.fullmatch(r"voice_\d+e_(\d+)s\.pth", sources[0].name)
        if match is None or names[2] != f"G_{match[1]}.pth" or sources[1].suffix != ".index":
            raise ModelError("推理权重、索引与 G/D 不属于同一保存点")
        self.ensure_layout()
        destination = self.voice_dir / model_id
        pending = self.voice_dir / f".{model_id}"
        assert_chain_safe(self.voice_dir, destination)
        assert_chain_safe(self.voice_dir, pending)
        target = destination if destination.is_dir() else ensure_dir(pending)

        for source, name in zip(sources, names, strict=True):
            assert_chain_safe(self.root, source)
            if not source.is_file() or is_reparse_point(source):
                raise ModelError("检查点源文件不可用")
            asset = target / name
            assert_chain_safe(target, asset)
            if asset.exists():
                if asset.stat().st_size != source.stat().st_size or sha256_file(asset) != sha256_file(source):
                    raise ModelError("目标存在不同内容的文件")
            elif target == pending:
                copy_file_atomic(source, asset)
            else:
                raise ModelError("已登记的模型缺少文件")

        verify([target / name for name in names])
        if target == pending:
            pending.rename(destination)
        entries = self.refresh()
        entry = entries[model_id]
        entry.update(
            label=label, sample_rate=sample_rate, reviewed=reviewed,
            training_state_paths=[f"voice/{model_id}/{name}" for name in names[2:]],
        )
        self._save(entries)
        return entry
