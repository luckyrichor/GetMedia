"""格式转换的纯 ffmpeg 层：探明真实音视频、固定输出编码、时长/体积与执行限额。

这一层**只认本地文件路径与格式键**，不碰数据库、不认账号。所有用户提供的名字都只
作为"展示名"，不会拼进命令行或路径；真正的输入路径由调用方用 uuid 生成。

安全边界（用户明确要求的）：

- 输入扩展名必须是白名单；``m3u8`` / ``pls`` / ``ffconcat`` 一类播放列表不在白名单，
  文件内部再声明 ``concat`` / ``hls`` 也一律拒绝——不能拿一个几十字节的文件让服务器
  去读任意本地路径或远程地址。
- ``ffprobe`` 决定真实媒体类型，不信扩展名。手机改后缀、把音频塞进 .mp4，都按实际
  流判断。
- 输出格式与编码参数都是常量表；用户只能勾键名，命令里没有任何用户字符串。
- 每次转换都有超时、取消检查和单文件/总体积上限；调用方再用一个全局信号量保证
  一台机器同时只跑一个转换。

``ffmpeg`` / ``ffprobe`` 路径沿用裁剪那边的 ``GETMEDIA_FFMPEG`` / ``GETMEDIA_FFPROBE``。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path

# ---------------------------------------------------------------- 白名单

# 只列常见、ffmpeg 能独立解码的容器。播放列表（m3u/m3u8/pls）、拼接脚本（ffconcat）
# 与"引用别的文件"的容器刻意不在里面。
AUDIO_INPUTS: tuple[str, ...] = (
    "mp3", "m4a", "aac", "flac", "wav", "ogg", "oga", "opus", "wma", "aiff", "aif", "alac",
)
VIDEO_INPUTS: tuple[str, ...] = (
    "mp4", "m4v", "mkv", "mov", "webm", "avi", "flv", "ts", "mts", "m2ts", "mpg", "mpeg",
    "wmv", "3gp", "ogv",
)
SUPPORTED_INPUTS: frozenset[str] = frozenset((*AUDIO_INPUTS, *VIDEO_INPUTS))

# 输出：音频源只给音频目标；视频源可以顺带抽出音轨。
AUDIO_OUTPUTS: tuple[str, ...] = ("m4a", "mp3", "flac", "wav")
VIDEO_OUTPUTS: tuple[str, ...] = ("mp4", "mkv", "webm", *AUDIO_OUTPUTS)
OUTPUTS_BY_TYPE: dict[str, tuple[str, ...]] = {
    "audio": AUDIO_OUTPUTS,
    "video": VIDEO_OUTPUTS,
}
AUDIO_OUTPUT_SET = frozenset(AUDIO_OUTPUTS)
VIDEO_OUTPUT_SET = frozenset(("mp4", "mkv", "webm"))

# 输入上限 1000 MiB：nginx 的上传上限是 1024m，multipart 还有边界与头开销，
# 取整 1 GiB 会在边缘先被挡成 413，文案就对不上了。
MAX_INPUT_BYTES = 1000 * 1024**2
MAX_OUTPUT_BYTES = 2 * 1024**3
MAX_TOTAL_OUTPUT_BYTES = 3 * 1024**3
MAX_DURATION_SECONDS = 3 * 3600
MAX_FORMATS = 6
# 单次转换进程的超时；调用方还有整体的任务超时。
CONVERT_TIMEOUT = 1800.0
PROBE_TIMEOUT = 30.0

# 被拒绝的容器（文件内部声明，而不是扩展名）。有些 .mp4 实际是 HLS 播放列表，
# 扩展名看不出来，只能靠 ffprobe 的 format_name。
_DEMUXERS = ",".join((
    "mp3", "mov", "aac", "flac", "wav", "ogg", "asf", "aiff",
    "matroska", "webm", "avi", "flv", "mpegts", "mpeg",
))

# 固定编码参数。音频目标只留音轨；视频目标重新编码成广泛可播的 H.264/AAC 或 VP9/Opus。
_ARGS: dict[str, list[str]] = {
    "m4a": ["-map", "0:a:0?", "-vn", "-sn", "-dn", "-c:a", "aac", "-b:a", "192k"],
    "mp3": ["-map", "0:a:0?", "-vn", "-sn", "-dn", "-c:a", "libmp3lame", "-b:a", "192k"],
    "flac": ["-map", "0:a:0?", "-vn", "-sn", "-dn", "-c:a", "flac"],
    "wav": ["-map", "0:a:0?", "-vn", "-sn", "-dn", "-c:a", "pcm_s16le"],
    "mp4": [
        "-map", "0:v:0?", "-map", "0:a:0?", "-sn", "-dn",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart",
    ],
    "mkv": [
        "-map", "0:v:0?", "-map", "0:a:0?", "-sn", "-dn",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "160k",
    ],
    "webm": [
        "-map", "0:v:0?", "-map", "0:a:0?", "-sn", "-dn",
        "-c:v", "libvpx-vp9", "-crf", "32", "-b:v", "0", "-row-mt", "1", "-cpu-used", "4",
        "-c:a", "libopus", "-b:a", "128k",
    ],
}

_EXT_OF = {key: key for key in (*AUDIO_OUTPUTS, *VIDEO_OUTPUTS)}
# 估算磁盘需要的一个粗口径（字节/秒）。只用于"开始前有没有地方放"，
# 真实大小以转换完的文件为准，超了就失败并保留到 TTL，不会偷偷删。
_EST_BYTES_PER_SEC: dict[str, int] = {
    "m4a": 24_000, "mp3": 24_000, "flac": 120_000, "wav": 192_000,
    "mp4": 1_000_000, "mkv": 1_000_000, "webm": 800_000,
}


class ConvertError(Exception):
    """转换失败。``code`` 是稳定机器码，``detail`` 是给用户看的中文。"""

    def __init__(self, code: str, detail: str, status: int = 400):
        super().__init__(code)
        self.code, self.detail, self.status = code, detail, status


def binary() -> str:
    return os.environ.get("GETMEDIA_FFMPEG", "ffmpeg")


def probe_binary() -> str:
    return os.environ.get("GETMEDIA_FFPROBE", "ffprobe")


def available() -> bool:
    try:
        subprocess.run([binary(), "-version"], capture_output=True, timeout=10, check=True)
        subprocess.run([probe_binary(), "-version"], capture_output=True, timeout=10, check=True)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def ext_of(name: str) -> str:
    """取扩展名（小写、不带点）。没有扩展名返回空串。"""
    return (Path(name or "").suffix.lstrip(".") or "").lower()


def normalize_formats(raw, media_type: str) -> list[str]:
    """校验并去重勾选的输出格式；空列表报错（必须至少选一个）。"""
    allowed = OUTPUTS_BY_TYPE.get(media_type)
    if not allowed:
        raise ConvertError("bad_media_type", "无法识别这个文件的媒体类型")
    if isinstance(raw, str):
        items = raw.split(",")
    elif isinstance(raw, (list, tuple)):
        items = list(raw)
    else:
        items = []
    picked: list[str] = []
    for item in items:
        fmt = (str(item or "")).strip().lower()
        if not fmt:
            continue
        if fmt not in allowed:
            label = "音频" if media_type == "audio" else "视频"
            raise ConvertError("bad_format", f"{fmt.upper()} 不能作为{label}的输出格式")
        if fmt not in picked:
            picked.append(fmt)
    if not picked:
        raise ConvertError("no_formats", "至少要选一个输出格式")
    if len(picked) > MAX_FORMATS:
        raise ConvertError("too_many_formats", f"一次最多选 {MAX_FORMATS} 个输出格式")
    return picked


def output_ext(fmt: str) -> str:
    return _EXT_OF.get(fmt) or fmt


def estimate_output_bytes(formats: list[str], duration: float) -> int:
    """粗估所有目标加起来要多少磁盘。超过总体积上限直接给可读错误。"""
    total = 0
    for fmt in formats:
        per = int(max(duration, 1.0) * _EST_BYTES_PER_SEC.get(fmt, 1_000_000))
        if per > MAX_OUTPUT_BYTES:
            raise ConvertError(
                "output_too_large",
                f"按时长估算，转成 {fmt.upper()} 会超过单文件上限 "
                f"{MAX_OUTPUT_BYTES // 1024**3} GiB，请换更短的文件或别的格式",
                413,
            )
        total += per
    if total > MAX_TOTAL_OUTPUT_BYTES:
        raise ConvertError(
            "output_too_large",
            f"按时长估算，全部输出会超过总上限 {MAX_TOTAL_OUTPUT_BYTES // 1024**3} GiB，"
            "请少选几个格式",
            413,
        )
    return total


def _scrub(text: str) -> str:
    return re.sub(r"(/[\w.\-]+)+/([\w.\-]+)", r"\2", text)


def probe(path: Path, *, timeout: float = PROBE_TIMEOUT) -> dict:
    """用 ffprobe 读真实媒体类型、时长和容器；拒绝播放列表/拼接容器。"""
    cmd = [
        probe_binary(), "-v", "error", "-protocol_whitelist", "file", "-format_whitelist", _DEMUXERS,
        "-print_format", "json",
        "-show_entries", "stream=codec_type:stream_disposition=attached_pic:format=format_name,duration",
        str(path),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout, text=True)
    except subprocess.TimeoutExpired:
        raise ConvertError("probe_timeout", "读取文件信息超时", 504) from None
    except OSError:
        raise ConvertError("no_ffprobe", "服务器没有安装 ffprobe，无法转换", 503) from None
    if proc.returncode != 0:
        tail = (proc.stderr or "").strip().splitlines()
        reason = _scrub(tail[-1] if tail else "无法读取这个文件")
        raise ConvertError("probe_failed", f"这个文件读不出来：{reason}"[:200])
    try:
        data = json.loads(proc.stdout or "{}")
    except ValueError:
        raise ConvertError("probe_failed", "这个文件读不出来（ffprobe 返回的不是有效信息）") from None

    info = data.get("format") or {}
    fmt_name = str(info.get("format_name") or "")
    try:
        duration = float(info.get("duration") or 0)
    except (TypeError, ValueError):
        duration = 0.0
    if not 0 < duration < float("inf"):
        raise ConvertError("bad_duration", "读不出这个文件的时长，可能已经损坏")

    has_audio = has_video = False
    for stream in data.get("streams") or []:
        kind = str(stream.get("codec_type") or "")
        attached = bool((stream.get("disposition") or {}).get("attached_pic"))
        if kind == "audio":
            has_audio = True
        elif kind == "video" and not attached:
            has_video = True
    media_type = "video" if has_video else ("audio" if has_audio else "")
    if not media_type:
        raise ConvertError("no_stream", "文件里没有可转换的音轨或视频")
    return {"media_type": media_type, "duration": duration, "format_name": fmt_name}


def convert(src: Path, dest: Path, fmt: str, *, timeout: float = CONVERT_TIMEOUT,
            cancelled=None, max_bytes: int = MAX_OUTPUT_BYTES) -> None:
    """把一个格式键转换成固定编码写到 ``dest``；不接收任何用户参数。"""
    args = _ARGS.get(fmt)
    if args is None:
        raise ConvertError("bad_format", "不支持的输出格式")
    dest.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        binary(), "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
        "-protocol_whitelist", "file", "-format_whitelist", _DEMUXERS, "-threads", "2",
        "-i", str(src), *args, "-threads", "2", "-fs", str(max_bytes), str(dest),
    ]
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        raise ConvertError("no_ffmpeg", "服务器没有安装 ffmpeg，无法转换", 503) from None
    started = time.monotonic()
    try:
        while True:
            try:
                proc.wait(timeout=0.2)
                break
            except subprocess.TimeoutExpired:
                pass
            if cancelled is not None and cancelled():
                proc.kill()
                proc.wait(timeout=10)
                raise ConvertError("cancelled", "已取消", 409)
            if time.monotonic() - started > timeout:
                proc.kill()
                proc.wait(timeout=10)
                raise ConvertError("convert_timeout", "转换超时了，请换更短的文件或更少的格式", 504)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)
    if proc.returncode != 0:
        raise ConvertError("convert_failed", "转换失败（源文件可能已损坏）", 502)
    if not dest.is_file() or dest.stat().st_size <= 0:
        raise ConvertError("empty_output", "转换出来的是空文件，源文件可能不完整", 502)
    if dest.stat().st_size >= max_bytes:
        raise ConvertError("output_too_large", "转换后的文件超出本次任务的缓存上限", 413)


__all__ = [
    "AUDIO_INPUTS", "VIDEO_INPUTS", "SUPPORTED_INPUTS", "AUDIO_OUTPUTS", "VIDEO_OUTPUTS",
    "OUTPUTS_BY_TYPE", "MAX_INPUT_BYTES", "MAX_OUTPUT_BYTES", "MAX_TOTAL_OUTPUT_BYTES",
    "MAX_DURATION_SECONDS", "MAX_FORMATS", "CONVERT_TIMEOUT", "ConvertError", "available",
    "ext_of", "normalize_formats", "output_ext", "estimate_output_bytes", "probe", "convert",
]
