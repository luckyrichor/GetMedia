"""提取音轨、准备训练片段及检查点试听的固定 Worker 步骤。"""
from __future__ import annotations

import math
import os
import re
import shutil
import sys
import time
import wave
import zipfile
from array import array
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Sequence

from .paths import (
    assert_chain_safe,
    atomic_write_json,
    copy_file_atomic,
    ensure_dir,
    is_reparse_point,
    sha256_file,
)

# 步骤名与服务器契约一致；``train`` 仍由 engine_tasks 处理，这里只补归集。
RUN_KINDS = frozenset({
    "extract_audio",
    "prepare_dataset",
    "checkpoint_compare",
})

AUDIO_SUFFIXES = frozenset({
    ".wav", ".flac", ".mp3", ".m4a", ".ogg", ".aac", ".opus", ".aiff", ".wma",
})
MEDIA_SUFFIXES = AUDIO_SUFFIXES | {".mp4"}
# ffmpeg 的输入 demuxer 固定映射；未知扩展名直接拒绝，不做探测。
DEMUX_FORMAT = {
    ".wav": "wav",
    ".flac": "flac",
    ".mp3": "mp3",
    ".m4a": "mov",
    ".mp4": "mov",
    ".ogg": "ogg",
    ".opus": "ogg",
    ".aac": "aac",
    ".aiff": "aiff",
    ".wma": "asf",
}
MAX_EXTRACT_INPUTS = 16
MAX_COMPARE_INPUTS = 4098
DEFAULT_CLIP_SECONDS = 10.0
MAX_CLIPS = 1000
F0_METHODS = frozenset({"rmvpe", "crepe", "fcpe"})
ROLES = frozenset({"weight", "index", "generator", "discriminator"})

# Applio / RVC 实际写出的文件名。旧流水线日志里就是这些名字：
#   G_4.pth、D_4.pth、voice_1e_4s.pth、added_IVF...index
_GENERATOR_RE = re.compile(r"^(?P<role>[GD])[_-]?(?P<epoch>\d+)\.pth$", re.IGNORECASE)
_INFERENCE_RE = re.compile(
    r"^(?P<model>.+?)[_-](?P<epoch>\d+)e(?:[_-]?(?P<step>\d+)s)?\.pth$",
    re.IGNORECASE,
)
# 另一族 Applio/RVC 命名：voice_e1_s4.pth（服务端也按这两族识别）。
_INFERENCE_ALT_RE = re.compile(
    r"^(?P<model>.+?)[_-]e(?P<epoch>\d+)[_-]s(?P<step>\d+)\.pth$",
    re.IGNORECASE,
)
_TORCH_ZIP_MEMBER = re.compile(r"(^|/)data\.pkl$")
# faiss.write_index 的文件头四字节：IxFI / IxFl / IxF2 / IBxF ...
_FAISS_MAGIC_PREFIXES = (b"Ix", b"IB", b"Faiss")

Emit = Callable[[float | None, str], None]
Run = Callable[..., Any]


class TrainingPipelineError(ValueError):
    """训练步骤的参数或产物不满足契约。"""


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------


def _noop_emit(_value: float | None, _phase: str) -> None:
    pass


def _number(params: dict, key: str, default: float, low: float, high: float) -> float:
    value = params.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TrainingPipelineError(f"参数 {key} 必须是数字")
    if not low <= float(value) <= high:
        raise TrainingPipelineError(f"参数 {key} 超出允许范围")
    return float(value)


def _integer(params: dict, key: str, default: int, low: int, high: int) -> int:
    value = params.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise TrainingPipelineError(f"参数 {key} 必须是整数")
    if not low <= value <= high:
        raise TrainingPipelineError(f"参数 {key} 超出允许范围")
    return value


def _max_output(config: Any) -> int:
    return int(getattr(config, "max_output_bytes", 8 * 1024**3))


def _regular_file(config: Any, path: Path, label: str) -> Path:
    path = Path(path)
    assert_chain_safe(config.root, path)
    if is_reparse_point(path):
        raise TrainingPipelineError(f"{label}包含重解析点，已拒绝：{path.name}")
    if not path.is_file():
        raise TrainingPipelineError(f"{label}不存在：{path.name}")
    if path.stat().st_size <= 0:
        raise TrainingPipelineError(f"{label}为空：{path.name}")
    return path


