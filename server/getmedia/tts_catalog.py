"""Static model download catalogue (server side).

The catalogue is a plain JSON object keyed by a stable identifier::

    "separation:<exact weight file name>" -> {kind, label, architecture?, assets}
    "pretrained:<exact label>:<sample rate>" -> {kind, label, sample_rate, assets}

``assets`` entries only carry ``name``/``urls``/``sha256``.  Browsers never see
that object: the admin API exposes a display-only summary (key/label/kind/
supported) and the worker resolves the same manifest independently from its own
copy of the file.

Resolution order for the server copy:

1. explicit ``GETMEDIA_TTS_MODEL_CATALOG`` (tests / unusual deployments)
2. ``model-download-catalog.json`` next to this module (packaged fallback)
3. ``tools/tts_worker/model-download-catalog.json`` in the repository

Invalid or unsafe entries are dropped instead of making the whole catalogue
unusable; an entry that is structurally valid but cannot be executed by the
current pipeline (Demucs YAML, unsupported rate) is kept and marked
``supported=False`` with a readable reason.
"""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

log = logging.getLogger(__name__)

CATALOG_FILENAME = "model-download-catalog.json"
KINDS = ("separation", "pretrained")
SEPARATION_WEIGHT_SUFFIXES = frozenset({".onnx", ".ckpt", ".pth", ".pt", ".bin"})
SEPARATION_SIDECAR_SUFFIXES = frozenset({".json", ".yaml", ".yml"})
PRETRAINED_SUFFIXES = frozenset({".pth", ".pt"})
SUPPORTED_PRETRAINED_RATES = frozenset({32000, 40000, 48000})
MAX_ASSETS = 8
MAX_URLS = 4
_SHA_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_KEY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.: +()\[\]-]{0,299}$")
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")


class CatalogError(ValueError):
    """The catalogue file itself cannot be read."""


def candidate_paths(explicit: Path | str | None = None) -> list[Path]:
    if explicit:
        return [Path(explicit)]
    here = Path(__file__).resolve()
    return [
        here.with_name(CATALOG_FILENAME),
        here.parents[2] / "tools" / "tts_worker" / CATALOG_FILENAME,
    ]


def find_catalog(explicit: Path | str | None = None) -> Path | None:
    for path in candidate_paths(explicit):
        try:
            if path.is_file():
                return path
        except OSError:
            continue
    return None


def _clean_text(value: Any, limit: int) -> str:
    text = str(value or "").strip()
    if not text or len(text) > limit or _CTRL_RE.search(text):
        return ""
    return text


def _safe_asset_name(value: Any) -> str:
    name = _clean_text(value, 200)
    if not name or name in (".", ".."):
        return ""
    if "/" in name or "\\" in name or ":" in name or name.startswith("."):
        return ""
    if name != name.strip() or name.endswith("."):
        return ""
    return name


