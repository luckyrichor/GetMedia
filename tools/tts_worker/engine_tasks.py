"""Fixed command lines for the three Windows GPU operations."""
from __future__ import annotations

import os
import re
import wave
from pathlib import Path
import shutil
from threading import Event

from . import training_pipeline
from .config import WorkerConfig
from .manifest import PIPELINE_JOB_KINDS
from .models import F0_METHODS, ModelRegistry
from .paths import assert_chain_safe, atomic_write_json, copy_file_atomic, ensure_dir, is_reparse_point
from .process import ProcessResult, ProcessRunner
from .safezip import ZipLimits, extract_zip


AUDIO = frozenset({".wav", ".flac", ".mp3", ".m4a", ".ogg", ".aac", ".opus", ".aiff", ".wma"})
FORMATS = frozenset({"wav", "mp3", "flac", "ogg", "m4a"})
METHODS = frozenset({"rmvpe", "crepe", "fcpe"})
PIPELINE_KINDS = PIPELINE_JOB_KINDS - training_pipeline.RUN_KINDS
PIPELINE_INPUTS = AUDIO | {".mp4"}

# audio-separator 0.48 的进阶参数。服务端的下发是白名单，这里再按同一份范围
# 校验一次；键名与 CLI 开关同名（下划线形式），默认值与 Windows 实测基线一致。
_SEPARATION_NUMERIC = {
    "normalization": (0.9, 0.0, 1.0, (int, float)),
    "amplification": (0.0, -20.0, 20.0, (int, float)),
    "chunk_duration": (None, 1.0, 600.0, (int, float)),
    "sample_rate": (None, 8000, 48000, int),
    "mdx_segment_size": (256, 32, 1024, int),
    "mdx_overlap": (0.25, 0.0, 0.99, (int, float)),
    "mdx_batch_size": (1, 1, 8, int),
    "mdx_hop_length": (1024, 256, 8192, int),
    "vr_batch_size": (1, 1, 8, int),
    "vr_window_size": (512, 320, 1024, int),
    "vr_aggression": (5, 0, 20, int),
    "vr_post_process_threshold": (0.2, 0.0, 1.0, (int, float)),
    "mdxc_segment_size": (256, 32, 1024, int),
    "mdxc_overlap": (None, 1, 16, int),
    "mdxc_batch_size": (None, 1, 8, int),
    "mdxc_pitch_shift": (0, -12, 12, int),
}
_SEPARATION_BOOLEAN = {
    "invert_spect": False,
    "mdx_enable_denoise": False,
    "vr_enable_tta": False,
    "vr_high_end_process": False,
    "vr_enable_post_process": False,
    "mdxc_override_model_segment_size": False,
}
_SEPARATION_COMMON = ("normalization", "amplification", "invert_spect",
                      "chunk_duration", "sample_rate")
# Demucs 的开关在上游 argparse 里是 store_true 且默认值不可逆，没法安全传 False；
# 因此不暴露 Demucs 专属参数，只走通用项与上游默认值。
_SEPARATION_FAMILY_KEYS = {
    "mdx": ("mdx_segment_size", "mdx_overlap", "mdx_batch_size",
            "mdx_hop_length", "mdx_enable_denoise"),
    "vr": ("vr_batch_size", "vr_window_size", "vr_aggression", "vr_enable_tta",
           "vr_high_end_process", "vr_enable_post_process", "vr_post_process_threshold"),
    "mdxc": ("mdxc_segment_size", "mdxc_override_model_segment_size", "mdxc_overlap",
             "mdxc_batch_size", "mdxc_pitch_shift"),
    "demucs": (),
    "roformer": (),
}

# Applio infer 在原有参数之外的进阶项；范围与服务器 schema 保持一致。
_VOICE_NUMERIC = {
    "volume_envelope": (1.0, 0.0, 1.0, (int, float)),
    "f0_autotune_strength": (1.0, 0.0, 1.0, (int, float)),
    "proposed_pitch_threshold": (155, 50, 1199, int),
    "sid": (0, 0, 99, int),
    "formant_timbre": (1.0, 0.0, 2.0, (int, float)),
    "formant_qfrency": (1.0, 0.0, 2.0, (int, float)),
}
_VOICE_BOOLEAN = {"f0_autotune": False, "proposed_pitch": False, "formant_shifting": False}

CUDA_SEPARATOR = (
    "import sys,torch,onnxruntime as ort;"
    "assert torch.cuda.is_available() and 'CUDAExecutionProvider' in ort.get_available_providers();"
    "ort.preload_dlls();sys.argv[0]='audio-separator';"
    "from audio_separator.utils.cli import main;main()"
)

# Windows Faiss opens narrow filenames. Serialize to bytes and let Python
# write the Unicode path while keeping Applio's index construction unchanged.
INDEX_ENTRY = """
from pathlib import Path
import sys
import runpy
import faiss

write_index = faiss.write_index

def write_unicode_index(index, path):
    writer = faiss.VectorIOWriter()
    write_index(index, writer)
    Path(path).write_bytes(faiss.vector_to_array(writer.data).tobytes())

faiss.write_index = write_unicode_index
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""
EXPORT_SAVED_CHECKPOINTS = r"""
import json
import re
import sys
from pathlib import Path

import torch
from rvc.train.process.extract_model import extract_model
from rvc.train.utils import HParams

project = Path(sys.argv[1])
vocoder = sys.argv[2]
with (project / "config.json").open(encoding="utf-8") as handle:
    config = HParams(**json.load(handle))
