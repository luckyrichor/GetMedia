"""Catalogue downloader: manifest validation, atomic publish, retry and dedupe."""
from __future__ import annotations

import hashlib
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from tools.tts_worker.config import load_config
from tools.tts_worker.downloads import (
    DownloadError,
    ModelDownloader,
    normalize_catalog,
)
from tools.tts_worker.models import ModelRegistry


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def http_files():
    state = {"routes": {}, "failures": {}}

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_args):
            pass

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            data = state["routes"].get(path)
            remaining = state["failures"].get(path, 0)
            if remaining:
                state["failures"][path] = remaining - 1
                self.send_response(500)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if data is None:
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            start = 0
            range_header = self.headers.get("Range", "")
            if range_header.startswith("bytes="):
                start_text = range_header[6:].split("-", 1)[0]
                if start_text.isdigit():
                    start = int(start_text)
            body = data[start:]
            if start:
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}")
            else:
                self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        yield state, base
    finally:
        server.shutdown()
        thread.join(5)
        server.server_close()


def make(tmp_path: Path, catalog: dict, *, downloads: bool = True):
    root = tmp_path / "tts"
    manifest = tmp_path / "model-download-catalog.json"
    manifest.write_text(json.dumps(catalog), encoding="utf-8")
    env = {
        "GETMEDIA_TTS_ROOT": str(root),
        "GETMEDIA_TTS_SERVER": "https://example.invalid",
        "GETMEDIA_TTS_TOKEN": "test-token",
        "GETMEDIA_TTS_MODEL_CATALOG": str(manifest),
        "GETMEDIA_TTS_MODEL_DOWNLOADS": "1" if downloads else "0",
    }
    config = load_config(env)
    config.ensure_layout()
    registry = ModelRegistry(config.models_dir, root=config.root)
    registry.ensure_layout()
    return config, registry, manifest


def sep_entry(url: str, weight: bytes, sidecar: bytes | None = None):
    assets = [{"name": "UVR-DeNoise.pth", "urls": [url + "/w"], "sha256": sha(weight)}]
    if sidecar is not None:
        assets.append({"name": "model.yaml", "urls": [url + "/s"], "sha256": sha(sidecar)})
    return {
        "separation:UVR-DeNoise.pth": {
            "kind": "separation", "label": "UVR DeNoise", "architecture": "VR", "assets": assets,
        }
    }


def pair_entry(url: str, g: bytes, d: bytes):
    return {
        "pretrained:Test Base:32000": {
            "kind": "pretrained", "label": "Test Base", "sample_rate": 32000,
            "architecture": "HiFi-GAN",
            "assets": [
                {"name": "G_Test_32k.pth", "urls": [url + "/g"], "sha256": sha(g)},
                {"name": "D_Test_32k.pth", "urls": [url + "/d"], "sha256": sha(d)},
            ],
        }
    }


def test_catalog_rejects_unsafe_entries_and_marks_demucs_unsupported():
    raw = {
        "separation:../evil.onnx": {
            "kind": "separation", "label": "evil",
            "assets": [{"name": "../evil.onnx", "urls": ["https://x/y"]}],
        },
        "separation:file://evil.onnx": {
            "kind": "separation", "label": "evil",
            "assets": [{"name": "evil.onnx", "urls": ["file:///etc/passwd"]}],
        },
        "separation:htdemucs.yaml": {
            "kind": "separation", "label": "Demucs", "architecture": "Demucs",
            "assets": [{"name": "htdemucs.yaml", "urls": ["https://x/y"]}],
        },
        "pretrained:Odd:44100": {
            "kind": "pretrained", "label": "Odd", "sample_rate": 44100,
            "assets": [
                {"name": "G_Odd.pth", "urls": ["https://x/g"]},
                {"name": "D_Odd.pth", "urls": ["https://x/d"]},
            ],
        },
    }
    catalog = normalize_catalog(raw)
    assert "separation:../evil.onnx" not in catalog
    assert "separation:file://evil.onnx" not in catalog
    # Demucs is structurally valid but explicitly unsupported, not silently downloadable.
    assert catalog["separation:htdemucs.yaml"]["supported"] is False
    assert "Demucs" in catalog["separation:htdemucs.yaml"]["reason"]
    assert catalog["pretrained:Odd:44100"]["supported"] is False


def test_separation_with_sidecar_publishes_atomically_and_is_scanned(tmp_path, http_files):
    state, base = http_files
    weight, sidecar = b"weight-bytes" * 1000, b"sidecar: true\n"
    state["routes"].update({"/w": weight, "/s": sidecar})
    catalog = sep_entry(base, weight, sidecar)
    config, registry, _ = make(tmp_path, catalog)
    downloader = ModelDownloader(config, registry)
    assert downloader.available

    progress: list[tuple[int, int | None, str]] = []
    result = downloader.download("separation:UVR-DeNoise.pth", lambda *a: progress.append(a),
                                 threading.Event())

    assert result["total_bytes"] == len(weight) + len(sidecar)
    assert progress and progress[-1][0] == len(weight) + len(sidecar)
    assert progress[-1][1] == len(weight) + len(sidecar)
    unit = next((config.models_dir / "separation" / "units").iterdir())
    assert unit.name.startswith("dl-")
    assert (unit / "UVR-DeNoise.pth").read_bytes() == weight
    assert (unit / "model.yaml").read_bytes() == sidecar
    assert (unit / "download.json").is_file()

    caps = registry.capabilities()
    assert any(model["label"] == "UVR DeNoise" and model["files"][0]["name"] == "UVR-DeNoise.pth"
               for model in caps["separation"])


