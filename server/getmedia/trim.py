"""裁剪（trim）的纯 ffmpeg 层：段校验、三种裁剪路径、波形与缩略图。

这个模块**只认文件路径，不碰数据库**——所有"这条属于谁、存到哪个池子、要不要覆盖"
都在 ``trim_api`` 里。这样切分的原因：ffmpeg 的参数组合最容易写错，而它们一旦和权限、
配额、同步语义混在同一个函数里，就没法单独测。

三条裁剪路径（选哪条由调用方按 ``media_type`` / ``precise`` 决定）：

- **视频快速**（``precise=False``）：``-c copy``。不重编码，秒级完成，但切点只能落在
  关键帧上——单段可能前后多出 1–3 秒。多段是"逐段切到临时文件，再用 concat 拼"，
  因为 ``-c copy`` 配不了 ``filter_complex``（滤镜必须先解码）。
- **视频精确**（``precise=True``）：每段重新编码（libx264 + aac），切点准到帧，
  代价是 1 GB 视频要跑几分钟。多段同样逐段编码后 concat——各段参数完全一致，
  所以拼接可以继续走 ``-c copy``。
- **音频**：一律重编码 AAC（m4a）。音频没有"关键帧快速切"这回事（一帧几十毫秒，
  切点偏一点就是爆音），而 AAC 重编码比视频快一个量级。

时间轴派生数据：

- ``waveform_peaks``：解码成 8 kHz 单声道 PCM，按块求峰值再归并到 N 个桶。整段只在
  内存里保留"每 100 ms 一个峰值"的数组，1 小时音频也只占几十 KB。
- ``thumbs_sprite``：``fps=count/时长`` + ``tile`` 一次拼成横向雪碧图，前端用背景定位
  画缩略图条。比"逐帧抽 N 次"快一个数量级（只解码一遍）。

外部依赖：``ffmpeg`` / ``ffprobe``，可用 ``GETMEDIA_FFMPEG`` / ``GETMEDIA_FFPROBE``
指定路径。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import uuid
from array import array
from pathlib import Path

# 段长下限：低于这个值的片段在界面上也拖不出来，留着只会产出爆音或空文件
MIN_SEGMENT_MS = 200
# 一次裁剪最多几段：再多就该分几次剪，否则 concat 的临时文件把磁盘占满
MAX_SEGMENTS = 20
# 视频重编码参数：veryfast 在这个场景比 medium 快 3 倍，画质差异肉眼看不出来
_X264 = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p"]
_AAC = ["-c:a", "aac", "-b:a", "192k"]
# 波形：8 kHz 单声道足够看形状，解码量只有 48 kHz 的 1/6
_WAVE_RATE = 8000
# 每 100 ms 一个峰值块（8000 * 0.1）
_WAVE_BLOCK = _WAVE_RATE // 10


class TrimError(Exception):
    """裁剪失败。``code`` 是稳定机器码，``detail`` 是给用户看的中文。"""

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
        return True
    except (OSError, subprocess.SubprocessError):
        return False


# ---------------------------------------------------------------- 段校验

def normalize_segments(raw, duration_ms: int | None = None) -> list[tuple[int, int]]:
    """校验并规范化段列表，返回按时间排序、互不重叠的 ``[(start_ms, end_ms), ...]``。

    重叠**合并**而不是报错：界面上的拖拽与输入框各自取整，端点差 1–2 ms 很常见，
    这种"重叠"不是用户意图，拒掉只会让人反复重试。
    """
    if not isinstance(raw, (list, tuple)) or not raw:
        raise TrimError("bad_segments", "至少要保留一段")
    if len(raw) > MAX_SEGMENTS:
        raise TrimError("too_many_segments", f"一次最多 {MAX_SEGMENTS} 段")
    parsed: list[tuple[int, int]] = []
    for item in raw:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            raise TrimError("bad_segments", "每一段要写成 [起点, 终点]（毫秒）")
        try:
            start, end = int(round(float(item[0]))), int(round(float(item[1])))
        except (TypeError, ValueError):
            raise TrimError("bad_segments", "段的起点和终点必须是数字") from None
        if start < 0:
            raise TrimError("bad_segments", "起点不能是负数")
        if end <= start:
            raise TrimError("bad_segments", "终点必须大于起点")
        if duration_ms is not None:
            start, end = min(start, duration_ms), min(end, duration_ms)
            if end - start < MIN_SEGMENT_MS:
                continue                      # 被时长裁没了，直接丢掉
        if end - start < MIN_SEGMENT_MS:
            raise TrimError("segment_too_short", f"每段至少 {MIN_SEGMENT_MS} 毫秒")
        parsed.append((start, end))
    if not parsed:
        raise TrimError("segments_out_of_range", "选中的范围超出了文件时长")
    parsed.sort()
    merged: list[list[int]] = [list(parsed[0])]
    for start, end in parsed[1:]:
        if start <= merged[-1][1]:            # 重叠或首尾相接：并成一段
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    if len(merged) > MAX_SEGMENTS:
        raise TrimError("too_many_segments", f"一次最多 {MAX_SEGMENTS} 段")
    return [(a, b) for a, b in merged]


# ---------------------------------------------------------------- 时长

def probe_duration(path: Path, *, timeout: float = 30.0) -> float | None:
    """读时长（秒）。读不到返回 ``None``——调用方据此跳过"按总长裁剪"那一步。"""
    try:
        out = subprocess.run(
            [probe_binary(), "-v", "error", "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=1", str(path)],
            capture_output=True, timeout=timeout, text=True, check=True,
        ).stdout.strip()
        value = float(out)
        return value if value > 0 else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


# ---------------------------------------------------------------- 执行

def _run(args: list[str], *, timeout: float) -> None:
    try:
        proc = subprocess.run([binary(), "-hide_banner", "-loglevel", "error", *args],
                              capture_output=True, timeout=timeout, text=True)
    except subprocess.TimeoutExpired:
        raise TrimError("trim_timeout", "裁剪超时了，换短一点的范围或改用快速模式", 504) from None
    except OSError:
        raise TrimError("no_ffmpeg", "服务器没有安装 ffmpeg，无法裁剪", 503) from None
    if proc.returncode != 0:
        # stderr 是 ffmpeg 的诊断，只取最后一行，且把绝对路径换成文件名
        tail = (proc.stderr or "").strip().splitlines()
        reason = tail[-1] if tail else f"退出码 {proc.returncode}"
        raise TrimError("ffmpeg_failed", f"裁剪失败：{_scrub(reason)}"[:200], 502)


def _scrub(text: str) -> str:
    """把 ffmpeg 诊断里的绝对路径换成文件名，避免把服务器目录结构带到界面上。"""
    return re.sub(r"(/[\w.\-]+)+/([\w.\-]+)", r"\2", text)


def _concat(parts: list[Path], dest: Path, out_dir: Path, *, timeout: float) -> None:
    listing = out_dir / f"{uuid.uuid4().hex}.txt"
    # concat 的 list 文件用单引号包路径，路径里的单引号要转义
    listing.write_text("".join("file '%s'\n" % str(p).replace("'", "'\\''") for p in parts),
                       encoding="utf-8")
    try:
        _run(["-f", "concat", "-safe", "0", "-i", str(listing),
              "-c", "copy", "-movflags", "+faststart", str(dest)], timeout=timeout)
    finally:
        listing.unlink(missing_ok=True)


def run(src: Path, out_dir: Path, segments: list[tuple[int, int]], media_type: str, *,
        precise: bool = False, timeout: float = 1800.0, cancelled=None) -> tuple[Path, float]:
    """按段裁出一个新文件，返回（路径, 时长秒）。``out_dir`` 由调用方负责清理。"""
    if not available():
        raise TrimError("no_ffmpeg", "服务器没有安装 ffmpeg，无法裁剪", 503)
    out_dir.mkdir(parents=True, exist_ok=True)
    ext = "m4a" if media_type == "audio" else "mp4"
    dest = out_dir / f"trim-{uuid.uuid4().hex}.{ext}"
    # 音频没有"关键帧快速切"这回事，一律重编码；视频才看 precise
    reencode = media_type == "audio" or precise
    maps = ["-map", "0:a:0?"] if media_type == "audio" else ["-map", "0:v:0?", "-map", "0:a:0?"]
    codec = _AAC if media_type == "audio" else ([*_X264, *_AAC] if reencode else ["-c", "copy"])

    if len(segments) == 1 and not reencode:
        start, end = segments[0]
        _run(["-ss", f"{start / 1000:.3f}", "-t", f"{(end - start) / 1000:.3f}",
              "-i", str(src), *maps, *codec, "-avoid_negative_ts", "make_zero",
              "-movflags", "+faststart", str(dest)], timeout=timeout)
        return dest, (end - start) / 1000

    parts: list[Path] = []
    try:
        for index, (start, end) in enumerate(segments):
            if cancelled is not None and cancelled():
                raise TrimError("cancelled", "已取消", 409)
            part = out_dir / f"part{index:02d}.{ext}"
            _run(["-ss", f"{start / 1000:.3f}", "-t", f"{(end - start) / 1000:.3f}",
                  "-i", str(src), *maps, *codec, "-avoid_negative_ts", "make_zero",
                  str(part)], timeout=timeout)
            parts.append(part)
        if len(parts) == 1:
            parts[0].replace(dest)
        else:
            _concat(parts, dest, out_dir, timeout=timeout)
    finally:
        for part in parts:
            part.unlink(missing_ok=True)
    if not dest.is_file() or dest.stat().st_size <= 0:
        raise TrimError("empty_output", "裁出来的文件是空的，可能是源文件不完整", 502)
    return dest, sum(b - a for a, b in segments) / 1000


# ---------------------------------------------------------------- 波形

def waveform_peaks(path: Path, buckets: int, *, timeout: float = 180.0) -> list[int]:
    """解码成 8 kHz 单声道，按块求峰值，再归并到 ``buckets`` 个桶（0–1000）。

    流式读取而不是一次性读完整段：1 小时音频的 PCM 是 57 MB，整段读进来只是浪费内存，
    而"每 100 ms 一个峰值"的中间数组只有 3.6 万个整数。
    """
    if not available():
        raise TrimError("no_ffmpeg", "服务器没有安装 ffmpeg，无法生成波形", 503)
    buckets = max(32, min(int(buckets), 8000))
    peaks: list[int] = []
    block = array("h")
    proc = subprocess.Popen(
        [binary(), "-hide_banner", "-loglevel", "error", "-i", str(path),
         "-vn", "-ac", "1", "-ar", str(_WAVE_RATE), "-f", "s16le", "-"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    )
    try:
        assert proc.stdout is not None
        while True:
            chunk = proc.stdout.read(64 * 1024)
            if not chunk:
                break
            samples = array("h")
            samples.frombytes(chunk[: len(chunk) // 2 * 2])
            block.extend(samples)
            # 攒够一个块就记一次峰值，剩下的留到下一轮
            while len(block) >= _WAVE_BLOCK:
                window = block[:_WAVE_BLOCK]
                del block[:_WAVE_BLOCK]
                peaks.append(max(max(window), -min(window)))
    finally:
        if proc.poll() is None:
            proc.kill()
        if proc.stdout is not None:
            proc.stdout.close()
        proc.wait(timeout=10)
    if block:                                  # 收尾的不足一块，也算一个
        peaks.append(max(max(block), -min(block)))
    if not peaks:
        return []
    return _resample(peaks, buckets)


def _resample(peaks: list[int], buckets: int) -> list[int]:
    """把任意长度的峰值序列压成恰好 ``buckets`` 个，并归一化到 0–1000。

    归一化是刻意的：一个音量很小的文件如果按绝对值画，整条几乎是一条平线，
    看不出"哪里有声、哪里是静音"——而这正是时间轴要回答的问题。
    """
    if len(peaks) <= buckets:
        # 太短：线性插值补到 buckets，画出来不会挤在左边
        out = []
        for i in range(buckets):
            pos = i * (len(peaks) - 1) / max(buckets - 1, 1)
            lo = int(pos)
            hi = min(lo + 1, len(peaks) - 1)
            frac = pos - lo
            out.append(int(peaks[lo] * (1 - frac) + peaks[hi] * frac))
    else:
        out = []
        for i in range(buckets):
            lo = i * len(peaks) // buckets
            hi = max(lo + 1, (i + 1) * len(peaks) // buckets)
            out.append(max(peaks[lo:hi]))
    top = max(out) or 1
    return [int(v * 1000 / top) for v in out]


# ---------------------------------------------------------------- 缩略图

def thumbs_sprite(path: Path, count: int, dest: Path, *, width: int = 160,
                  timeout: float = 180.0) -> Path:
    """抽 ``count`` 帧拼一张横向雪碧图（JPEG）。时长读不到时按 60 秒估。"""
    if not available():
        raise TrimError("no_ffmpeg", "服务器没有安装 ffmpeg，无法生成缩略图", 503)
    count = max(1, min(int(count), 60))
    duration = probe_duration(path) or 60.0
    # fps 太低会抽不满 count 帧（tile 后面就空着），太高会抽多
    fps = count / duration if duration > 0 else 1.0
    dest.parent.mkdir(parents=True, exist_ok=True)
    _run(["-i", str(path), "-vf",
          f"fps={fps:.6f},scale={width}:-2,tile={count}x1",
          "-frames:v", "1", "-q:v", "4", "-y", str(dest)], timeout=timeout)
    if not dest.is_file() or dest.stat().st_size <= 0:
        raise TrimError("thumbs_failed", "抽帧失败，这个文件可能不是视频", 502)
    return dest


def dumps(segments: list[tuple[int, int]]) -> str:
    return json.dumps([[int(a), int(b)] for a, b in segments], separators=(",", ":"))


def loads(raw: str) -> list[tuple[int, int]]:
    try:
        data = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    out = []
    for item in data if isinstance(data, list) else []:
        if isinstance(item, (list, tuple)) and len(item) == 2:
            out.append((int(item[0]), int(item[1])))
    return out