for generator in sorted(project.glob("G_*.pth")):
    match = re.fullmatch(r"G_(\d+)\.pth", generator.name)
    if not match:
        continue
    step = int(match[1])
    if not (project / f"D_{step}.pth").is_file():
        raise RuntimeError(f"Missing D_{step}.pth")
    state = torch.load(generator, map_location="cpu", weights_only=True)
    epoch = int(state["iteration"])
    target = project / f"voice_{epoch}e_{step}s.pth"
    if not target.exists():
        extract_model(state["model"], config.data.sample_rate, "voice", str(target),
                      epoch, step, config, vocoder)
    if not target.is_file() or target.stat().st_size == 0:
        raise RuntimeError(f"Failed to export {target.name}")
    del state
"""

VERIFY_CHECKPOINT = """
import sys
from pathlib import Path
import faiss
import numpy
import torch

weight, index, generator, discriminator = map(Path, sys.argv[1:])
inference = torch.load(weight, map_location="cpu", weights_only=True)
if not isinstance(inference, dict) or not inference.get("weight") or not inference.get("config"):
    raise ValueError("Inference weight lacks the expected Applio tensors and config")
for path in (generator, discriminator):
    state = torch.load(path, map_location="cpu", weights_only=True)
    if not isinstance(state, dict) or not state.get("model"):
        raise ValueError("Training checkpoint lacks model state")
    del state
parsed = faiss.deserialize_index(numpy.frombuffer(index.read_bytes(), dtype=numpy.uint8).copy())
if parsed.ntotal <= 0:
    raise ValueError("FAISS index is empty")
"""

TRAIN_ENTRY = """
import os
import subprocess
import sys
from pathlib import Path
import core

def create_index(model_name, algorithm):
    source = Path(core.__file__).parent / "rvc/train/process/extract_index.py"
    workspace = Path(os.environ["APPLIO_LOGS_DIR"]) / model_name
    subprocess.run([sys.executable, "-B", "-u", "-c", INDEX_ENTRY, str(source),
                    str(workspace), algorithm], check=True)
    return "Index generated"

core.run_index_script = create_index
if os.environ.get("GETMEDIA_TTS_KEEP_CHECKPOINTS") == "1":
    train = core.run_train_script

    def retain_all_checkpoints(**kwargs):
        kwargs["save_only_latest"] = False
        kwargs["save_every_weights"] = True
        return train(**kwargs)

    core.run_train_script = retain_all_checkpoints
