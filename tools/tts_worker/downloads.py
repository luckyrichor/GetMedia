"""Model catalogue downloads for the Windows worker.

The browser only ever names a catalogue key; this module resolves that key
against the fixed manifest shipped next to it, downloads the declared assets,
verifies structure/size/SHA-256, and atomically publishes the whole unit into
the layout already scanned by :class:`~tools.tts_worker.models.ModelRegistry`.

Nothing here imports or executes pickle data.  "Validation" means file
structure, byte size and optional SHA-256 only.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import time
from pathlib import Path
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from .config import WorkerConfig
from .models import ModelRegistry
from .paths import assert_chain_safe, ensure_dir, is_reparse_point, sha256_file

log = logging.getLogger(__name__)

CATALOG_FILENAME = "model-download-catalog.json"
KINDS = ("separation", "pretrained")
SEPARATION_WEIGHT_SUFFIXES = frozenset({".onnx", ".ckpt", ".pth", ".pt", ".bin"})
SEPARATION_SIDECAR_SUFFIXES = frozenset({".json", ".yaml", ".yml"})
PRETRAINED_SUFFIXES = frozenset({".pth", ".pt"})
SUPPORTED_PRETRAINED_RATES = frozenset({32000, 40000, 48000})
MAX_ASSETS = 8
MAX_URLS = 4
CHUNK = 1024 * 1024
MAX_ATTEMPTS = 5
MAX_ASSET_BYTES = 8 * 1024**3
MAX_UNIT_BYTES = 12 * 1024**3
MIN_FREE_BYTES = 512 * 1024**2
_SHA_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_KEY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.: +()\[\]-]{0,299}$")
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")

Progress = Callable[[int, int | None, str], None]


class DownloadError(RuntimeError):
    """A download cannot be completed; nothing is published."""


class DownloadCancelled(DownloadError):
    """The worker is shutting down or the job was cancelled."""


def catalog_path(explicit: Path | str | None = None) -> Path:
    if explicit:
        return Path(explicit)
    return Path(__file__).resolve().with_name(CATALOG_FILENAME)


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
    """Explicit G/D token wins; otherwise the file stem's last letter decides."""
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