def _safe_url(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    url = value.strip()
    if not url or len(url) > 2000 or _CTRL_RE.search(url):
        return ""
    try:
        parts = urlsplit(url)
    except ValueError:
        return ""
    if parts.scheme not in ("https", "http") or not parts.netloc:
        return ""
    if parts.username or parts.password:
        return ""
    return url


def classify_pretrained_asset(name: str) -> str | None:
    """Return ``"g"``/``"d"`` for a checkpoint file name, else ``None``.

    Explicit one-letter tokens win; otherwise the last character decides.  A
    word ending in "d" (for example ``odd``) must not be mistaken for the
    discriminator when a real ``g`` token exists.
    """
    stem = name.rsplit(".", 1)[0].lower()
    tokens = {token for token in re.split(r"[^a-z0-9]+", stem) if token}
    has_g = "g" in tokens
    has_d = "d" in tokens
    if has_g != has_d:
        return "g" if has_g else "d"
    if has_g and has_d:
        return None
    if stem.endswith("g") != stem.endswith("d"):
        return "g" if stem.endswith("g") else "d"
    return None


def _normalize_assets(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_ASSETS:
        return []
    assets: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            return []
        name = _safe_asset_name(item.get("name"))
        urls_raw = item.get("urls")
        if not name or not isinstance(urls_raw, list) or not 1 <= len(urls_raw) <= MAX_URLS:
            return []
        urls = [_safe_url(url) for url in urls_raw]
        if any(not url for url in urls):
            return []
        sha = item.get("sha256")
        sha = sha.strip().lower() if isinstance(sha, str) else ""
        if sha and not _SHA_RE.fullmatch(sha):
            return []
        key = name.lower()
        if key in seen:
            return []
        seen.add(key)
        size = item.get("size")
        if size is not None and (type(size) is not int or size <= 0):
            return []
        assets.append({"name": name, "urls": urls, "sha256": sha or None, "size": size})
    return assets


def _base_entry(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    kind = raw.get("kind")
    if kind not in KINDS:
        return None
    label = _clean_text(raw.get("label"), 200)
    if not label:
        return None
    architecture = _clean_text(raw.get("architecture"), 64) or None
    assets = _normalize_assets(raw.get("assets"))
    if not assets:
        return None
    return {"kind": kind, "label": label, "architecture": architecture,
            "sample_rate": raw.get("sample_rate"), "assets": assets}


def _normalize_separation(key: str, entry: dict[str, Any]) -> dict[str, Any] | None:
    suffix = key[len("separation:"):]
    if not suffix:
        return None
    is_demucs = (entry["architecture"] or "").casefold() == "demucs"
    weight_suffixes = SEPARATION_WEIGHT_SUFFIXES | ({".yaml", ".yml"} if is_demucs else set())
    weights = [asset for asset in entry["assets"]
               if Path(asset["name"]).suffix.lower() in weight_suffixes]
    weight_names = {asset["name"] for asset in weights}
    sidecars = [asset for asset in entry["assets"]
                if asset["name"] not in weight_names
                and Path(asset["name"]).suffix.lower() in SEPARATION_SIDECAR_SUFFIXES]
    if len(weights) != 1 or len(weights) + len(sidecars) != len(entry["assets"]):
        return None
    weight = weights[0]
    if suffix != weight["name"]:
        return None
    architecture = entry["architecture"] or ""
    reason = None
    if is_demucs or Path(weight["name"]).suffix.lower() in (".yaml", ".yml"):
        reason = "Demucs 需要 YAML 目录与独立运行方式，当前流程暂不支持"
    return {
        **entry,
        "key": key,
        "supported": reason is None,
        "reason": reason,
    }


def _normalize_pretrained(key: str, entry: dict[str, Any]) -> dict[str, Any] | None:
    suffix = key[len("pretrained:"):]
    if ":" not in suffix:
        return None
    label, _, rate_text = suffix.rpartition(":")
    if not label or not rate_text.isdigit():
        return None
    sample_rate = int(rate_text)
    if not 8000 <= sample_rate <= 192000:
        return None
    if label != entry["label"] or sample_rate != entry.get("sample_rate"):
        return None
    if len(entry["assets"]) != 2:
        return None
    roles = {classify_pretrained_asset(asset["name"]) for asset in entry["assets"]}
    if roles != {"g", "d"}:
        return None
    if any(Path(asset["name"]).suffix.lower() not in PRETRAINED_SUFFIXES for asset in entry["assets"]):
        return None
    reason = None
    if sample_rate not in SUPPORTED_PRETRAINED_RATES:
        reason = "当前训练流程只兼容 32/40/48 kHz 底模"
    assets = []
    for asset in entry["assets"]:
        assets.append({**asset, "role": classify_pretrained_asset(asset["name"])})
    return {
        **entry,
        "assets": assets,
        "key": key,
        "sample_rate": sample_rate,
        "supported": reason is None,
        "reason": reason,
    }


def normalize_catalog(raw: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(raw, dict):
        raise CatalogError("模型下载目录必须是 JSON 对象")
    catalog: dict[str, dict[str, Any]] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not _KEY_RE.fullmatch(key):
            continue
        entry = _base_entry(value)
        if entry is None:
            continue
        if key.startswith("separation:"):
            normalized = _normalize_separation(key, entry)
        elif key.startswith("pretrained:"):
            normalized = _normalize_pretrained(key, entry)
        else:
            normalized = None
        if normalized is None:
            log.warning("dropping malformed model catalogue entry %s", key)
            continue
        catalog[key] = normalized
    return catalog


def load_catalog(path: Path | str | None = None) -> dict[str, dict[str, Any]]:
    """Load and normalize the catalogue; missing file is an empty catalogue."""
    resolved = find_catalog(path)
    if resolved is None:
        return {}
    try:
        raw = json.loads(resolved.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CatalogError(f"模型下载目录无法读取：{exc}") from exc
    return normalize_catalog(raw)


def summary(catalog: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Display-only rows for the admin UI.  Never contains URLs or hashes."""
    rows = []
    for key, entry in catalog.items():
        rows.append({
            "key": key,
            "kind": entry["kind"],
            "label": entry["label"],
            "architecture": entry.get("architecture"),
            "sample_rate": entry.get("sample_rate"),
            "supported": bool(entry["supported"]),
            "reason": entry.get("reason"),
        })
    rows.sort(key=lambda row: (row["kind"], row["label"].casefold(), row["key"]))
    return rows


__all__ = [
    "CatalogError", "CATALOG_FILENAME", "candidate_paths", "find_catalog",
    "load_catalog", "normalize_catalog", "summary", "classify_pretrained_asset",
]