core.cli()
"""


class JobCancelled(RuntimeError):
    pass


# 判定"这一轮算失败"的日志特征。进程退出码为 0 但日志里出现这些，同样按失败处理：
# 前四条都是 Applio / onnxruntime 吞掉异常后照常退出的情况。
FAILURE_MARKERS = (
    "Traceback (most recent call last)",
    "Training failed for model",
    "Error: Training worker process failed",
    "CPU fallback",
    "Failed to create CUDAExecutionProvider",
)


def explain_failure(phase: str, result: ProcessResult) -> str:
    """把子进程的失败翻译成用户能照着做的一句话。

    作业日志里保留原始输出；这里只决定页面上显示什么。判断顺序按"越具体越靠前"，
    因为 CUDA OOM 的日志里通常也带着 CUDAExecutionProvider 字样。
    """
    tail = (result.tail or "").lower()

    if result.timed_out:
        return f"{phase}失败：运行超过允许的最长时间，已被强制结束。缩短音频或减少训练轮数后重试。"
    if phase == "提取视频音轨":
        if "matches no streams" in tail:
            return "这个 MP4 没有可用的音轨，请换用带声音的视频或音频文件。"
        if result.returncode == 127:
            return "无法启动 FFmpeg，请检查 Windows Worker 的 FFmpeg 路径。"
    if result.returncode == 127:
        return f"{phase}失败：处理程序启动不了。检查 worker.env 里的 Python / Applio 路径是否还在。"
    if "cuda out of memory" in tail or "outofmemoryerror" in tail:
        return f"{phase}失败：显存不足。先关掉占用显卡的程序（游戏、浏览器硬件加速、其他推理任务）再重试；音频太长也可以先裁短。"
    if "failed to allocate memory" in tail:
        return f"{phase}失败：显存不足以分配推理缓冲区。关掉占用显卡的程序，或换更小的分段参数后重试。"
    if "failed to create cudaexecutionprovider" in tail or (
            "cudaexecutionprovider" in tail and "not in available providers" in tail):
        return f"{phase}失败：GPU 初始化失败。检查 NVIDIA 驱动是否正常、显卡是否被独占，必要时重启工作机。"
    if "no space left on device" in tail or "errno 28" in tail:
        return f"{phase}失败：工作机磁盘空间不足。清理 E:\\TTS\\work 或 tasks 下的旧作业后重试。"
    if "cpu fallback" in tail:
        return f"{phase}失败：GPU 不可用，流程拒绝退回 CPU 慢慢跑。检查显卡与驱动后重试。"
    if any(marker in tail for marker in ("no such file or directory", "filenotfounderror",
                                         "cannot find the file", "can't open")):
        return f"{phase}失败：模型或输入文件缺失。检查 models 目录和上传的文件是否完整。"
    if "training failed for model" in tail or "training worker process failed" in tail:
        return f"{phase}失败：训练进程异常退出。常见原因是显存不足或训练素材太少，作业日志末尾有具体原因。"
    if "traceback (most recent call last)" in tail:
        return f"{phase}失败：处理程序报错退出。作业日志末尾有完整堆栈，可据此定位。"
    if result.returncode:
        return f"{phase}失败（退出码 {result.returncode}）。作业日志末尾有输出，可据此排查。"
    return f"{phase}失败，请查看日志。"


def _number(params, key, default, minimum, maximum, numeric_type):
    value = params.get(key, default)
    if isinstance(value, bool) or not isinstance(value, numeric_type) or not minimum <= value <= maximum:
        raise ValueError(f"参数 {key} 超出允许范围")
    return str(value)


def _copy_reference(root: Path, source: Path, target: Path) -> None:
    assert_chain_safe(root, source)
    for item in source.rglob("*"):
        assert_chain_safe(root, item)
        if is_reparse_point(item):
            raise ValueError("训练参考文件包含重解析点")
    shutil.copytree(source, target)


def _pretrained_train_options(config: WorkerConfig, models: ModelRegistry,
                              pretrained: str, rate: int, vocoder: str = "HiFi-GAN") -> list[str]:
    """Translate the page's pretrained choice into explicit Applio flags.

    ``default`` and ``none`` keep their historical meaning.  Any registry id
    (including the read-only built-in HiFi-GAN entries) is resolved to real
    G/D files here, so a half-copied pair can never reach the trainer.
    """
    if pretrained == "none":
        return ["--no-pretrained"]
    if pretrained == "default":
        models_dir = config.applio_root / "rvc/models/pretraineds/hifi-gan"
        for label in ("G", "D"):
            checkpoint = models_dir / f"f0{label}{rate // 1000}k.pth"
            assert_chain_safe(config.root, checkpoint)
            if not checkpoint.is_file() or checkpoint.stat().st_size == 0:
                raise ValueError(
                    f"Applio 目录缺少默认底模 {checkpoint.name}"
                    "（E:\\TTS 内目录：applio/rvc/models/pretraineds/hifi-gan）"
                )
        return ["--pretrained"]
    base = models.resolve_pretrained(pretrained)
    architecture = base.get("architecture")
    if architecture and architecture != vocoder:
        raise ValueError("底模架构与所选声码器不一致")
    label = str(base.get("label") or pretrained)
    base_rate = int(base.get("sample_rate") or 0)
    if not base_rate:
        raise ValueError(
            f"底模「{label}」没有可确定的采样率，无法用于训练；"
            "请选择内置 HiFi-GAN 底模，或改用「不使用」从零训练"
        )
    if base_rate != rate:
        raise ValueError(
            f"底模「{label}」是 {base_rate} Hz，与训练采样率 {rate} Hz 不同"
        )
    if not base.get("g_present", True) or not base.get("d_present", True):
        raise ValueError(f"底模「{label}」不完整（G 或 D 缺失），不能用于训练")
    return ["--pretrained", "--custom-pretrained",
            "--g-pretrained-path", str(base["g_path"]),
            "--d-pretrained-path", str(base["d_path"])]


_STEM_IN_PARENS = re.compile(r"_\(([^()]+)\)(?:[_.]|$)")
_LABEL_SPLIT = re.compile(r"[\s_-]+")
_STEP_LABELS = {
    "separate_vocals": "人声分离",
    "remove_backing": "去和声",
    "remove_reverb": "去除混响",
    "denoise": "降噪",
    "preview_clip": "试听剪辑",
    "mix": "混音",
}
_STEP_PURPOSE = {
    "separate_vocals": "separation",
    "remove_backing": "backing",
    "remove_reverb": "reverb",
    "denoise": "denoise",
}
_ROLE_NAMES = {"vocals": "人声", "instrumental": "伴奏", "dry": "干声", "denoised": "降噪后人声"}
_ROLE_ORDER = {
    "vocals": ("vocals", "vocal", "voice", "lead vocal", "lead vocals",
               "dry vocal", "dry vocals", "main vocal", "main vocals", "dry"),
    "instrumental": ("instrumental", "instrument", "inst", "karaoke", "backing",
                     "accompaniment", "music", "no vocals"),
    "dry": ("dry", "no reverb", "dereverb", "de reverb", "dry vocal", "dry vocals"),
    "denoised": ("no noise", "denoised", "clean", "vocals", "vocal"),
}


def _normalize_label(value: str) -> str:
    return _LABEL_SPLIT.sub(" ", str(value).strip().casefold()).strip()


def _stem_label(filename: str) -> str | None:
    """Extract audio-separator's ``_(Stem)_`` marker from an output name."""
    match = _STEM_IN_PARENS.search(str(filename))
    return _normalize_label(match.group(1)) if match else None


def _label_roles(label: str) -> set[str]:
    roles: set[str] = set()
    if label in {"vocals", "vocal", "voice", "lead vocal", "lead vocals",
                 "dry vocal", "dry vocals", "main vocal", "main vocals"} or label.startswith("vocals "):
        roles.add("vocals")
    if label in {"instrumental", "instrument", "inst", "karaoke", "backing",
                 "accompaniment", "music", "no vocals"}:
        roles.add("instrumental")
    if label in {"dry", "no reverb", "dereverb", "de reverb", "dry vocal", "dry vocals"}:
        roles.add("dry")
    if label in {"no dry", "reverb", "wet", "with reverb"}:
        roles.add("reverb")
    if label in {"no noise", "denoised", "clean", "vocals", "vocal"}:
        roles.add("denoised")
    if label == "dry":
        roles.add("vocals")
    return roles


def _pick_stem(files: list[Path], role: str, kind: str) -> Path:
    """Choose a stem by its semantic label, never by output order.

    A UVR karaoke model such as ``5_HP-Karaoke-UVR`` writes the
    ``Instrumental`` (target) channel first and the ``Vocals`` dry channel
    second.  Selecting ``files[0]`` would therefore return the backing track.
    """
    matches: list[tuple[str, Path]] = []
    for path in files:
        label = _stem_label(path.name)
        if label is not None and role in _label_roles(label):
            matches.append((label, path))
    if not matches:
        names = "、".join(sorted(path.name for path in files)) or "（无输出）"
        raise ValueError(f"{_STEP_LABELS.get(kind, kind)}找不到{_ROLE_NAMES[role]}声道：{names}")
    order = _ROLE_ORDER[role]

    def rank(item: tuple[str, Path]) -> tuple[int, str]:
        label, path = item
        try:
            return order.index(label), path.name
        except ValueError:
            return len(order), path.name

    return min(matches, key=rank)[1]