def _assets(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_ASSETS:
        return []
    out: list[dict[str, Any]] = []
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
        if name.lower() in seen:
            return []
        seen.add(name.lower())
        size = item.get("size")
        if size is not None and (type(size) is not int or not 0 < size <= MAX_ASSET_BYTES):
            return []
        out.append({"name": name, "urls": urls, "sha256": sha or None, "size": size})
    return out


def normalize_catalog(raw: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(raw, dict):
        raise DownloadError("模型下载目录必须是 JSON 对象")
    catalog: dict[str, dict[str, Any]] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not _KEY_RE.fullmatch(key) or not isinstance(value, dict):
            continue
        kind = value.get("kind")
        label = _clean_text(value.get("label"), 200)
        assets = _assets(value.get("assets"))
        if kind not in KINDS or not label or not assets:
            log.warning("ignoring malformed catalogue entry %s", key)
            continue
        architecture = _clean_text(value.get("architecture"), 64) or None
        if key.startswith("separation:"):
            side = key[len("separation:"):]
            is_demucs = (architecture or "").casefold() == "demucs"
            weight_suffixes = SEPARATION_WEIGHT_SUFFIXES | ({".yaml", ".yml"} if is_demucs else set())
            weights = [a for a in assets if Path(a["name"]).suffix.lower() in weight_suffixes]
            weight_names = {a["name"] for a in weights}
            sidecars = [a for a in assets if a["name"] not in weight_names
                        and Path(a["name"]).suffix.lower() in SEPARATION_SIDECAR_SUFFIXES]
            if len(weights) != 1 or len(weights) + len(sidecars) != len(assets):
                log.warning("ignoring separation entry with unexpected files %s", key)
                continue
            if side != weights[0]["name"]:
                log.warning("separation key does not match weight file %s", key)
                continue
            reason = None
            if is_demucs or Path(weights[0]["name"]).suffix.lower() in (".yaml", ".yml"):
                reason = "Demucs 需要 YAML 目录与独立运行方式，当前流程暂不支持"
            catalog[key] = {"kind": "separation", "label": label, "architecture": architecture,
                            "assets": assets, "key": key, "supported": reason is None, "reason": reason}
        elif key.startswith("pretrained:"):
            suffix = key[len("pretrained:"):]
            if ":" not in suffix:
                continue
            label_key, _, rate_text = suffix.rpartition(":")
            if not label_key or not rate_text.isdigit():
                continue
            rate = int(rate_text)
            if not 8000 <= rate <= 192000 or label_key != label or value.get("sample_rate") != rate:
                continue
            if len(assets) != 2:
                continue
            roles = {classify_pretrained_asset(a["name"]) for a in assets}
            if roles != {"g", "d"}:
                continue
            if any(Path(a["name"]).suffix.lower() not in PRETRAINED_SUFFIXES for a in assets):
                continue
            reason = None if rate in SUPPORTED_PRETRAINED_RATES else "当前训练流程只兼容 32/40/48 kHz 底模"
            catalog[key] = {
                "kind": "pretrained", "label": label, "architecture": architecture,
                "sample_rate": rate, "assets": [{**a, "role": classify_pretrained_asset(a["name"])}
                                                for a in assets],
                "key": key, "supported": reason is None, "reason": reason,
            }
    return catalog


class ModelDownloader:
    """Resolve one catalogue key, fetch its assets and publish a full unit."""

    def __init__(self, config: WorkerConfig, registry: ModelRegistry,
                 catalog: Path | str | None = None):
        self.config = config
        self.models = registry
        self.path = catalog_path(catalog or config.model_catalog)
        self.catalog: dict[str, dict[str, Any]] = {}
        self.version: int | None = None
        self.available = False
        if not config.model_downloads:
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            self.catalog = normalize_catalog(raw)
            self.version = int(self.path.stat().st_mtime)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, DownloadError) as exc:
            log.warning("model catalogue unavailable: %s", exc)
            self.catalog = {}
        self.available = any(entry["supported"] for entry in self.catalog.values())

    def entry(self, key: Any) -> dict[str, Any]:
        if not isinstance(key, str) or key not in self.catalog:
            raise DownloadError("下载目录里没有这个模型")
        entry = self.catalog[key]
        if not entry["supported"]:
            raise DownloadError(entry.get("reason") or "当前流程暂不支持该模型")
        return entry

    def _digest(self, key: str) -> str:
        return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]

    def _unit_name(self, entry: dict[str, Any]) -> str:
        digest = self._digest(entry["key"])
        if entry["kind"] == "pretrained":
            return f"dl-{digest}-{int(entry['sample_rate']) // 1000}k"
        return f"dl-{digest}"

    def _target(self, entry: dict[str, Any]) -> Path:
        if entry["kind"] == "pretrained":
            return self.models.pretrained_dir / self._unit_name(entry)
        return self.models.separation_dir / "units" / self._unit_name(entry)

    def _matches_existing(self, directory: Path, entry: dict[str, Any]) -> bool:
        meta_path = directory / "download.json"
        if not meta_path.is_file() or is_reparse_point(meta_path):
            return False
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        if not isinstance(meta, dict) or meta.get("catalog_key") != entry["key"]:
            return False
        assets = meta.get("assets")
        expected = {(f"{asset['role']}.pth" if entry["kind"] == "pretrained" else asset["name"]): asset
                    for asset in entry["assets"]}
        if not isinstance(assets, list) or len(assets) != len(expected):
            return False
        for item in assets:
            if not isinstance(item, dict):
                return False
            name = item.get("name")
            size = item.get("size")
            if not isinstance(name, str) or name not in expected or type(size) is not int:
                return False
            catalog_asset = expected.pop(name)
            path = directory / name
            try:
                if is_reparse_point(path) or not path.is_file() or path.stat().st_size != size:
                    return False
                if catalog_asset.get("sha256") and sha256_file(path) != catalog_asset["sha256"]:
                    return False
            except OSError:
                return False
        return True

    def _existing_result(self, directory: Path) -> dict[str, Any]:
        try:
            meta = json.loads((directory / "download.json").read_text(encoding="utf-8"))
            total = sum(int(item["size"]) for item in meta.get("assets", [])
                        if isinstance(item, dict) and isinstance(item.get("size"), int))
        except (OSError, ValueError, KeyError, TypeError):
            total = None
        return {"downloaded_bytes": total or 0, "total_bytes": total, "deduped": True}

    @staticmethod
    def _progress_total(lengths: dict[str, int | None], sizes: dict[str, int]) -> int | None:
        if all(lengths.get(name) for name in lengths):
            return sum(int(lengths[name]) for name in lengths)
        return None

    def _stream(self, url: str, dest: Path, name: str, sizes: dict[str, int],
                lengths: dict[str, int | None], progress: Progress, cancel) -> None:
        offset = dest.stat().st_size if dest.is_file() else 0
        headers = {"User-Agent": "GetMedia-TTS-Worker/1"}
        if offset:
            headers["Range"] = f"bytes={offset}-"
        request = Request(url, headers=headers)
        with urlopen(request, timeout=max(20, min(120, self.config.request_timeout))) as response:
            status = getattr(response, "status", 200)
            raw_length = response.headers.get("Content-Length")
            length = int(raw_length) if raw_length and raw_length.isdigit() else None
            if status == 206:
                content_range = response.headers.get("Content-Range", "")
                if not content_range.startswith(f"bytes {offset}-"):
                    raise DownloadError(f"{name} 的续传范围不一致")
                total_text = content_range.rsplit("/", 1)[-1] if "/" in content_range else ""
                if total_text.isdigit():
                    lengths[name] = int(total_text)
                elif length is not None:
                    lengths[name] = offset + length
                mode = "ab"
                sizes[name] = offset
            else:
                if offset:
                    dest.unlink(missing_ok=True)
                    offset = 0
                lengths[name] = length
                sizes[name] = 0
                mode = "wb"
            with dest.open(mode) as stream:
                while True:
                    if cancel.is_set():
                        raise DownloadCancelled("下载已取消")
                    chunk = response.read(CHUNK)
                    if not chunk:
                        break
                    stream.write(chunk)
                    sizes[name] = sizes.get(name, 0) + len(chunk)
                    if sizes[name] > MAX_ASSET_BYTES or sum(sizes.values()) > MAX_UNIT_BYTES:
                        raise DownloadError("模型下载超出允许的大小")
                    if sizes[name] % (64 * CHUNK) < CHUNK and shutil.disk_usage(dest.parent).free < MIN_FREE_BYTES:
                        raise DownloadError("工作机磁盘空间不足")
                    progress(sum(sizes.values()),
                             self._progress_total(lengths, sizes), "downloading")
                stream.flush()
                os.fsync(stream.fileno())
            actual = dest.stat().st_size
            if length is not None and status != 206 and actual != length:
                raise DownloadError(f"{name} 大小与服务器声明不一致")
            if status == 206 and lengths.get(name) and actual != lengths[name]:
                raise DownloadError(f"{name} 续传后大小不一致")
            if actual <= 0:
                raise DownloadError(f"{name} 下载结果为空")
            lengths[name] = actual
            sizes[name] = actual
            progress(sum(sizes.values()), self._progress_total(lengths, sizes), "downloading")

    def _fetch(self, asset: dict[str, Any], dest: Path, sizes: dict[str, int],
               lengths: dict[str, int | None], progress: Progress, cancel) -> None:
        last_error: Exception | None = None
        succeeded = False
        for attempt in range(MAX_ATTEMPTS):
            url = asset["urls"][attempt % len(asset["urls"])]
            try:
                self._stream(url, dest, asset["name"], sizes, lengths, progress, cancel)
                succeeded = True
                break
            except DownloadCancelled:
                raise
            except (HTTPError, URLError, OSError, ValueError, DownloadError) as exc:
                last_error = exc
                # 416 means our resume offset is stale; drop it and retry from zero.
                if isinstance(exc, HTTPError) and exc.code == 416 and dest.is_file():
                    dest.unlink(missing_ok=True)
                if attempt + 1 >= MAX_ATTEMPTS:
                    break
                if cancel.wait(min(8, 1 << min(attempt + 1, 3))):
                    raise DownloadCancelled("下载已取消") from None
        if not succeeded:
            raise DownloadError(f"{asset['name']} 下载失败：{last_error or '未知错误'}") from last_error
        expected = asset.get("sha256")
        if asset.get("size") is not None and dest.stat().st_size != asset["size"]:
            raise DownloadError(f"{asset['name']} 大小和目录不一致")
        if expected and sha256_file(dest).lower() != expected:
            dest.unlink(missing_ok=True)
            raise DownloadError(f"{asset['name']} SHA-256 校验失败")

    def download(self, key: Any, progress: Progress, cancel) -> dict[str, Any]:
        entry = self.entry(key)
        target = self._target(entry)
        assert_chain_safe(self.models.models_dir, target)
        if target.exists():
            if self._matches_existing(target, entry):
                return self._existing_result(target)
            raise DownloadError("目标位置已有其他模型文件，未覆盖")
        ensure_dir(target.parent)
        staging = target.parent / f".part-{self._digest(entry['key'])}"
        if staging.exists() and (is_reparse_point(staging) or not staging.is_dir()):
            raise DownloadError("下载暂存位置不可用")
        ensure_dir(staging)
        assert_chain_safe(self.models.models_dir, staging)
        expected_names = {asset["name"] for asset in entry["assets"]}
        for leftover in staging.iterdir():
            if leftover.is_file() and leftover.name not in expected_names:
                leftover.unlink(missing_ok=True)
        sizes: dict[str, int] = {}
        lengths = {asset["name"]: asset.get("size") for asset in entry["assets"]}
        if shutil.disk_usage(staging).free < MIN_FREE_BYTES + sum(n or 0 for n in lengths.values()):
            raise DownloadError("工作机磁盘空间不足")
        try:
            for asset in entry["assets"]:
                dest = staging / asset["name"]
                assert_chain_safe(staging, dest)
                if dest.is_file():
                    sizes[asset["name"]] = dest.stat().st_size
                self._fetch(asset, dest, sizes, lengths, progress, cancel)
            progress(sum(sizes.values()), self._progress_total(lengths, sizes), "validating")
            self._structure(entry, staging)
            self._write_metadata(entry, staging)
            if target.exists():
                if self._matches_existing(target, entry):
                    shutil.rmtree(staging, ignore_errors=True)
                    return self._existing_result(target)
                raise DownloadError("目标位置已有其他模型文件，未覆盖")
            os.replace(staging, target)
        except DownloadCancelled:
            raise
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        total = sum(dest.stat().st_size for dest in target.iterdir()
                    if dest.is_file() and dest.name != "download.json")
        return {"downloaded_bytes": total, "total_bytes": total, "deduped": False}

    def _structure(self, entry: dict[str, Any], staging: Path) -> None:
        """Verify the unit can be consumed by the scanned inventory."""
        if entry["kind"] == "pretrained":
            roles = {asset["role"]: asset for asset in entry["assets"]}
            for role in ("g", "d"):
                asset = roles.get(role)
                if asset is None:
                    raise DownloadError("预训练底模缺少 G 或 D")
                source = staging / asset["name"]
                target = staging / ("g.pth" if role == "g" else "d.pth")
                if source != target:
                    os.replace(source, target)
                if not target.is_file() or target.stat().st_size <= 0:
                    raise DownloadError("预训练底模文件为空")
                asset["published_name"] = target.name
        else:
            weights = [asset for asset in entry["assets"]
                       if Path(asset["name"]).suffix.lower() in SEPARATION_WEIGHT_SUFFIXES]
            if len(weights) != 1:
                raise DownloadError("分离模型必须恰好包含一个权重文件")
            if not (staging / weights[0]["name"]).is_file():
                raise DownloadError("分离模型权重文件缺失")

    def _write_metadata(self, entry: dict[str, Any], staging: Path) -> None:
        assets = []
        for asset in entry["assets"]:
            name = asset.get("published_name") or asset["name"]
            path = staging / name
            assets.append({
                "name": name,
                "size": path.stat().st_size,
                "sha256": sha256_file(path),
            })
        payload = {
            "schema": 1,
            "catalog_key": entry["key"],
            "kind": entry["kind"],
            "label": entry["label"],
            "architecture": entry.get("architecture"),
            "sample_rate": entry.get("sample_rate"),
            "downloaded_at": int(time.time()),
            "assets": assets,
        }
        path = staging / "download.json"
        temporary = staging / ".download.json.tmp"
        temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temporary, path)


__all__ = ["DownloadError", "DownloadCancelled", "ModelDownloader", "catalog_path",
           "classify_pretrained_asset", "normalize_catalog"]