def _ensure_output(config: Any, path: Path) -> Path:
    path = Path(path)
    assert_chain_safe(config.root, path)
    if is_reparse_point(path) or not path.is_file():
        raise RuntimeError(f"作业未生成有效输出：{path.name}")
    size = path.stat().st_size
    if size <= 0:
        raise RuntimeError(f"作业未生成有效输出：{path.name}")
    if size > _max_output(config):
        raise RuntimeError(f"产物超过单文件上限：{path.name}")
    return path


def _check_free_space(config: Any, folder: Path, required: int = 0) -> None:
    minimum = int(getattr(config, "min_free_bytes", 512 * 1024 * 1024))
    try:
        free = shutil.disk_usage(folder).free
    except OSError:
        return
    if free < max(minimum, int(required)):
        raise RuntimeError(
            "工作机磁盘空间不足，请先清理 E:\\TTS\\work 或 tasks 下的旧作业后重试"
        )


def _same_content(first: Path, second: Path) -> bool:
    try:
        if first.stat().st_size != second.stat().st_size:
            return False
        return sha256_file(first) == sha256_file(second)
    except OSError:
        return False


def _available_target(target: Path) -> Path:
    """Never overwrite an existing different file; add ``-2``, ``-3`` ..."""
    target = Path(target)
    if not target.exists():
        return target
    stem, suffix = target.stem, target.suffix
    for number in range(2, 1000):
        candidate = target.with_name(f"{stem}-{number}{suffix}")
        if not candidate.exists():
            return candidate
    raise RuntimeError(f"同名文件过多，无法安全写入：{target.name}")


def _publish_copy(config: Any, source: Path, target: Path) -> Path:
    """Copy one regular file into an existing output tree without overwriting."""
    source = Path(source)
    target = Path(target)
    assert_chain_safe(config.root, target)
    ensure_dir(target.parent)
    if target.exists():
        if is_reparse_point(target):
            raise TrainingPipelineError(f"目标路径包含重解析点：{target.name}")
        if target.is_file() and _same_content(source, target):
            return target
        target = _available_target(target)
    copy_file_atomic(source, target, max_bytes=_max_output(config))
    return target


def _write_json(path: Path, payload: dict) -> Path:
    path = Path(path)
    atomic_write_json(path, payload)
    return path


# ---------------------------------------------------------------------------
# extract_audio
# ---------------------------------------------------------------------------


def _ffmpeg(config: Any) -> str:
    ffmpeg = getattr(config, "ffmpeg", None)
    if ffmpeg is None:
        raise RuntimeError("Windows Worker 未配置 FFmpeg，无法提取音频")
    return str(ffmpeg)


def _extract_argv(config: Any, source: Path, target: Path) -> list[str]:
    suffix = source.suffix.lower()
    demux = DEMUX_FORMAT.get(suffix)
    if demux is None:
        raise TrainingPipelineError(f"不支持的文件类型：{source.name}")
    return [
        _ffmpeg(config),
        "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
        "-protocol_whitelist", "file",
        "-f", demux,
        "-i", str(source),
        "-map", "0:a:0", "-vn", "-sn", "-dn",
        "-c:a", "pcm_s16le",
        "-f", "wav", str(target),
    ]


def extract_audio(
    config: Any,
    inputs: Sequence[Path],
    folder: Path,
    out: Path,
    *,
    run: Run,
    emit: Emit | None = None,
    params: dict | None = None,
) -> list[Path]:
    """把 1–16 个音频 / 带音轨 MP4 统一转成 ``audio-NNN.wav``。

    解码只使用固定的 FFmpeg 协议与格式；原件一个字节都不动。输出先写到
    作业目录里的暂存区，再复制进 ``output``，失败时不会在产物目录留下
    半截文件。
    """
    del params
    emit = emit or _noop_emit
    inputs = [Path(item) for item in inputs]
    if not 1 <= len(inputs) <= MAX_EXTRACT_INPUTS:
        raise TrainingPipelineError(
            f"提取音频需要 1 到 {MAX_EXTRACT_INPUTS} 个输入文件，实际收到 {len(inputs)} 个"
        )
    for source in inputs:
        _regular_file(config, source, "输入音频")
        if source.suffix.lower() not in MEDIA_SUFFIXES:
            raise TrainingPipelineError(f"不支持的文件类型：{source.name}")
    out = ensure_dir(Path(out))
    staging = ensure_dir(Path(folder) / "extract")
    results: list[Path] = []
    total = len(inputs)
    for index, source in enumerate(inputs, start=1):
        low = (index - 1) * 100.0 / total
        high = index * 100.0 / total
        phase = f"提取音频 {index}/{total}"
        emit(low, phase)
        _check_free_space(config, staging, source.stat().st_size * 2)
        temporary = staging / f"audio-{index:03d}.wav"
        run(
            _extract_argv(config, source, temporary),
            phase,
            (low, high),
            cwd=staging,
            reporter=emit,
        )
        _ensure_output(config, temporary)
        target = _publish_copy(config, temporary, out / f"audio-{index:03d}.wav")
        results.append(target)
    emit(100, "整理产物")
    return results