def _audio_files(directory: Path) -> list[Path]:
    base = Path(directory)
    result: list[Path] = []
    for path in sorted(base.iterdir()):
        assert_chain_safe(base, path)
        if is_reparse_point(path):
            raise ValueError("分离输出包含重解析点")
        if path.is_file() and path.suffix.lower() in AUDIO and path.stat().st_size:
            result.append(path)
    return result


def _check_free_space(config: WorkerConfig, folder: Path, required: int = 0) -> None:
    minimum = int(getattr(config, "min_free_bytes", 512 * 1024 * 1024))
    try:
        usage = shutil.disk_usage(folder)
    except OSError:
        return
    if usage.free < max(minimum, int(required)):
        raise RuntimeError(
            "工作机磁盘空间不足，请先清理 E:\\TTS\\work 或 tasks 下的旧作业后重试"
        )


def _check_output(config: WorkerConfig, path: Path) -> Path:
    path = Path(path)
    assert_chain_safe(config.root, path)
    if is_reparse_point(path) or not path.is_file():
        raise RuntimeError("作业未生成有效输出")
    size = path.stat().st_size
    if size <= 0:
        raise RuntimeError("作业未生成有效输出")
    if size > int(getattr(config, "max_output_bytes", 8 * 1024**3)):
        raise RuntimeError(f"产物超过单文件上限：{path.name}")
    return path


def _copy_output(config: WorkerConfig, source: Path, target: Path) -> Path:
    assert_chain_safe(config.root, source)
    if is_reparse_point(source):
        raise ValueError("分离输出包含重解析点")
    assert_chain_safe(config.root, target)
    ensure_dir(Path(target).parent)
    try:
        copy_file_atomic(source, target,
                         max_bytes=int(getattr(config, "max_output_bytes", 8 * 1024**3)))
    except ValueError as exc:
        raise RuntimeError(f"产物超过单文件上限：{Path(source).name}") from exc
    return _check_output(config, target)


def _require_purpose(kind: str, model: dict) -> None:
    purposes = [str(item) for item in (model.get("purposes") or [])]
    if not purposes and model.get("purpose"):
        purposes = [str(model["purpose"])]
    expected = _STEP_PURPOSE.get(kind, kind)
    if purposes and expected not in purposes:
        label = str(model.get("label") or model.get("id") or "该模型")
        raise ValueError(
            f"模型「{label}」不适用于{_STEP_LABELS.get(kind, kind)}"
            f"（用途：{'、'.join(purposes)}）"
        )


def _extract_argv(config: WorkerConfig, source: Path, target: Path) -> list[str]:
    return [str(config.ffmpeg), "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
            "-protocol_whitelist", "file", "-f", "mov", "-i", str(source),
            "-map", "0:a:0", "-vn", "-sn", "-dn", "-c:a", "pcm_s16le", str(target)]


def _separator_argv(command: list[str], model: dict, source: Path,
                    directory: Path, params: dict | None = None) -> list[str]:
    params = params or {}
    model_path = Path(model["resolved_path"])
    arguments = [*command, "-c", CUDA_SEPARATOR, str(source), "-m", model_path.name,
                 "--model_file_dir", str(model_path.parent), "--output_dir", str(directory),
                 "--output_format", "WAV"]
    family = _separation_family(model_path)
    keys = (*_SEPARATION_COMMON, *_SEPARATION_FAMILY_KEYS.get(family or "", ()))
    for key in keys:
        if key in _SEPARATION_BOOLEAN:
            value = params.get(key, _SEPARATION_BOOLEAN[key])
            if not isinstance(value, bool):
                raise ValueError(f"参数 {key} 必须是布尔值")
            if value:
                arguments.append(f"--{key}")
        else:
            number = _spec_number(params, key, _SEPARATION_NUMERIC[key])
            if number is not None:
                arguments += [f"--{key}", number]
    return arguments


def _separation_family(model_path: Path) -> str | None:
    """按模型文件名/扩展名归类，与服务端上报的 architecture 保持一致。"""
    name = model_path.name.casefold()
    if "demucs" in name:
        return "demucs"
    if "roformer" in name:
        return "roformer"
    return {
        ".onnx": "mdx",
        ".pth": "vr",
        ".ckpt": "mdxc",
    }.get(model_path.suffix.lower())


def _spec_number(params: dict, key: str, spec) -> str | None:
    """按 (默认值, 最小, 最大, 数值类型) 校验可选数值；None 表示沿用上游默认。"""
    default, minimum, maximum, numeric_type = spec
    value = params.get(key, default)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, numeric_type) or not minimum <= value <= maximum:
        raise ValueError(f"参数 {key} 超出允许范围")
    return str(value)


def _spec_bool(params: dict, key: str, default: bool) -> bool:
    value = params.get(key, default)
    if not isinstance(value, bool):
        raise ValueError(f"参数 {key} 必须是布尔值")
    return value