def test_pretrained_pair_publishes_g_and_d_and_is_available(tmp_path, http_files):
    state, base = http_files
    g, d = b"G" * 5000, b"D" * 7000
    state["routes"].update({"/g": g, "/d": d})
    config, registry, _ = make(tmp_path, pair_entry(base, g, d))
    downloader = ModelDownloader(config, registry)

    result = downloader.download("pretrained:Test Base:32000", lambda *a: None, threading.Event())
    assert result["downloaded_bytes"] == len(g) + len(d)

    units = [path for path in (config.models_dir / "pretrained").iterdir() if path.is_dir()]
    assert len(units) == 1
    assert (units[0] / "g.pth").read_bytes() == g
    assert (units[0] / "d.pth").read_bytes() == d

    model = next(item for item in registry.capabilities()["pretrained"]
                 if item["label"] == "Test Base")
    assert model["sample_rate"] == 32000
    assert model["g_present"] and model["d_present"] and model["available"]


def test_hash_mismatch_and_failed_fetch_never_publish(tmp_path, http_files):
    state, base = http_files
    weight = b"real-bytes"
    catalog = sep_entry(base, weight)
    catalog["separation:UVR-DeNoise.pth"]["assets"][0]["sha256"] = "0" * 64
    state["routes"]["/w"] = weight
    config, registry, _ = make(tmp_path, catalog)

    with pytest.raises(DownloadError):
        ModelDownloader(config, registry).download(
            "separation:UVR-DeNoise.pth", lambda *a: None, threading.Event())
    units = config.models_dir / "separation" / "units"
    assert not units.exists() or not any(units.iterdir())
    assert registry.capabilities()["separation"] == []


def test_failed_fetch_retries_then_reports_terminal_error(tmp_path, http_files):
    state, base = http_files
    weight = b"retry-me" * 100
    catalog = sep_entry(base, weight)
    state["routes"]["/w"] = weight
    state["failures"]["/w"] = 100  # every attempt fails
    config, registry, _ = make(tmp_path, catalog)

    started = time.monotonic()
    with pytest.raises(DownloadError) as caught:
        ModelDownloader(config, registry).download(
            "separation:UVR-DeNoise.pth", lambda *a: None, threading.Event())
    assert "下载失败" in str(caught.value)
    assert time.monotonic() - started >= 2  # backoff happened, no tight loop
    assert registry.capabilities()["separation"] == []


def test_dedupe_existing_unit_does_not_hit_network(tmp_path, http_files):
    state, base = http_files
    weight = b"once" * 100
    state["routes"]["/w"] = weight
    config, registry, _ = make(tmp_path, sep_entry(base, weight))
    downloader = ModelDownloader(config, registry)
    first = downloader.download("separation:UVR-DeNoise.pth", lambda *a: None, threading.Event())
    assert first["deduped"] is False

    state["routes"].clear()  # any network access would now 404
    second = downloader.download("separation:UVR-DeNoise.pth", lambda *a: None, threading.Event())
    assert second["deduped"] is True
    assert second["downloaded_bytes"] == first["downloaded_bytes"]


def test_existing_user_directory_is_never_overwritten(tmp_path, http_files):
    state, base = http_files
    weight = b"user-owned"
    state["routes"]["/w"] = weight
    config, registry, _ = make(tmp_path, sep_entry(base, weight))
    downloader = ModelDownloader(config, registry)
    target = downloader._target(downloader.entry("separation:UVR-DeNoise.pth"))
    target.mkdir(parents=True)
    keep = target / "user-file.bin"
    keep.write_bytes(b"do not touch")

    with pytest.raises(DownloadError, match="未覆盖"):
        downloader.download("separation:UVR-DeNoise.pth", lambda *a: None, threading.Event())
    assert keep.read_bytes() == b"do not touch"


def test_cancel_before_start_publishes_nothing(tmp_path, http_files):
    state, base = http_files
    weight = b"cancel" * 100
    state["routes"]["/w"] = weight
    config, registry, _ = make(tmp_path, sep_entry(base, weight))
    cancel = threading.Event()
    cancel.set()

    with pytest.raises(Exception):
        ModelDownloader(config, registry).download(
            "separation:UVR-DeNoise.pth", lambda *a: None, cancel)
    assert registry.capabilities()["separation"] == []


def test_manifest_missing_disables_availability(tmp_path):
    config, registry, _ = make(tmp_path, {}, downloads=False)
    downloader = ModelDownloader(config, registry)
    assert downloader.available is False


def test_pretrained_pair_failure_leaves_no_partial_unit(tmp_path, http_files):
    state, base = http_files
    g, d = b"G" * 4000, b"D" * 6000
    state["routes"].update({"/g": g, "/d": d})
    state["failures"]["/d"] = 100
    config, registry, _ = make(tmp_path, pair_entry(base, g, d))

    with pytest.raises(DownloadError):
        ModelDownloader(config, registry).download(
            "pretrained:Test Base:32000", lambda *a: None, threading.Event())

    pretrained = config.models_dir / "pretrained"
    assert [path for path in pretrained.iterdir() if path.is_dir()] == []
    assert registry.capabilities()["pretrained"] == []