# ---------------------------------------------------------------------------
# prepare_dataset
# ---------------------------------------------------------------------------


@dataclass
class PcmAudio:
    params: tuple
    samples: array
    channels: int
    width: int
    rate: int
    frames: int

    @property
    def seconds(self) -> float:
        return self.frames / float(self.rate)


@dataclass
class DatasetClip:
    id: str
    file: Path
    source_index: int
    source_input_id: str | None
    start: float
    duration: float
    loudness_dbfs: float
    peak_dbfs: float
    silence_ratio: float
    silent: bool

    def as_dict(self) -> dict:
        source_ids = [self.source_input_id] if self.source_input_id else []
        return {
            "id": self.id,
            "name": self.file.name,
            "file": self.file.name,
            "source_index": self.source_index,
            "source_input_id": self.source_input_id,
            # 与服务端质检字段对齐的别名；source_ids 是级联输入 ID 列表。
            "source_ids": source_ids,
            "start": round(self.start, 3),
            "duration": round(self.duration, 3),
            "duration_seconds": round(self.duration, 3),
            "loudness_dbfs": round(self.loudness_dbfs, 2),
            "loudness_db": round(self.loudness_dbfs, 2),
            "peak_dbfs": round(self.peak_dbfs, 2),
            "silence_ratio": round(self.silence_ratio, 3),
            "silent": self.silent,
            "excluded": False,
        }


@dataclass
class DatasetResult:
    clips: list[DatasetClip]
    metadata_path: Path
    files: list[Path]
    silent_ids: list[str] = field(default_factory=list)


def _decode_pcm(data: bytes, width: int) -> array:
    if width == 1:
        return array("i", (byte - 128 for byte in data))
    if width == 2:
        values = array("h")
        values.frombytes(data)
        if sys.byteorder != "little":
            values.byteswap()
        return array("i", values)
    if width == 4:
        values = array("i")
        values.frombytes(data)
        if sys.byteorder != "little":
            values.byteswap()
        return values
    if width == 3:
        count = len(data) // 3
        return array(
            "i",
            (
                int.from_bytes(data[offset:offset + 3], "little", signed=True)
                for offset in range(0, count * 3, 3)
            ),
        )
    raise TrainingPipelineError(f"不支持 {width * 8} 位 WAV")


def _read_pcm(path: Path) -> PcmAudio:
    try:
        with wave.open(str(path), "rb") as source:
            if source.getcomptype() != "NONE":
                raise TrainingPipelineError(f"只支持未压缩 WAV：{path.name}")
            channels = source.getnchannels()
            width = source.getsampwidth()
            rate = source.getframerate()
            frames = source.getnframes()
            raw = source.readframes(frames)
            params = source.getparams()
    except (OSError, EOFError, wave.Error) as exc:
        raise TrainingPipelineError(f"无法读取 WAV：{path.name}") from exc
    if channels not in (1, 2):
        raise TrainingPipelineError(f"只支持单声道或双声道 WAV：{path.name}")
    if rate <= 0 or frames <= 0:
        raise TrainingPipelineError(f"WAV 没有可用的音频帧：{path.name}")
    if width not in (1, 2, 3, 4):
        raise TrainingPipelineError(f"不支持 {width * 8} 位 WAV：{path.name}")
    return PcmAudio(params=params, samples=_decode_pcm(raw, width),
                    channels=channels, width=width, rate=rate, frames=frames)


def _full_scale(width: int) -> float:
    return float(1 << (8 * width - 1))