def _voice_argv(app_command: list[str], model: dict, source: Path, target: Path,
                params: dict) -> list[str]:
    f0 = str(params.get("f0_method", "rmvpe"))
    if f0 not in F0_METHODS:
        raise ValueError("音高算法不受支持")
    arguments = [*app_command, "infer", "--input-path", str(source),
                 "--output-path", str(target),
                 "--pth-path", str(model["resolved_path"]),
                 "--index-path", str(model["resolved_index"] or ""),
                 "--pitch", _number(params, "pitch", 0, -24, 24, int),
                 "--index-rate", _number(params, "index_rate", 0.75, 0, 1, (int, float)),
                 "--protect", _number(params, "protect", 0.5, 0, 0.5, (int, float)),
                 "--f0-method", f0]
    for key in ("volume_envelope", "sid"):
        number = _spec_number(params, key, _VOICE_NUMERIC[key])
        if number is not None:
            arguments += [f"--{key.replace('_', '-')}", number]
    if _spec_bool(params, "formant_shifting", _VOICE_BOOLEAN["formant_shifting"]):
        arguments.extend(("--formant-shifting",
                          "--formant-qfrency", _spec_number(params, "formant_qfrency", _VOICE_NUMERIC["formant_qfrency"]),
                          "--formant-timbre", _spec_number(params, "formant_timbre", _VOICE_NUMERIC["formant_timbre"])))
    if _spec_bool(params, "f0_autotune", _VOICE_BOOLEAN["f0_autotune"]):
        arguments.append("--f0-autotune")
        arguments += ["--f0-autotune-strength",
                      _spec_number(params, "f0_autotune_strength",
                                   _VOICE_NUMERIC["f0_autotune_strength"])]
    if _spec_bool(params, "proposed_pitch", _VOICE_BOOLEAN["proposed_pitch"]):
        arguments.append("--proposed-pitch")
        arguments += ["--proposed-pitch-threshold",
                      _spec_number(params, "proposed_pitch_threshold",
                                   _VOICE_NUMERIC["proposed_pitch_threshold"])]
    return [*arguments, "--export-format", "WAV"]


def _bool_param(params: dict, key: str, default: bool) -> bool:
    value = params.get(key, default)
    if not isinstance(value, bool):
        raise ValueError(f"参数 {key} 必须是布尔值")
    return value


def _reverb_amount(params: dict) -> float:
    value = params.get("reverb", False)
    if isinstance(value, bool):
        return 0.35 if value else 0.0
    if isinstance(value, (int, float)):
        amount = float(value)
        if 0.0 <= amount <= 1.0:
            return amount
    raise ValueError("参数 reverb 必须是布尔值或 0 到 1 的数字")


def _mix_filter(vocals_db: str, instrumental_db: str, reverb: float,
                normalize: bool) -> str:
    parts = [f"[0:a]volume={vocals_db}dB[v0]", f"[1:a]volume={instrumental_db}dB[i0]"]
    vocal_label = "v0"
    if reverb > 0:
        delay = int(40 + 80 * reverb)
        decay = 0.2 + 0.4 * reverb
        parts.append(f"[v0]aecho=0.8:0.9:{delay}:{decay:.2f}[v1]")
        vocal_label = "v1"
    chain = (f"[{vocal_label}][i0]amix=inputs=2:duration=longest:normalize=0,"
             "alimiter=limit=0.95")
    if normalize:
        chain += ",loudnorm=I=-16:TP=-1.5:LRA=11"
    parts.append(chain + "[mix]")
    return ";".join(parts)


def _adopt_convert_output(target: Path) -> None:
    candidates = [path for path in target.parent.iterdir()
                  if path.is_file() and not is_reparse_point(path)
                  and path.stem == target.stem and path.suffix.lower() in AUDIO]
    if len(candidates) == 1:
        os.replace(candidates[0], target)


def _run_separation(config: WorkerConfig, models: ModelRegistry, kind: str, params: dict,
                    source: Path, folder: Path, out: Path, command: list[str],
                    run, emit, bounds: tuple[int, int]) -> list[Path]:
    model = models.resolve_separation(params["model"])
    _require_purpose(kind, model)
    raw = ensure_dir(folder / "separator")
    assert_chain_safe(config.root, raw)
    _check_free_space(config, folder, source.stat().st_size * 3)
    passes = 2 if Path(model["resolved_path"]).suffix.lower() == ".onnx" else 1
    run(_separator_argv(command, model, source, raw, params), "GPU 分离", bounds,
        cwd=config.root, reporter=emit, progress_passes=passes)
    produced = _audio_files(raw)
    if kind == "separate_vocals":
        vocals = _pick_stem(produced, "vocals", kind)
        instrumental = _pick_stem(produced, "instrumental", kind)
        emit(min(97, bounds[1]), "整理产物")
        return [
            _copy_output(config, vocals, out / "vocals.wav"),
            _copy_output(config, instrumental, out / "instrumental.wav"),
        ]
    # remove_backing keeps the dry vocal channel (5_HP-Karaoke-UVR's target is
    # the instrumental, so position-based selection would be wrong).
    role = {"remove_backing": "vocals", "remove_reverb": "dry", "denoise": "denoised"}[kind]
    chosen = _pick_stem(produced, role, kind)
    emit(min(97, bounds[1]), "整理产物")
    return [_copy_output(config, chosen, out / "vocals.wav")]


