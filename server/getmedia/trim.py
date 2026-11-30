"""裁剪（trim）的纯 ffmpeg 层：段校验、三种裁剪路径、波形与缩略图。

这个模块**只认文件路径，不碰数据库**——所有"这条属于谁、存到哪个池子、要不要覆盖"
都在 ``trim_api`` 里。这样切分的原因：ffmpeg 的参数组合最容易写错，而它们一旦和权限、
配额、同步语义混在同一个函数里，就没法单独测。

三条裁剪路径（选哪条由调用方按 ``media_type`` / ``precise`` 决定）：

- **视频快速**（``precise=False``）：``-c copy``。不重编码，秒级完成，但只能在关键帧上
  起切，所以**先把每段的两端吸附到关键帧**（起点退到前一个、终点推到后一个），再按吸附
  后的区间切——不吸附的话 ffmpeg 会把每段都悄悄拉长到"前一个关键帧 → 请求终点"，
  实测请求 4 秒能切出 10 秒。多段是"逐段切到临时文件，再用 concat 拼"，因为 ``-c copy``
  配不了 ``filter_complex``（滤镜必须先解码）。两种吸附后"其实没剪成"的情况会报
  ``need_precise`` 让用户勾精确，而不是默默给一个错的结果：整段都切不动（关键帧太稀疏）、
  以及要剪掉的间隔比关键帧间隔还短（两段会并成一段）。返回的时长是**量出来的**真实时长。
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
from bisect import bisect_left, bisect_right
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


def keyframe_times(path: Path, *, timeout: float = 120.0) -> list[float] | None:
    """视频关键帧时间点（秒，升序）。读不到返回 ``None``（调用方按"吸附不了"处理）。

    ``-skip_frame nokey`` 只解关键帧的包头，1 小时的视频也是秒级。
    """
    try:
        out = subprocess.run(
            [probe_binary(), "-v", "error", "-select_streams", "v:0",
             "-skip_frame", "nokey", "-show_entries", "frame=pts_time",
             "-of", "default=nw=1:nk=1", str(path)],
            capture_output=True, timeout=timeout, text=True, check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    times: list[float] = []
    for line in out.splitlines():
        try:
            value = float(line.strip())
        except ValueError:
            continue
        if value >= 0:
            times.append(value)
    return times or None


def snap_to_keyframes(segments: list[tuple[int, int]], keys: list[float],
                      *, duration_ms: int | None = None) -> list[tuple[int, int]]:
    """把段的两端吸附到关键帧：起点退到**前一个**关键帧，终点推到**后一个**关键帧。

    为什么必须吸附：``-c copy`` 只能在关键帧上起切。输入侧 ``-ss`` 落在两个关键帧之间时，
    ffmpeg 会从**前一个关键帧**开始拷，``-t`` 却按请求的起点算——实测请求 4 秒能切出
    10 秒（每段都被悄悄拉长到"前一个关键帧 → 请求终点"）。与其让 ffmpeg 自作主张，
    不如先把端点对齐好，切出来的时长就是真的。

    终点为什么往后推而不是往前收：往后推保证**用户要的那段一定在里面**（多留一点画面），
    往前收会悄悄换成别的内容——少几秒能接受，切错段不能。
    """
    if not keys:
        return segments
    key_ms = sorted({int(round(k * 1000)) for k in keys})
    out: list[tuple[int, int]] = []
    for start, end in segments:
        i = bisect_right(key_ms, start) - 1
        begin = key_ms[i] if i >= 0 else 0
        j = bisect_left(key_ms, end)
        finish = key_ms[j] if j < len(key_ms) else (duration_ms if duration_ms is not None else end)
        if duration_ms is not None:
            finish = min(finish, duration_ms)
        if finish - begin >= MIN_SEGMENT_MS:
            out.append((begin, finish))
    if not out:
        return []
    # 吸附后相邻两段可能重叠（同一个关键帧区间里切了两刀），并起来
    out.sort()
    merged: list[list[int]] = [list(out[0])]
    for begin, finish in out[1:]:
        if begin <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], finish)
        else:
            merged.append([begin, finish])
    return [(a, b) for a, b in merged]


def _cut(src: Path, dest: Path, start: int, end: int, *, maps: list[str], codec: list[str],
         input_seek: bool, timeout: float, faststart: bool = False) -> None:
    """切一段。``input_seek`` 为假时改成输出侧 seek（关键帧信息拿不到时的退路）。

    刻意**不加** ``-avoid_negative_ts make_zero``：带 B 帧的视频首包 DTS 是负的，
    make_zero 会把整段 PTS 一起往后推，于是文件开头多出一段空白、时长也虚长
    （实测 1 秒的段变成 1.2 秒）。交给 mp4 复用器写编辑列表更干净，拼接也照样能用。
    """
    span = ["-ss", f"{start / 1000:.3f}", "-t", f"{(end - start) / 1000:.3f}"]
    head = [*span, "-i", str(src)] if input_seek else ["-i", str(src), *span]
    tail = ["-movflags", "+faststart"] if faststart else []
    _run([*head, *maps, *codec, *tail, str(dest)], timeout=timeout)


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

    input_seek = True
    if not reencode:
        total = probe_duration(src)
        total_ms = int(round(total * 1000)) if total else None
        keys = keyframe_times(src)
        if keys is None:
            # 关键帧读不到（罕见）：退回输出侧 seek，至少时长是对的
            input_seek = False
        else:
            snapped = snap_to_keyframes(segments, keys, duration_ms=total_ms)
            if not snapped:
                raise TrimError("need_precise", "这一段里没有可切的关键帧，勾选「精确到帧」再试", 409)
            # 吸附后段数变少 = 用户要剪掉的某段间隔被关键帧吃掉了（两段并成了一段），
            # 那一段就等于没剪。这种情况必须说清楚，不能默默给一个"没剪掉"的结果。
            if len(snapped) < len(segments):
                raise TrimError("need_precise",
                                "快速模式只能按关键帧切，这两段之间的间隔剪不掉；勾选「精确到帧」再试", 409)
            # 关键帧稀疏到"整段都切不动"（吸附后就是整个文件）：这时候给用户一个
            # 原样返回的文件只会让人以为剪成功了，不如直接说清楚要勾精确。
            if (total_ms and len(snapped) == 1 and snapped[0] == (0, total_ms)
                    and segments != snapped):
                raise TrimError("need_precise", "这个文件的关键帧太稀疏，快速模式切不动，请勾选「精确到帧」", 409)
            segments = snapped

    if len(segments) == 1:
        start, end = segments[0]
        _cut(src, dest, start, end, maps=maps, codec=codec, input_seek=input_seek,
             timeout=timeout, faststart=True)
        if not dest.is_file() or dest.stat().st_size <= 0:
            raise TrimError("empty_output", "裁出来的文件是空的，可能是源文件不完整", 502)
        return dest, _duration_of(dest, segments)

    parts: list[Path] = []
    try:
        for index, (start, end) in enumerate(segments):
            if cancelled is not None and cancelled():
                raise TrimError("cancelled", "已取消", 409)
            part = out_dir / f"part{index:02d}.{ext}"
            _cut(src, part, start, end, maps=maps, codec=codec, input_seek=input_seek, timeout=timeout)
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
    return dest, _duration_of(dest, segments)


def _duration_of(path: Path, segments: list[tuple[int, int]]) -> float:
    """真实时长：先量文件，量不出来才退回"段的长度之和"。

    为什么要量：``-c copy`` 的产物时长会跟着 B 帧重排深度多出零点几秒，AAC 重编码
    也有一帧的补白。库里存的时长要跟文件对得上，否则时间轴、统计、下次裁剪全跟着错。
    """
    actual = probe_duration(path)
    if actual:
        return round(actual, 3)
    return round(sum(b - a for a, b in segments) / 1000, 3)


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