def _rms_db(samples: array, start: int, end: int, full_scale: float) -> float:
    count = end - start
    if count <= 0:
        return -120.0
    total = 0
    for index in range(start, end):
        value = samples[index]
        total += value * value
    if total <= 0:
        return -120.0
    rms = math.sqrt(total / count)
    return max(-120.0, min(0.0, 20.0 * math.log10(max(rms, 1e-12) / full_scale)))


def _peak_db(samples: array, start: int, end: int, full_scale: float) -> float:
    peak = 0
    for index in range(start, end):
        value = abs(samples[index])
        if value > peak:
            peak = value
    if peak <= 0:
        return -120.0
    return max(-120.0, min(0.0, 20.0 * math.log10(max(peak, 1e-12) / full_scale)))


def _silence_mask(audio: PcmAudio, threshold_db: float, window_seconds: float = 0.02) -> tuple[list[bool], int]:
    window = max(1, int(round(window_seconds * audio.rate)))
    step = window * max(1, audio.channels)
    full = _full_scale(audio.width)
    flags: list[bool] = []
    for start in range(0, len(audio.samples), step):
        end = min(len(audio.samples), start + step)
        flags.append(_rms_db(audio.samples, start, end, full) < threshold_db)
    return flags, window


def _silence_midpoints(flags: list[bool], window_frames: int) -> list[int]:
    """Return frame midpoints of runs of at least two silent windows."""
    midpoints: list[int] = []
    start: int | None = None
    for index, silent in enumerate(flags + [False]):
        if silent and start is None:
            start = index
        elif not silent and start is not None:
            if index - start >= 2:
                midpoints.append((start + index) * window_frames // 2)
            start = None
    return midpoints


def _plan_segments(
    audio: PcmAudio,
    *,
    clip_seconds: float,
    min_seconds: float,
    silence_flags: list[bool],
    window_frames: int,
    max_clips: int,
) -> list[tuple[int, int]]:
    clip_frames = max(1, int(round(clip_seconds * audio.rate)))
    min_frames = max(1, int(round(min_seconds * audio.rate)))
    midpoints = _silence_midpoints(silence_flags, window_frames)
    segments: list[tuple[int, int]] = []
    start = 0
    while start < audio.frames:
        remaining = audio.frames - start
        if remaining <= clip_frames:
            end = audio.frames
        else:
            target = start + clip_frames
            low = start + min_frames
            candidates = [point for point in midpoints if low <= point <= target]
            end = int(max(candidates)) if candidates else target
        if end <= start:
            end = min(audio.frames, start + clip_frames)
        segments.append((start, end))
        start = end
        if len(segments) > max_clips:
            raise TrainingPipelineError(
                f"切片数量超过上限 {max_clips}，请增大每段时长或使用更短的素材"
            )
    # 最后一段太短时并入前一段，避免产生只有零点几秒的碎片。
    if len(segments) >= 2 and (segments[-1][1] - segments[-1][0]) < min_frames:
        segments[-2] = (segments[-2][0], segments[-1][1])
        segments.pop()
    return segments


def _write_clip(source: Path, target: Path, start_frame: int, end_frame: int,
                gain: float = 1.0) -> Path:
    with wave.open(str(source), "rb") as src:
        src.setpos(start_frame)
        data = src.readframes(end_frame - start_frame)
        rate, width, channels = src.getframerate(), src.getsampwidth(), src.getnchannels()
    scale = 32768.0 / _full_scale(width)
    frames = array("h", (max(-32768, min(32767, round(sample * gain * scale)))
                         for sample in _decode_pcm(data, width)))
    if sys.byteorder != "little":
        frames.byteswap()
    with wave.open(str(target), "wb") as dst:
        dst.setnchannels(channels)
        dst.setsampwidth(2)
        dst.setframerate(rate)
        dst.writeframes(frames.tobytes())
    return target


def prepare_dataset(
    config: Any,
    inputs: Sequence[Path],
    folder: Path,
    out: Path,
    *,
    params: dict | None = None,
    run: Run | None = None,
    emit: Emit | None = None,
    input_ids: Sequence[str] | None = None,
) -> DatasetResult:
    """把上游 WAV refs 切成稳定命名的 ``clip-NNN.wav`` 并记录质检元数据。

    * 只接受未压缩 WAV（上游 extract_audio / 分离步骤的产物）。
    * 按静音区间优先切分，找不到静音就在目标时长处硬切。
    * 每个片段记录时长、RMS 响度、峰值、静音比例；全静音片段写
      ``silent=true`` 但**不删除**，由后续质检门控只用 ``excluded_ids``
      排除。
    * ``run`` 参数保留给调用方保持签名一致；本步骤只用 Python
      ``wave`` 读写，不启动 FFmpeg。
    """
    del run
    emit = emit or _noop_emit
    params = dict(params or {})
    inputs = [Path(item) for item in inputs]
    if not inputs:
        raise TrainingPipelineError("准备数据集至少需要一个 WAV 输入")
    clip_seconds = _number(params, "clip_seconds", DEFAULT_CLIP_SECONDS, 1.0, 60.0)
    min_seconds = _number(params, "min_seconds", 1.0, 0.2, clip_seconds)
    threshold = _number(params, "silence_threshold_db", -45.0, -80.0, -10.0)
    target_dbfs = _number(params, "normalization_dbfs", -23.0, -35.0, -10.0)
    max_clips = _integer(params, "max_clips", MAX_CLIPS, 1, MAX_CLIPS)
    out = ensure_dir(Path(out))
    entries: list[DatasetClip] = []
    files: list[Path] = []
    silent_ids: list[str] = []
    number = 0
    total = len(inputs)
    emit(0, "准备数据集")
    for source_index, source in enumerate(inputs):
        _regular_file(config, source, "数据集输入")
        if source.suffix.lower() != ".wav":
            raise TrainingPipelineError(
                f"准备数据集只接受 WAV（上游应先生成音频）：{source.name}"
            )
        audio = _read_pcm(source)
        flags, window_frames = _silence_mask(audio, threshold)
        segments = _plan_segments(
            audio,
            clip_seconds=clip_seconds,
            min_seconds=min_seconds,
            silence_flags=flags,
            window_frames=window_frames,
            max_clips=max_clips - number,
        )
        full = _full_scale(audio.width)
        input_id = (
            str(input_ids[source_index])
            if input_ids is not None and source_index < len(input_ids) and input_ids[source_index]
            else None
        )
        for start, end in segments:
            number += 1
            clip_id = f"clip-{number:03d}"
            loudness = _rms_db(audio.samples, start * audio.channels,
                               end * audio.channels, full)
            peak = _peak_db(audio.samples, start * audio.channels,
                            end * audio.channels, full)
            first_window = start // window_frames
            last_window = max(first_window + 1, (end + window_frames - 1) // window_frames)
            window_slice = flags[first_window:last_window]
            ratio = (sum(1 for item in window_slice if item) / len(window_slice)
                     if window_slice else 0.0)
            silent = loudness < threshold or ratio >= 0.9
            too_short = (end - start) / audio.rate < min_seconds
            label = f"short-{number:03d}" if too_short else f"silence-{number:03d}" if silent else clip_id
            target = _available_target(out / f"{label}.wav")
            gain_db = 0.0 if silent or too_short else min(target_dbfs - loudness, -1.0 - peak)
            _write_clip(source, target, start, end, 10 ** (gain_db / 20))
            _ensure_output(config, target)
            clip = DatasetClip(
                id=clip_id,
                file=target,
                source_index=source_index,
                source_input_id=input_id,
                start=start / audio.rate,
                duration=(end - start) / audio.rate,
                loudness_dbfs=loudness + gain_db,
                peak_dbfs=peak + gain_db,
                silence_ratio=ratio,
                silent=silent,
            )
            entries.append(clip)
            files.append(target)
            if silent:
                silent_ids.append(clip_id)
            emit(min(95.0, 95.0 * number / max(1, number + 1)),
                 f"准备数据集 {source_index + 1}/{total}")
    metadata = {
        "schema": 1,
        "loudness_kind": "rms_dbfs",
        "clip_seconds": clip_seconds,
        "min_seconds": min_seconds,
        "silence_threshold_db": threshold,
        "clips": [clip.as_dict() for clip in entries],
        "silent_ids": silent_ids,
        "excluded_ids": [],
        "total_clips": len(entries),
        "total_duration": round(sum(clip.duration for clip in entries), 3),
    }
    # 元数据留在作业目录，跟日志和暂存一起保留；不放进 output，避免服务端
    # 把 JSON 当成未预期的音频产物（aggregate_step_outputs 只认 clip-NNN）。
    metadata_path = _write_json(Path(folder) / "dataset.json", metadata)
    emit(100, "整理产物")
    return DatasetResult(clips=entries, metadata_path=metadata_path, files=list(files),
                         silent_ids=silent_ids)


# ---------------------------------------------------------------------------
# checkpoint 对比
# ---------------------------------------------------------------------------


def _reference_fingerprint(path: Path) -> tuple[int, int, str]:
    stat = path.stat()
    return int(stat.st_size), int(stat.st_mtime_ns), sha256_file(path)


def _infer_argv(
    app_command: Sequence[str],
    reference: Path,
    target: Path,
    weight: Path,
    index: Path,
    params: dict,
) -> list[str]:
    f0 = str(params.get("f0_method", "rmvpe"))
    if f0 not in F0_METHODS:
        raise TrainingPipelineError("音高算法不受支持")
    return [
        *[str(item) for item in app_command],
        "infer",
        "--input-path", str(reference),
        "--output-path", str(target),
        "--pth-path", str(weight),
        "--index-path", str(index),
        "--pitch", str(_integer(params, "pitch", 0, -24, 24)),
        "--index-rate", str(_number(params, "index_rate", 0.75, 0.0, 1.0)),
        "--protect", str(_number(params, "protect", 0.5, 0.0, 0.5)),
        "--f0-method", f0,
        "--export-format", "WAV",
    ]


def _adopt_output(target: Path) -> Path:
    """Applio sometimes writes ``converted.wav`` with a slightly different stem."""
    if target.is_file():
        return target
    candidates = [
        path for path in target.parent.iterdir()
        if path.is_file() and not is_reparse_point(path)
        and path.stem == target.stem and path.suffix.lower() in AUDIO_SUFFIXES
    ]
    if len(candidates) == 1:
        os.replace(candidates[0], target)
    return target


def checkpoint_compare(
    config: Any,
    inputs: Sequence[Path],
    folder: Path,
    out: Path,
    *,
    params: dict | None = None,
    run: Run,
    emit: Emit | None = None,
    app_command: Sequence[str],
    input_ids: Sequence[str] | None = None,
) -> list[Path]:
    """用同一参考音频、同一套参数，串行给每个推理权重生成 ``preview-NNN.wav``。

    输入顺序固定为：第一个是测试片段（WAV），第二个是 FAISS index，后续
    全部是推理权重（``.pth``）。所有文件在开始跑 GPU 之前一次性校验，任何
    一个无效都不会先跑一部分；参考音频在对比期间被改动也会中止。本步骤
    不会把测试权重登记进真实模型库。
    """
    emit = emit or _noop_emit
    params = dict(params or {})
    inputs = [Path(item) for item in inputs]
    if len(inputs) < 3:
        raise TrainingPipelineError("检查点对比需要参考音频、索引和至少一个推理权重")
    if len(inputs) > MAX_COMPARE_INPUTS:
        raise TrainingPipelineError(f"检查点对比一次最多 {MAX_COMPARE_INPUTS} 个文件")
    reference = _regular_file(config, inputs[0], "参考音频")
    if reference.suffix.lower() != ".wav":
        raise TrainingPipelineError("检查点对比的参考音频必须是 WAV")
    try:
        with wave.open(str(reference), "rb") as sound:
            if sound.getnframes() <= 0 or sound.getframerate() <= 0:
                raise TrainingPipelineError("参考音频没有可用的音频帧")
    except (OSError, EOFError, wave.Error) as exc:
        raise TrainingPipelineError("参考音频不是有效的 WAV") from exc
    index = _regular_file(config, inputs[1], "FAISS 索引")
    if index.suffix.lower() != ".index":
        raise TrainingPipelineError("检查点对比的第二个输入必须是 .index 文件")
    verify_faiss_index(index)
    weights: list[Path] = []
    for item in inputs[2:]:
        weight = _regular_file(config, item, "推理权重")
        if weight.suffix.lower() != ".pth":
            raise TrainingPipelineError(f"推理权重必须是 .pth：{weight.name}")
        verify_torch_weight(weight)
        weights.append(weight)
    if not weights:
        raise TrainingPipelineError("检查点对比没有可用的推理权重")

    out = ensure_dir(Path(out))
    staging = ensure_dir(Path(folder) / "compare")
    length = _integer(params, "preview_seconds", 10, 1, 120)
    with wave.open(str(reference), "rb") as source_audio:
        max_frames = source_audio.getframerate() * length
        total_frames = source_audio.getnframes()
    if max_frames < total_frames:
        clip = staging / "reference.wav"
        middle = (total_frames - max_frames) // 2
        _write_clip(reference, clip, middle, middle + max_frames)
        reference = clip
    fingerprint = _reference_fingerprint(reference)
    entries: list[dict] = []
    files: list[Path] = []
    total = len(weights)
    for position, weight in enumerate(weights, start=1):
        if _reference_fingerprint(reference) != fingerprint:
            raise TrainingPipelineError("参考音频在检查点对比过程中被修改，已中止")
        low = (position - 1) * 100.0 / total
        high = position * 100.0 / total
        phase = f"试听检查点 {position}/{total}"
        emit(low, phase)
        temporary = staging / f"preview-{position:03d}.wav"
        run(
            _infer_argv(app_command, reference, temporary, weight, index, params),
            phase,
            (low, high),
            cwd=Path(app_command[-1]).parent if len(app_command) > 1 else staging,
            reporter=emit,
        )
        _adopt_output(temporary)
        _ensure_output(config, temporary)
        target = _publish_copy(config, temporary, out / f"preview-{position:03d}.wav")
        meta = parse_checkpoint_name(weight.name)
        weight_id = (
            str(input_ids[position + 1])
            if input_ids is not None and position + 1 < len(input_ids)
            else None
        )
        entries.append({
            "preview": target.name,
            "weight": weight.name,
            "weight_input_id": weight_id,
            "weight_sha256": sha256_file(weight),
            "epoch": meta["epoch"],
            "step": meta["step"],
            "index": index.name,
            "reference_sha256": fingerprint[2],
            "params": {
                "pitch": _integer(params, "pitch", 0, -24, 24),
                "index_rate": _number(params, "index_rate", 0.75, 0.0, 1.0),
                "protect": _number(params, "protect", 0.5, 0.0, 0.5),
                "f0_method": str(params.get("f0_method", "rmvpe")),
            },
        })
        files.append(target)
    metadata = {
        "schema": 1,
        "reference": reference.name,
        "reference_sha256": fingerprint[2],
        "index": index.name,
        "previews": entries,
    }
    # 与 prepare_dataset 一样，元数据留在作业目录，不混进 output 的音频清单。
    _write_json(Path(folder) / "checkpoint_compare.json", metadata)
    emit(100, "整理产物")
    return files


# ---------------------------------------------------------------------------
# 校验 Torch 权重 / FAISS 索引
# ---------------------------------------------------------------------------


def verify_torch_weight(path: Path) -> Path:
    """Structural Torch checkpoint check that also works without importing torch.

    Modern ``torch.save`` writes a zip archive containing ``data.pkl`` (or
    ``archive/data.pkl``).  Old checkpoints are raw pickle streams starting
    with ``0x80``.  If torch is installed we *also* attempt a read-only load,
    but the structural check is what the TX unit tests rely on.
    """
    path = Path(path)
    size = path.stat().st_size
    if size <= 0:
        raise TrainingPipelineError(f"Torch 权重为空：{path.name}")
    if zipfile.is_zipfile(path):
        try:
            with zipfile.ZipFile(path) as archive:
                names = archive.namelist()
        except (OSError, zipfile.BadZipFile) as exc:
            raise TrainingPipelineError(f"Torch 权重压缩包损坏：{path.name}") from exc
        if not any(_TORCH_ZIP_MEMBER.search(name) for name in names):
            raise TrainingPipelineError(f"不是有效的 Torch 权重：{path.name}")
        return path
    with path.open("rb") as stream:
        head = stream.read(2)
    if head and head[0] == 0x80 and size >= 1024:
        return path
    # 最后才尝试真正的 torch 加载；失败说明既不是 zip 也不是 pickle。
    if _torch_loadable(path):
        return path
    raise TrainingPipelineError(f"不是有效的 Torch 权重：{path.name}")


def _torch_loadable(path: Path) -> bool:
    try:
        import torch  # type: ignore
    except Exception:  # pragma: no cover - torch is optional in TX tests
        return False
    try:  # pragma: no cover - only runs on the Windows worker
        value = torch.load(str(path), map_location="cpu", weights_only=True)
    except TypeError:  # pragma: no cover - old torch without weights_only
        try:
            value = torch.load(str(path), map_location="cpu")
        except Exception:
            return False
    except Exception:
        return False
    return isinstance(value, dict)


def verify_faiss_index(path: Path) -> Path:
    """Check the FAISS file header; load with faiss when the module is present."""
    path = Path(path)
    if path.stat().st_size <= 0:
        raise TrainingPipelineError(f"FAISS 索引为空：{path.name}")
    with path.open("rb") as stream:
        head = stream.read(8)
    if head.startswith(_FAISS_MAGIC_PREFIXES):
        return path
    if _faiss_loadable(path):
        return path
    raise TrainingPipelineError(f"不是有效的 FAISS 索引：{path.name}")


def _faiss_loadable(path: Path) -> bool:
    try:
        import faiss  # type: ignore
    except Exception:  # pragma: no cover - faiss is optional in TX tests
        return False
    try:  # pragma: no cover - only runs on the Windows worker
        index = faiss.read_index(str(path))
    except Exception:
        return False
    return int(getattr(index, "ntotal", -1)) >= 0


# ---------------------------------------------------------------------------
# register_checkpoint
# ---------------------------------------------------------------------------


def _role_for_path(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".index":
        return "index"
    match = _GENERATOR_RE.fullmatch(path.name)
    if match:
        return "generator" if match.group("role").upper() == "G" else "discriminator"
    if suffix == ".pth":
        return "weight"
    return "unknown"


def parse_checkpoint_name(name: str) -> dict[str, Any]:
    """Parse the names Applio actually writes.

    ``G_4.pth`` / ``D_4.pth`` -> generator/discriminator epoch 4
    ``voice_1e_4s.pth`` -> inference epoch 1, step 4
    ``voice_4e.pth`` -> inference epoch 4, no step
    Anything else that is a ``.pth`` -> inference with unknown epoch/step.
    """
    text = Path(str(name)).name
    suffix = Path(text).suffix.lower()
    if suffix == ".index":
        return {"role": "index", "epoch": None, "step": None, "model": Path(text).stem}
    match = _GENERATOR_RE.fullmatch(text)
    if match:
        # RVC/Applio 的 G_<step>.pth / D_<step>.pth 后缀是全局 step，不是轮次；
        # 轮次要跟同一 step 的 voice_<epoch>e_<step>s.pth 对照才能得到。
        return {
            "role": "generator" if match.group("role").upper() == "G" else "discriminator",
            "epoch": None,
            "step": int(match.group("epoch")),
            "model": None,
        }
    match = _INFERENCE_RE.fullmatch(text) or _INFERENCE_ALT_RE.fullmatch(text)
    if match:
        return {
            "role": "inference",
            "epoch": int(match.group("epoch")),
            "step": int(match.group("step")) if match.group("step") else None,
            "model": match.group("model"),
        }
    if suffix == ".pth":
        return {"role": "inference", "epoch": None, "step": None, "model": Path(text).stem}
    return {"role": "unknown", "epoch": None, "step": None, "model": None}


def run_training_step(
    config: Any,
    kind: str,
    params: dict,
    inputs: Sequence[Path],
    folder: Path,
    out: Path,
    run: Run,
    emit: Emit,
    *,
    command: Sequence[str],
    input_ids: Sequence[str] | None = None,
) -> list[Path]:
    """由 ``engine_tasks`` 调用的统一入口，返回要登记为作业输出的文件。

    这个签名刻意贴近 ``engine_tasks._run_pipeline``：``run`` / ``emit`` 都是
    engine 里已经构造好的闭包，取消、进度映射和失败翻译不需要在这里重写。
    ``command`` 是 ``[python, "-B", "-u"]``，用于拼 Applio 的 ``infer``。
    """
    if kind == "extract_audio":
        return extract_audio(config, inputs, folder, out, run=run, emit=emit,
                            params=params)
    if kind == "prepare_dataset":
        result = prepare_dataset(config, inputs, folder, out, params=params,
                                 run=run, emit=emit, input_ids=input_ids)
        return result.files
    if kind == "checkpoint_compare":
        app_command = [*[str(item) for item in command], str(config.applio_core)]
        return checkpoint_compare(
            config, inputs, folder, out, params=params, run=run, emit=emit,
            app_command=app_command, input_ids=input_ids,
        )
    raise TrainingPipelineError(f"无法识别的训练步骤：{kind}")