def _run_preview(config: WorkerConfig, models: ModelRegistry, params: dict, source: Path,
                 folder: Path, out: Path, command: list[str], run, emit,
                 base: int = 0) -> list[Path]:
    if config.ffmpeg is None:
        raise RuntimeError("Windows Worker 未配置 FFmpeg，无法裁剪试听片段")
    duration = float(_number(params, "duration_seconds", 15, 1, 120, (int, float)))
    try:
        with wave.open(str(source), "rb") as voice:
            total = voice.getnframes() / voice.getframerate()
    except (OSError, EOFError, wave.Error) as exc:
        raise ValueError("试听需要上游生成的有效 WAV 人声") from exc
    requested = params.get("start_seconds")
    start = (max(0, (total - duration) / 2) if requested is None
             else float(_number(params, "start_seconds", 0, 0, 3600, (int, float))))
    if start >= total:
        raise ValueError("试听起点必须早于人声音轨结束位置")
    clip = folder / "preview-input.wav"
    assert_chain_safe(config.root, clip)
    _check_free_space(config, folder, source.stat().st_size)
    run([str(config.ffmpeg), "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
         "-ss", str(start), "-t", str(min(duration, total - start)),
         "-f", "wav", "-protocol_whitelist", "file", "-i", str(source),
         "-map", "0:a:0", "-vn", "-sn", "-dn", "-c:a", "pcm_s16le", str(clip)],
        "裁剪试听片段", (base, base + 10), cwd=folder, reporter=emit)
    model = models.resolve_voice(params["model"])
    target = out / "converted.wav"
    assert_chain_safe(config.root, target)
    run(_voice_argv([*command, str(config.applio_core)], model, clip, target, params),
        "声音转换", (base + 10, 96), reporter=emit)
    if not target.is_file():
        _adopt_convert_output(target)
    return [_check_output(config, target)]


def _run_mix(config: WorkerConfig, params: dict, inputs: list[Path], folder: Path,
             out: Path, run, emit) -> list[Path]:
    if config.ffmpeg is None:
        raise RuntimeError("Windows Worker 未配置 FFmpeg，无法混音")
    for source in inputs:
        if source.suffix.lower() not in AUDIO:
            raise ValueError("混音只接受音频文件")
    vocals_db = _number(params, "vocals_db", 0, -60, 12, (int, float))
    instrumental_db = _number(params, "instrumental_db", -6, -60, 12, (int, float))
    normalize = _bool_param(params, "normalize", True)
    reverb = _reverb_amount(params)
    _check_free_space(config, folder, sum(path.stat().st_size for path in inputs))
    target = out / "mix.wav"
    assert_chain_safe(config.root, target)
    run([str(config.ffmpeg), "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
         "-f", "wav", "-protocol_whitelist", "file", "-i", str(inputs[0]),
         "-f", "wav", "-protocol_whitelist", "file", "-i", str(inputs[1]),
         "-filter_complex", _mix_filter(vocals_db, instrumental_db, reverb, normalize),
         "-map", "[mix]", "-ar", "44100", "-c:a", "pcm_s16le", str(target)],
        "混音", (0, 96), cwd=folder, reporter=emit)
    return [_check_output(config, target)]


