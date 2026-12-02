"""Worker configuration.

Everything is resolved from explicit paths so the same code can run on the
Windows host (``E:\\TTS``) and in Linux unit tests (``tmp_path``).  Secrets are
only read from environment variables and are never written to disk or logs.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

from .paths import PathSafetyError, assert_chain_safe, ensure_dir

DEFAULT_ROOT = Path("E:/TTS") if os.name == "nt" else Path.home() / "GetMediaTTS"

ENV_ROOT = "GETMEDIA_TTS_ROOT"
ENV_SERVER = "GETMEDIA_TTS_SERVER"
ENV_TOKEN = "GETMEDIA_TTS_TOKEN"  # leakscan:allow 环境变量名
ENV_BOOT = "GETMEDIA_TTS_BOOT_ID"
ENV_PYTHON = "GETMEDIA_TTS_PYTHON"
ENV_APPLIO = "GETMEDIA_TTS_APPLIO_CORE"
ENV_FFMPEG = "GETMEDIA_TTS_FFMPEG"
ENV_CA = "GETMEDIA_TTS_CA_FILE"

# Optional per-directory overrides.  Keys match the WorkerConfig property
# names; values name the environment variable read from worker.env.  Every
# override must stay below ENV_ROOT and is checked before anything is created.
DIR_ENV_KEYS = {
    "tasks": "GETMEDIA_TTS_TASKS_DIR",
    "models": "GETMEDIA_TTS_MODELS_DIR",
    "work": "GETMEDIA_TTS_WORK_DIR",
    "run": "GETMEDIA_TTS_RUN_DIR",
    "temp": "GETMEDIA_TTS_TEMP_DIR",
    "cache": "GETMEDIA_TTS_CACHE_DIR",
}


class ConfigError(ValueError):
    """Configuration is missing or unsafe."""


@dataclass(frozen=True)
class WorkerConfig:
    root: Path
    server_url: str
    token: str = field(repr=False)
    python_exe: Path
    applio_core: Path
    ffmpeg: Path | None = None
    boot_id: str = ""
    ca_file: Path | None = None

    # Network behaviour
    poll_interval: float = 2.0
    heartbeat_interval: float = 5.0
    request_timeout: float = 60.0
    upload_timeout: float = 600.0
    finish_retries: int = 5

    # Model catalogue downloads (explicit admin action only).  The flag is
    # advertised in capabilities so older workers are visible as unsupported.
    model_downloads: bool = True
    model_catalog: Path | None = None

    # Engine defaults (the values used by the existing Windows pipeline)
    gpu: str = "0"
    cpu_cores: int = 4
    f0_method: str = "rmvpe"
    sample_rate: int = 40000
    ort_preload: bool = True
    torch_dll_dir: Path | None = None
    use_autocast: bool = True

    vr_params: Mapping[str, object] = field(
        default_factory=lambda: {
            "batch_size": 1,
            "window_size": 512,
            "aggression": 5,
            "enable_tta": False,
            "high_end_process": False,
            "enable_post_process": False,
            "post_process_threshold": 0.2,
        }
    )
    mdx_params: Mapping[str, object] = field(
        default_factory=lambda: {
            "segment_size": 256,
            "overlap": 0.25,
            "batch_size": 1,
            "hop_length": 1024,
            "enable_denoise": False,
        }
    )

    # Limits
    max_input_bytes: int = 8 * 1024**3
    max_output_bytes: int = 8 * 1024**3
    max_dataset_bytes: int = 4 * 1024**3
    min_free_bytes: int = 2 * 1024**3
    log_tail_chars: int = 32768
    allow_external_tools: bool = False
    command_timeout: float = 24 * 3600

    # Optional directory overrides loaded from worker.env (see DIR_ENV_KEYS).
    # Any directory not overridden keeps its historical location below root.
    dir_overrides: Mapping[str, Path] = field(default_factory=dict, repr=False)

    # ---- derived locations -------------------------------------------------
    def _dir(self, name: str, default: Path) -> Path:
        return Path(self.dir_overrides.get(name, default))

    @property
    def work_dir(self) -> Path:
        return self._dir("work", self.root / "work")

    @property
    def tasks_dir(self) -> Path:
        return self._dir("tasks", self.root / "tasks")

    @property
    def temp_dir(self) -> Path:
        return self._dir("temp", self.work_dir / "temp")

    @property
    def imports_dir(self) -> Path:
        return self._dir("imports", self.work_dir / "imports")

    @property
    def cache_dir(self) -> Path:
        return self._dir("cache", self.work_dir / "cache")

    @property
    def models_dir(self) -> Path:
        return self._dir("models", self.root / "models")

    @property
    def logs_dir(self) -> Path:
        return self.root / "logs"

    @property
    def run_dir(self) -> Path:
        return self._dir("run", self.root / "run")

    @property
    def bin_dir(self) -> Path:
        return self.root / "bin"

    @property
    def applio_root(self) -> Path:
        return self.applio_core.parent

    def _layout_dirs(self) -> tuple[Path, ...]:
        return (
            self.work_dir,
            self.tasks_dir,
            self.temp_dir,
            self.imports_dir,
            self.cache_dir,
            self.models_dir,
            self.logs_dir,
            self.run_dir,
        )

    def layout_paths(self) -> dict[str, Path]:
        return {
            "work": self.work_dir,
            "tasks": self.tasks_dir,
            "temp": self.temp_dir,
            "imports": self.imports_dir,
            "cache": self.cache_dir,
            "models": self.models_dir,
            "logs": self.logs_dir,
            "run": self.run_dir,
        }

    def check_layout(self) -> None:
        """Reject directory collisions and non-directory targets.

        Task folders and the model library are written by different code paths
        (the former owned by the worker, the latter only by the registration
        flow), so neither may equal or contain any other writable directory.
        Nesting ``temp``/``cache`` inside ``work`` stays legal.
        """

        paths = self.layout_paths()
        for name in ("tasks", "models"):
            for other_name, other in paths.items():
                if other_name == name:
                    continue
                if _same_or_nested(paths[name], other):
                    raise ConfigError(
                        f"{name} directory must not equal or overlap {other_name}: "
                        f"{paths[name]} vs {other}"
                    )
        for name, path in paths.items():
            if path.exists() and not path.is_dir():
                raise ConfigError(f"{name} directory is not a directory: {path}")

    def ensure_layout(self) -> None:
        # Validate every directory before creating any of them: a bad override
        # must not leave half of the layout behind.
        for path in self._layout_dirs():
            assert_chain_safe(self.root, path)
        self.check_layout()
        for path in self._layout_dirs():
            ensure_dir(path)

    def validate(self) -> None:
        if not self.server_url:
            raise ConfigError("server URL is required")
        if not self.server_url.startswith(("http://", "https://")):
            raise ConfigError("server URL must be http(s)")
        if not self.token.strip():
            raise ConfigError(f"{ENV_TOKEN} is required")
        self._check_tool(self.python_exe, "python executable")
        self._check_tool(self.applio_core, "Applio core.py")
        if self.ffmpeg is not None:
            self._check_tool(self.ffmpeg, "ffmpeg")
        if self.ca_file is not None and not self.ca_file.is_file():
            raise ConfigError(f"CA file does not exist: {self.ca_file}")
        if self.ca_file is not None:
            self._check_tool(self.ca_file, "CA file")
        if self.torch_dll_dir is not None:
            assert_chain_safe(self.root, self.torch_dll_dir)
        if not (1 <= int(self.cpu_cores) <= 64):
            raise ConfigError("cpu_cores must be between 1 and 64")
        if not (0.0 < self.heartbeat_interval <= 60.0):
            raise ConfigError("heartbeat_interval must be in (0, 60]")
        if self.poll_interval < 0.1:
            raise ConfigError("poll_interval must be >= 0.1")

    def _check_tool(self, path: Path, label: str) -> None:
        path = Path(path)
        if not path.is_file():
            raise ConfigError(f"{label} does not exist: {path}")
        if not self.allow_external_tools:
            try:
                assert_chain_safe(self.root, path)
            except PathSafetyError as exc:
                raise ConfigError(
                    f"{label} must live below {self.root} (set allow_external_tools for tests): {path}"
                ) from exc

    def child_env(self, extra: Mapping[str, str] | None = None) -> dict[str, str]:
        """Build a minimal environment for Applio / audio-separator.

        The worker token is deliberately never inherited.  Only variables that
        affect DLL lookup, caches and the operating system are passed through.
        """

        keep_exact = {
            "SystemRoot",
            "SystemDrive",
            "WINDIR",
            "COMSPEC",
            "PATHEXT",
            "NUMBER_OF_PROCESSORS",
            "PROCESSOR_ARCHITECTURE",
            "USERPROFILE",
            "HOMEDRIVE",
            "HOMEPATH",
            "APPDATA",
            "LOCALAPPDATA",
            "PROGRAMDATA",
            "PROGRAMFILES",
            "PROGRAMFILES(X86)",
            "PROGRAMW6432",
            "COMMONPROGRAMFILES",
            "COMMONPROGRAMFILES(X86)",
            "COMMONPROGRAMW6432",
            "DRIVERDATA",
            "USERNAME",
            "PUBLIC",
            "TEMP",
            "TMP",
            "PATH",
        }
        env: dict[str, str] = {}
        keep_upper = {key.upper() for key in keep_exact}
        for key, value in os.environ.items():
            if key.upper() in keep_upper:
                env[key] = value
        windows_root = os.environ.get("SystemRoot", r"C:\Windows")
        env["SYSTEMROOT"] = windows_root
        temp = str(self.temp_dir)
        env["TEMP"] = temp
        env["TMP"] = temp
        env["TMPDIR"] = temp
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"
        env["HF_HOME"] = str(self.cache_dir / "hf")
        env["TORCH_HOME"] = str(self.cache_dir / "torch")
        env["TORCHINDUCTOR_CACHE_DIR"] = str(self.cache_dir / "torchinductor")
        env["TORCH_EXTENSIONS_DIR"] = str(self.cache_dir / "torch_extensions")
        env["TRITON_CACHE_DIR"] = str(self.cache_dir / "triton")
        env["XDG_CACHE_HOME"] = str(self.cache_dir)
        env["HF_HUB_OFFLINE"] = "1"
        env["PIP_CACHE_DIR"] = str(self.cache_dir / "pip")
        env["CUDA_CACHE_PATH"] = str(self.cache_dir / "cuda")
        env["NUMBA_CACHE_DIR"] = str(self.cache_dir / "numba")
        env["MPLCONFIGDIR"] = str(self.cache_dir / "matplotlib")
        home = str(ensure_dir(self.work_dir / "home"))
        for variable in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA"):
            env[variable] = home
        if os.name == "nt":
            env["HOMEDRIVE"], env["HOMEPATH"] = os.path.splitdrive(home)
        path_parts = [str(self.bin_dir), str(self.python_exe.parent / "Library/bin")]
        if self.torch_dll_dir is not None:
            path_parts.append(str(self.torch_dll_dir))
        if os.name == "nt":
            windows = Path(windows_root)
            path_parts.extend((str(windows / "System32"), str(windows),
                               r"C:\Program Files\NVIDIA Corporation\NVSMI"))
        else:
            path_parts.append(os.defpath)
        env["PATH"] = os.pathsep.join(part for part in path_parts if part)
        if extra:
            for key, value in extra.items():
                if not key or "\x00" in key or "\x00" in str(value):
                    raise ConfigError("invalid child environment entry")
                env[str(key)] = str(value)
        return env


def _same_or_nested(first: Path, second: Path) -> bool:
    """True when the paths are equal or one contains the other (lexically)."""

    left = os.path.normcase(os.path.normpath(os.path.abspath(first)))
    right = os.path.normcase(os.path.normpath(os.path.abspath(second)))
    if left == right:
        return True
    try:
        common = os.path.commonpath([left, right])
    except ValueError:  # different drives on Windows
        return False
    return common == left or common == right


def _resolve_dir(root: Path, env_name: str, raw: str) -> Path:
    """Resolve one directory override and reject it before any mkdir.

    Relative values are joined to ``root``.  Absolute values may point
    elsewhere on the same drive but must still be a strict subdirectory of
    ``root``; symlinks and Windows reparse points anywhere on the existing
    chain are refused.  Nothing is created here.
    """

    value = str(raw).strip()
    if not value:
        raise ConfigError(f"{env_name} must not be empty")
    if "\x00" in value:
        raise ConfigError(f"{env_name} contains a NUL byte")
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = root / path
    path = Path(os.path.abspath(path))
    try:
        common = Path(os.path.commonpath([str(root), str(path)]))
    except ValueError as exc:  # different drives on Windows
        raise ConfigError(f"{env_name} must stay below {root}: {path}") from exc
    if os.path.normcase(str(common)) != os.path.normcase(str(root)):
        raise ConfigError(f"{env_name} escapes {root}: {path}")
    if os.path.normcase(str(path)) == os.path.normcase(str(root)):
        raise ConfigError(f"{env_name} must be a subdirectory of {root}, not root itself")
    try:
        assert_chain_safe(root, path)
    except PathSafetyError as exc:
        raise ConfigError(f"{env_name} is not a safe path ({exc})") from exc
    return path


def load_config(env: Mapping[str, str] | None = None) -> WorkerConfig:
    source = os.environ if env is None else env
    root = Path(source.get(ENV_ROOT) or DEFAULT_ROOT).expanduser()
    root = Path(os.path.abspath(root))
    dir_overrides: dict[str, Path] = {}
    for name, env_name in DIR_ENV_KEYS.items():
        raw = source.get(env_name)
        if raw is not None and str(raw).strip():
            dir_overrides[name] = _resolve_dir(root, env_name, raw)
    python_exe = Path(
        source.get(ENV_PYTHON) or (root / "applio" / "env" / "python.exe")
    )
    applio_core = Path(source.get(ENV_APPLIO) or (root / "applio" / "core.py"))
    ffmpeg_raw = source.get(ENV_FFMPEG)
    ffmpeg = Path(ffmpeg_raw) if ffmpeg_raw else (root / "bin" / "ffmpeg.exe")
    if not ffmpeg.exists():
        ffmpeg = None
    ca_raw = source.get(ENV_CA)
    token = source.get(ENV_TOKEN, "")
    if token and token != token.strip():
        raise ConfigError(f"{ENV_TOKEN} contains surrounding whitespace")
    try:
        cores = int(source.get("GETMEDIA_TTS_CPU_CORES", "4"))
    except ValueError as exc:
        raise ConfigError("GETMEDIA_TTS_CPU_CORES must be an integer") from exc
    try:
        min_free_mb = int(source.get("GETMEDIA_TTS_MIN_FREE_MB", "2048"))
    except ValueError as exc:
        raise ConfigError("GETMEDIA_TTS_MIN_FREE_MB must be a positive integer") from exc
    if min_free_mb < 1:
        raise ConfigError("GETMEDIA_TTS_MIN_FREE_MB must be a positive integer")
    config = WorkerConfig(
        root=root,
        server_url=(source.get(ENV_SERVER) or "").rstrip("/"),
        token=token,
        python_exe=python_exe,
        applio_core=applio_core,
        ffmpeg=ffmpeg,
        boot_id=source.get(ENV_BOOT, ""),
        ca_file=Path(ca_raw) if ca_raw else None,
        cpu_cores=cores,
        min_free_bytes=min_free_mb * 1024**2,
        gpu=source.get("GETMEDIA_TTS_GPU", "0"),
        f0_method=source.get("GETMEDIA_TTS_F0", "rmvpe"),
        sample_rate=int(source.get("GETMEDIA_TTS_SAMPLE_RATE", "40000")),
        ort_preload=source.get("GETMEDIA_TTS_ORT_PRELOAD", "1") not in {"0", "false", "False"},
        torch_dll_dir=(
            Path(source["GETMEDIA_TTS_TORCH_DLL_DIR"])
            if source.get("GETMEDIA_TTS_TORCH_DLL_DIR")
            else None
        ),
        allow_external_tools=os.name != "nt" and source.get("GETMEDIA_TTS_ALLOW_EXTERNAL_TOOLS") == "1",
        model_downloads=source.get("GETMEDIA_TTS_MODEL_DOWNLOADS", "1") not in {"0", "false", "False"},
        model_catalog=(Path(source["GETMEDIA_TTS_MODEL_CATALOG"])
                       if source.get("GETMEDIA_TTS_MODEL_CATALOG") else None),
        dir_overrides=dir_overrides,
    )
    config.check_layout()
    return config