def _run_pipeline(config: WorkerConfig, models: ModelRegistry, kind: str, params: dict,
                  inputs: list[Path], folder: Path, out: Path, command: list[str],
                  run, emit) -> list[Path]:
    if kind in {"separate_vocals", "remove_backing", "remove_reverb", "denoise"} and len(inputs) > 1:
        if len(inputs) > 16 or any(source.suffix.lower() != ".wav" for source in inputs):
            raise ValueError("批量分离需要 2–16 个已经提取的 WAV 文件")
        files = []
        for index, source in enumerate(inputs, start=1):
            scratch = ensure_dir(folder / f"source-{index:03d}")
            for artifact in _run_separation(
                config, models, kind, params, source, scratch, scratch, command, run, emit,
                (95 * (index - 1) // len(inputs), 95 * index // len(inputs)),
            ):
                target = out / f"{artifact.stem}-{index:03d}.wav"
                files.append(_copy_output(config, artifact, target))
        return files
    expected = 2 if kind == "mix" else 1
    if len(inputs) != expected:
        raise ValueError(
            f"{_STEP_LABELS.get(kind, kind)}需要 {expected} 个输入文件，实际收到 {len(inputs)} 个"
        )
    for source in inputs:
        assert_chain_safe(config.root, source)
    if kind == "mix":
        return _run_mix(config, params, inputs, folder, out, run, emit)
    source = inputs[0]
    if source.suffix.lower() not in PIPELINE_INPUTS:
        raise ValueError("请选择一个音频文件或带音轨的 MP4")
    temporary: Path | None = None
    try:
        if source.suffix.lower() == ".mp4":
            if config.ffmpeg is None:
                raise RuntimeError("Windows Worker 未配置 FFmpeg，无法提取 MP4 的音轨")
            temporary = folder / "source-audio.wav"
            assert_chain_safe(config.root, temporary)
            run(_extract_argv(config, source, temporary), "提取视频音轨", (0, 8),
                cwd=folder, reporter=emit)
            source = temporary
        base = 8 if temporary is not None else 0
        if kind in {"separate_vocals", "remove_backing", "remove_reverb", "denoise"}:
            return _run_separation(config, models, kind, params, source, folder, out,
                                   command, run, emit, (base, 96))
        if kind == "convert":
            model = models.resolve_voice(params["model"])
            target = out / "converted.wav"
            assert_chain_safe(config.root, target)
            run(_voice_argv([*command, str(config.applio_core)], model, source, target, params),
                "声音转换", (base, 96), reporter=emit)
            if not target.is_file():
                _adopt_convert_output(target)
            return [_check_output(config, target)]
        return _run_preview(config, models, params, source, folder, out, command, run,
                            emit, base=base)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def run_engine(config: WorkerConfig, models: ModelRegistry, job: dict, inputs: list[Path],
               folder: Path, cancel: Event, report) -> list[Path]:
    kind = job["kind"]
    params = job["params"]
    out = ensure_dir(folder / "output")
    assert_chain_safe(config.root, out)
    for source in inputs:
        assert_chain_safe(config.root, source)
    command = [str(config.python_exe), "-B", "-u"]
    app_command = [*command, str(config.applio_core)]
    log = folder / "log.txt"
    assert_chain_safe(config.root, log)
    applio_prefs = folder / "applio-config.json"
    assert_chain_safe(config.root, applio_prefs)
    applio_prefs.write_text("{}", encoding="utf-8")
    env = config.child_env({"APPLIO_CONFIG_FILE": str(applio_prefs),
                            "CUDA_VISIBLE_DEVICES": config.gpu})

    def run(arguments, phase, bounds, *, cwd=None, extra=None, total_epochs=None,
            reporter=report, progress_passes=1):
        if cancel.is_set():
            raise JobCancelled("作业已取消")
        low, high = bounds
        reporter(low if low else None, phase)

        def on_progress(percent, _phase):
            reporter(None if percent is None else round(low + (high - low) * percent / 100), phase)

        result = ProcessRunner(log_path=log, cancel_event=cancel, phase=phase, total_epochs=total_epochs,
                               progress_callback=on_progress, progress_passes=progress_passes).run(
            arguments, cwd=cwd or config.applio_root, env={**env, **(extra or {})},
            timeout=config.command_timeout)
        if result.cancelled or cancel.is_set():
            raise JobCancelled("作业已取消")
        if not result.ok or any(marker in result.tail for marker in FAILURE_MARKERS):
            raise RuntimeError(explain_failure(phase, result))

    # The goal pipeline reports progress monotonically even when a later phase
    # parser resets its own counter; legacy jobs keep their existing reporter.
    progress_state = {"last": -1.0}

    def emit(value, phase):
        if value is None and progress_state["last"] >= 0:
            value = progress_state["last"]
        if value is not None:
            value = max(float(value), progress_state["last"])
            progress_state["last"] = value
        report(value, phase)

    if kind == "separate" or (kind == "convert" and not params.get("_pipeline")):
        if len(inputs) != 1 or inputs[0].suffix.lower() not in AUDIO | {".mp4"}:
            raise ValueError("请选择一个音频文件或带音轨的 MP4")
        fmt = str(params.get("format", "wav")).lower()
        if fmt not in FORMATS:
            raise ValueError("输出格式不受支持")
        extracted: Path | None = None
        try:
            source = inputs[0]
            start = 0
            if source.suffix.lower() == ".mp4":
                if config.ffmpeg is None:
                    raise RuntimeError("Windows Worker 未配置 FFmpeg，无法提取 MP4 的音轨")
                target = folder / "source-audio.wav"
                assert_chain_safe(config.root, target)
                extracted = target
                run([str(config.ffmpeg), "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                     "-protocol_whitelist", "file", "-f", "mov", "-i", str(source), "-map", "0:a:0", "-vn", "-sn", "-dn", "-c:a", "pcm_s16le",
                     str(extracted)], "提取视频音轨", (0, 8), cwd=folder)
                source = extracted
                start = 8
            if kind == "separate":
                model = models.resolve_separation(params["model"])
                model_path = model["resolved_path"]
                stem = params.get("stem", "all")
                if stem != "all" and stem not in model["stems"]:
                    raise ValueError("分离模型不支持这个输出轨")
                arguments = [*command, "-c", CUDA_SEPARATOR, str(source), "-m", model_path.name,
                             "--model_file_dir", str(model_path.parent), "--output_dir", str(out),
                             "--output_format", fmt.upper()]
                if stem != "all":
                    arguments += ["--single_stem", stem]
                if model_path.suffix.lower() == ".onnx":
                    arguments += ["--mdx_segment_size", "256", "--mdx_overlap", "0.25", "--mdx_batch_size", "1"]
                elif model_path.suffix.lower() == ".pth":
                    arguments += ["--vr_window_size", "512", "--vr_aggression", "5"]
                run(arguments, "GPU 分离", (start, 96), cwd=config.root)
            else:
                model = models.resolve_voice(params["model"])
                f0 = params.get("f0_method", "rmvpe")
                if f0 not in METHODS:
                    raise ValueError("音高算法不受支持")
                arguments = [*app_command, "infer", "--input-path", str(source),
                             "--output-path", str(out / "converted.wav"),
                             "--pth-path", str(model["resolved_path"]),
                             "--index-path", str(model["resolved_index"] or ""),
                             "--pitch", _number(params, "pitch", 0, -24, 24, int),
                             "--index-rate", _number(params, "index_rate", 0.75, 0, 1, (int, float)),
                             "--protect", _number(params, "protect", 0.5, 0, 0.5, (int, float)),
                             "--f0-method", f0, "--export-format", fmt.upper()]
                run(arguments, "声音转换", (start, 96))
        finally:
            if extracted is not None:
                extracted.unlink(missing_ok=True)
    elif kind == "train":
        dataset = ensure_dir(folder / "dataset")
        max_dataset = config.max_dataset_bytes
        total_dataset = 0
        for index, source in enumerate(inputs):
            if cancel.is_set():
                raise JobCancelled("作业已取消")
            if source.suffix.lower() == ".zip":
                destination = dataset / f"archive-{index}"
                contents = extract_zip(source, destination, allowed_extensions=AUDIO,
                                       limits=ZipLimits(max_total_bytes=max_dataset - total_dataset),
                                       base=folder)
                total_dataset += sum((destination / relative).stat().st_size for relative in contents)
            elif source.suffix.lower() in AUDIO:
                total_dataset += source.stat().st_size
                if total_dataset > max_dataset:
                    raise ValueError("训练数据超过展开上限")
                shutil.copyfile(source, dataset / f"sample-{index}{source.suffix.lower()}")
            else:
                raise ValueError("训练只接受音频或 ZIP")
        pipeline = params.get("_pipeline") is True
        logs = out if pipeline else ensure_dir(folder / "training")
        _copy_reference(config.root, config.applio_root / "logs/reference", logs / "reference")
        rate = params.get("sample_rate", 40000)
        if rate not in (32000, 40000, 48000):
            raise ValueError("采样率不受支持")
        train_opts = [*command, "-c", f"INDEX_ENTRY = {INDEX_ENTRY!r}\n{TRAIN_ENTRY}",
                      "train", "--model-name", "voice", "--sample-rate", str(rate)]
        precut, extraction, setup = [], [], []
        vocoder = "HiFi-GAN"
        if pipeline:
            for key, options in {
                "cut_preprocess": ("Automatic", "Skip", "Simple"),
                "normalization_mode": ("none", "pre", "post"),
                "chunk_len": tuple(str(i / 2) for i in range(1, 11)),
                "overlap_len": tuple(str(i / 10) for i in range(5)),
            }.items():
                if key in params:
                    if params[key] not in options:
                        raise ValueError(f"参数 {key} 的选项不合法")
                    precut.extend((f"--{key.replace('_', '-')}", params[key]))
            if _bool_param(params, "process_effects", False):
                precut.append("--process-effects")
            method = params.get("f0_method", "rmvpe")
            if method not in METHODS:
                raise ValueError("音高提取算法不受支持")
            extraction = ["--include-mutes", _number(params, "include_mutes", 2, 0, 10, int)]
            vocoder = params.get("vocoder", "HiFi-GAN")
            if vocoder not in ("HiFi-GAN", "RefineGAN", "MRF HiFi-GAN"):
                raise ValueError("声码器不受支持")
            algorithm = params.get("index_algorithm", "Auto")
            if algorithm not in ("Auto", "Faiss", "KMeans"):
                raise ValueError("索引算法不受支持")
            setup += ["--vocoder", vocoder, "--index-algorithm", algorithm]
            if _bool_param(params, "cache_data_in_gpu", False):
                setup.append("--cache-data-in-gpu")
        else:
            method = "rmvpe"
        if not pipeline or _bool_param(params, "checkpointing", True):
            setup.append("--checkpointing")
        pretrained = params.get("pretrained", "default")
        train_opts += _pretrained_train_options(config, models, str(pretrained), rate, vocoder)
        extra = {"APPLIO_LOGS_DIR": str(logs)}
        if pipeline:
            extra["GETMEDIA_TTS_KEEP_CHECKPOINTS"] = "1"
        common = ["--model-name", "voice", "--sample-rate", str(rate), "--cpu-cores", str(config.cpu_cores)]
        run([*app_command, "preprocess", *common, "--dataset-path", str(dataset), *precut],
            "数据预处理", (0, 12), extra=extra)
        run([*app_command, "extract", *common, "--gpu", "0", "--f0-method", method, *extraction],
            "特征提取", (12, 32), extra=extra)
        epochs = _number(params, "epochs", 20, 1, 10000, int)
        interval = min(int(epochs), int(_number(params, "save_every", 5, 1, 100, int)))
        run([*train_opts, "--gpu", "0", "--total-epoch", epochs, "--save-every-epoch", str(interval),
             "--batch-size", _number(params, "batch_size", 2, 1, 50 if pipeline else 16, int),
             "--save-every-weights", *setup], "训练模型", (32, 96),
            extra=extra, total_epochs=int(epochs))
        project = logs / "voice"
        exports = list(project.glob("voice_*.pth"))
        if not exports:
            raise RuntimeError("训练未生成可用于推理的模型")
        if pipeline:
            run([*command, "-c", EXPORT_SAVED_CHECKPOINTS, str(project), vocoder],
                "核对每个保存点的推理权重", (96, 98), extra=extra, reporter=emit)
            files = []
            for item in sorted(project.iterdir()):
                if item.suffix.lower() not in {".pth", ".index"}:
                    continue
                files.append(_check_output(config, item))
            return files
        model = max(exports, key=lambda p: p.stat().st_mtime_ns)
        index = max(project.glob("*.index"), key=lambda p: p.stat().st_mtime_ns, default=None)
        if index is None or not index.stat().st_size:
            raise RuntimeError("训练未生成可用索引")
        assert_chain_safe(config.root, model)
        shutil.copyfile(model, out / "model.pth")
        assert_chain_safe(config.root, index)
        shutil.copyfile(index, out / "model.index")
    elif kind == "register_checkpoint":
        model_id = "trained-" + str(params.get("registration_id", ""))
        def verify(files):
            run([*command, "-c", VERIFY_CHECKPOINT, *map(str, files)],
                "验证已复制的权重和索引", (10, 95), cwd=folder, reporter=emit)
        entry = models.register_training_checkpoint(
            inputs, model_id=model_id, label=params["label"], sample_rate=params["sample_rate"],
            reviewed=params["reviewed"], verify=verify,
        )
        result = out / "registration.json"
        atomic_write_json(result, {"model_id": entry["id"], "reviewed": entry["reviewed"]})
        return [result]
    elif kind in training_pipeline.RUN_KINDS:
        return training_pipeline.run_training_step(
            config, kind, params, inputs, folder, out, run, emit,
            command=command, input_ids=job.get("input_ids"),
        )
    elif kind in PIPELINE_KINDS:
        return _run_pipeline(config, models, kind, params, inputs, folder, out,
                             command, run, emit)
    else:
        raise ValueError("无法识别的作业类型")

    files = []
    for output in sorted(out.iterdir()):
        assert_chain_safe(out, output)
        if output.is_file() and output.suffix.lower() in AUDIO | {".pth", ".index"} and output.stat().st_size:
            files.append(output)
    if not files:
        raise RuntimeError("作业未生成有效输出")
    return files
