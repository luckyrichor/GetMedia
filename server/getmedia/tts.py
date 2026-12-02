"""Windows TTS：任务 / 文件 / 作业 / 动作队列的持久化服务。

浏览器永远只看到 uuid 和展示名；服务端暂存文件的真实路径由任务/文件 uuid 拼出。
所有写操作都在 ``BEGIN IMMEDIATE`` 事务里完成（见 db.make_engine），动作领取用
``status='claimed' + boot_id + lease_until`` 的持久租约，服务端重启不会重复派发。

状态机（作业）::

    queued -> preparing -> running -> uploading_result -> succeeded
                                 \\-> failed / cancelled / interrupted

调用方（tts_api / tts_worker_app）只负责 HTTP 形状，业务规则都在这里。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import unicodedata
import uuid
from pathlib import Path
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import text
from sqlalchemy.engine import Engine

from .config import Settings
from . import tts_training as training
from .tts_catalog import CatalogError, load_catalog, summary as catalog_summary

# ---------- 常量 ----------

JOB_ACTIVE = ("queued", "preparing", "running", "uploading_result")
JOB_TERMINAL = ("succeeded", "failed", "cancelled", "interrupted")
JOB_STATUSES = frozenset(JOB_ACTIVE + JOB_TERMINAL)
ACTION_TYPES = frozenset({"task", "upload", "job", "restore", "register", "delete_file",
                          "delete_task", "model_download"})
DOWNLOAD_ACTIVE = frozenset({"queued", "downloading", "validating"})
DOWNLOAD_TERMINAL = frozenset({"done", "error"})
DOWNLOAD_MAX_ATTEMPTS = 5
FILE_KINDS = frozenset({"input", "output"})
TERMINAL_FINISH = frozenset({"succeeded", "failed", "cancelled", "interrupted"})
EVENT_STATUSES = frozenset({"preparing", "running", "uploading_result"})
EMPTY_CAPABILITIES = {
    "separation": [],
    "voice": [],
    "pretrained": [],
    "f0_methods": [],
    "formats": [],
}

# ---------- 目标流水线（阶段 1 只做目标 B「翻唱」） ----------

PIPELINE_KINDS = ("separate_vocals", "remove_backing", "remove_reverb",
                  "preview_clip", "convert", "mix", "extract_audio", "prepare_dataset",
                  "dataset_review", "train", "checkpoint_compare", "register_checkpoint", "denoise")
PIPELINE_TARGETS = frozenset({"cover", "train", "train_cover", "vocals", "custom"})
TRAIN_TARGETS = frozenset({"train", "train_cover"})
COVER_STEPS = ("separate_vocals", "remove_backing", "remove_reverb", "preview_clip", "convert", "mix")
VOCAL_STEPS = ("extract_audio", "separate_vocals", "remove_backing", "remove_reverb", "denoise")
CUSTOM_STEPS = (*VOCAL_STEPS, "convert", "mix")
SKIPPABLE_KINDS = frozenset({"remove_backing", "remove_reverb", "preview_clip"})
RUN_STATUSES = frozenset({"queued", "running", "paused", "waiting_user",
                          "succeeded", "failed", "cancelled", "interrupted"})
RUN_ACTIVE = frozenset({"queued", "running"})
RUN_TERMINAL = frozenset({"succeeded", "failed", "cancelled", "interrupted"})
STEP_STATUSES = frozenset({"pending", "queued", "running", "waiting_user",
                           "succeeded", "failed", "skipped", "cancelled", "interrupted"})
STEP_TERMINAL = frozenset({"succeeded", "skipped", "failed", "cancelled", "interrupted"})
# Worker 上 runs/<run uuid>.json 的结构版本；服务端与工作机各自校验，未知版本跳过。
SNAPSHOT_SCHEMA = 1
SNAPSHOT_MAX_STEPS = 32
SNAPSHOT_MAX_FILES = 4096
TRAIN_FILE_LIMIT = 8 * 1024**3
SNAPSHOT_BATCH = 50
PRESETS = ("fast", "standard", "quality")

# 友好角色：只按 Worker 实际回传的文件名判定，服务端不信任额外字段。
_ROLE_BY_NAME = {
    "vocals.wav": "vocals",
    "instrumental.wav": "instrumental",
    "converted.wav": "converted",
    "mix.wav": "mix",
}
_STEP_REQUIRED_ROLES = {
    "separate_vocals": frozenset({"vocals", "instrumental"}),
    "remove_backing": frozenset({"vocals"}),
    "remove_reverb": frozenset({"vocals"}),
    "denoise": frozenset({"vocals"}),
    "preview_clip": frozenset({"converted"}),
    "convert": frozenset({"converted"}),
    "mix": frozenset({"mix"}),
}
_CONVERT_KEYS = ("model", "f0_method", "pitch", "index_rate", "protect")
_AUDIO_SUFFIXES = frozenset({".wav", ".mp3", ".flac", ".ogg", ".m4a", ".aac", ".opus", ".aiff", ".wma"})
_MEDIA_TYPES = {
    ".wav": "audio/wav", ".mp3": "audio/mpeg", ".flac": "audio/flac", ".ogg": "audio/ogg",
    ".m4a": "audio/mp4", ".aac": "audio/aac", ".opus": "audio/opus",
    ".aiff": "audio/aiff", ".wma": "audio/x-ms-wma",
}

_PRESET_DEFINITIONS = {
    "fast": {
        "label": "快速",
        "description": "音高算法开销低，适合先听整体效果",
        "params": {"convert": {"f0_method": "rmvpe", "index_rate": 0.6, "protect": 0.35},
                   "preview_clip": {"duration_seconds": 10},
                   "mix": {"instrumental_db": -5}},
    },
    "standard": {
        "label": "标准",
        "description": "默认平衡，兼顾速度与音质",
        "params": {"convert": {"f0_method": "rmvpe", "index_rate": 0.75, "protect": 0.5},
                   "preview_clip": {"duration_seconds": 15},
                   "mix": {"instrumental_db": -6}},
    },
    "quality": {
        "label": "高质量",
        "description": "更细的音高跟踪，耗时更长",
        "params": {"convert": {"f0_method": "fcpe", "index_rate": 0.9, "protect": 0.5},
                   "preview_clip": {"duration_seconds": 20},
                   "mix": {"instrumental_db": -6}},
    },
}

_UUID_RE = re.compile(r"^[0-9a-f]{32}$")
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_BOOT_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_TOKEN_RE = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"
_CTRL = re.compile(r"[\x00-\x1f\x7f]")

# 新建任务名的白名单。只用于 create_task；文件/模型/清单里的旧名字继续走
# validate_name，避免收紧历史数据。
_TASK_NAME_MAX = 120
_TASK_NAME_DOTS = frozenset("·・‧•･⋅")
_TASK_NAME_DETAIL = "任务名只能包含文字、数字、空格、连字符、下划线和中点"


class TtsError(Exception):
    """带 HTTP 语义的业务错误；两个 HTTP 层都映射成 ``{detail, code}``。"""

    def __init__(self, status: int, code: str, detail: str):
        super().__init__(code)
        self.status, self.code, self.detail = status, code, detail


class _StepUnavailable(Exception):
    """流水线内部：上游产物缺失/未就绪，当前步骤不能开始。"""


# ---------- 基础校验 ----------

def new_id() -> str:
    return uuid.uuid4().hex


def now_int(value) -> int:
    return int(value)


def clean_text(value, limit: int, *, fallback: str = "") -> str:
    if not isinstance(value, str):
        return fallback
    out = _CTRL.sub("", value).strip()
    return out[:limit] or fallback


def validate_id(value, field: str = "id") -> str:
    if not isinstance(value, str) or not _UUID_RE.match(value):
        raise TtsError(422, "invalid_id", f"{field} 必须是 32 位十六进制编号")
    return value


def validate_sha(value, field: str = "sha256") -> str:
    if not isinstance(value, str) or not _SHA_RE.match(value.lower()):
        raise TtsError(422, "invalid_sha256", f"{field} 必须是 64 位十六进制 SHA-256")
    return value.lower()


def validate_name(value, field: str = "名字") -> str:
    out = clean_text(value, 255)
    if not out:
        raise TtsError(422, "invalid_name", f"{field}不能为空")
    return out


def validate_task_name(value) -> str:
    """新建任务名的白名单校验。

    允许各语种文字、数字、组合记号、ASCII 空格、连字符、下划线和常见中点；
    其余标点、控制符、其他空白一律拒绝。**不裁剪、不替换**输入，避免悄悄把
    坏名字洗成另一个名字。历史任务只在展示时读取，不经过这里。
    """
    if not isinstance(value, str) or not value:
        raise TtsError(422, "invalid_task_name", "任务名不能为空")
    if len(value) > _TASK_NAME_MAX:
        raise TtsError(422, "invalid_task_name", f"任务名不能超过 {_TASK_NAME_MAX} 个字符")
    if value != value.strip():
        raise TtsError(422, "invalid_task_name", "任务名首尾不能有空白")
    has_text = False
    for ch in value:
        category = unicodedata.category(ch)
        if category[0] in ("L", "N"):
            has_text = True
        elif category[0] == "M":
            continue
        elif ch == " " or ch in "-_" or ch in _TASK_NAME_DOTS:
            continue
        else:
            raise TtsError(422, "invalid_task_name", _TASK_NAME_DETAIL)
    if not has_text:
        raise TtsError(422, "invalid_task_name", "任务名不能只有符号或空格")
    return value


def validate_boot(value) -> str:
    if not isinstance(value, str) or not _BOOT_RE.match(value):
        raise TtsError(422, "invalid_boot_id", "boot_id 不合法")
    return value


def safe_rel_path(value, *, job_id: str | None = None) -> str:
    """校验工作机传回的相对路径：POSIX 分段、无盘符/反斜杠/上跳，且位于 input 或 jobs/<id>/output。"""
    if not isinstance(value, str):
        raise TtsError(422, "invalid_path", "文件路径不合法")
    raw = value.strip()
    if not raw or len(raw) > 512 or raw.startswith("/") or "\\" in raw or ":" in raw or "\x00" in raw:
        raise TtsError(422, "invalid_path", "文件路径不合法")
    parts = raw.split("/")
    if len(parts) < 2 or len(parts) > 12:
        raise TtsError(422, "invalid_path", "文件路径不合法")
    for part in parts:
        if not part or part in (".", "..") or len(part) > 128:
            raise TtsError(422, "invalid_path", "文件路径不合法")
    if parts[0] == "input":
        return raw
    if parts[0] == "jobs" and len(parts) >= 4 and parts[2] == "output":
        validate_id(parts[1], "作业编号")
        if job_id is not None and parts[1] != job_id:
            raise TtsError(422, "invalid_path", "输出路径不属于该作业")
        return raw
    raise TtsError(422, "invalid_path", "文件路径必须位于 input/ 或 jobs/<id>/output/ 下")


def sha256_file(path: Path, limit: int | None = None) -> tuple[int, str]:
    h, size = hashlib.sha256(), 0
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            size += len(chunk)
            if limit is not None and size > limit:
                raise TtsError(413, "file_too_large", "文件超过单个上限")
            h.update(chunk)
    return size, h.hexdigest()


# ---------- 参数模型（与 Windows 端各自校验一遍） ----------

class SeparateParams(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str = Field(min_length=1, max_length=64, pattern=_TOKEN_RE)
    stem: str = Field(default="all", pattern=r"^[A-Za-z][A-Za-z0-9_ -]{0,31}$")
    format: Literal["wav", "flac", "mp3", "ogg", "m4a"] = "wav"


class ConvertParams(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str = Field(min_length=1, max_length=64, pattern=_TOKEN_RE)
    pitch: int = Field(default=0, ge=-24, le=24)
    index_rate: float = Field(default=0.75, ge=0, le=1)
    f0_method: Literal["rmvpe", "crepe", "fcpe"] = "rmvpe"
    protect: float = Field(default=0.5, ge=0, le=0.5)
    format: Literal["wav", "flac", "mp3", "ogg", "m4a"] = "wav"


class TrainParams(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=64)
    sample_rate: Literal[32000, 40000, 48000] = 40000
    epochs: int = Field(default=20, ge=1, le=2000)
    batch_size: int = Field(default=2, ge=1, le=16)
    save_every: int = Field(default=5, ge=1, le=100)
    pretrained: str = Field(default="default", pattern=r"^(default|none|[A-Za-z0-9][A-Za-z0-9._-]{0,63})$")

    @field_validator("name")
    @classmethod
    def _name(cls, v):
        return validate_name(v, "模型名")


_PARAM_MODELS = {"separate": SeparateParams, "convert": ConvertParams, "train": TrainParams}


def validate_params(kind: str, params) -> dict:
    model = _PARAM_MODELS.get(kind)
    if model is None:
        raise TtsError(422, "invalid_kind", "不支持的作业类型")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise TtsError(422, "invalid_params", "参数格式不正确")
    try:
        return model.model_validate(params).model_dump()
    except ValidationError:
        raise TtsError(422, "invalid_params", "参数超出允许范围") from None


# ---------- 流水线参数：描述（给页面）+ 服务端白名单（真正执行时校验） ----------

_SEPARATION_PURPOSE = {
    "separate_vocals": "separation",
    "remove_backing": "backing",
    "remove_reverb": "reverb",
    "denoise": "denoise",
}

_PURPOSE_ALIASES = {
    "separate": "separation", "separation": "separation", "separate_vocals": "separation",
    "backing": "backing", "remove_backing": "backing",
    "reverb": "reverb", "dereverb": "reverb", "remove_reverb": "reverb",
    "denoise": "denoise", "remove_denoise": "denoise",
}

# 分离器高级参数：默认值取自 Windows 实测的 audio-separator 0.48 基线。
# 每个族只在下发给 Worker 时保留与该模型架构相符的键；Worker 仍会再校验一遍。
# 不给路径类、系统/GPU 检查或任意命令行参数留口子。
_SEPARATION_COMMON_SPECS = {
    "normalization": {
        "label": "响度归一化", "type": "number", "default": 0.9, "min": 0.0, "max": 1.0,
        "group": "通用", "level": "advanced",
        "description": "输出响度归一化强度，0 表示不处理",
    },
    "amplification": {
        "label": "输出增益", "type": "number", "default": 0.0, "min": -20.0, "max": 20.0,
        "group": "通用", "level": "advanced",
        "description": "分离结果的额外增益（dB），0 表示保持原音量",
    },
    "invert_spect": {
        "label": "反相频谱", "type": "boolean", "default": False,
        "group": "通用", "level": "advanced",
        "description": "反转频谱相位，仅当模型说明要求时开启",
    },
    "chunk_duration": {
        "label": "分块时长", "type": "number", "default": None, "min": 1.0, "max": 600.0,
        "group": "通用", "level": "advanced",
        "description": "长音频分块处理的秒数，留空使用工作机默认值",
    },
    "sample_rate": {
        "label": "输出采样率", "type": "integer", "default": None, "min": 8000, "max": 48000,
        "group": "通用", "level": "advanced",
        "description": "输出采样率（Hz），留空使用工作机默认值",
    },
}

_SEPARATION_FAMILY_SPECS = {
    "mdx": {
        "mdx_segment_size": {
            "label": "分段长度", "type": "integer", "default": 256, "min": 32, "max": 1024,
            "group": "MDX 参数", "level": "advanced",
            "description": "MDX 分段帧长，越大越吃显存，通常保持默认",
        },
        "mdx_overlap": {
            "label": "分段重叠", "type": "number", "default": 0.25, "min": 0.0, "max": 0.99,
            "group": "MDX 参数", "level": "advanced",
            "description": "相邻分段的重叠比例，越大越平滑但更慢",
        },
        "mdx_batch_size": {
            "label": "批大小", "type": "integer", "default": 1, "min": 1, "max": 8,
            "group": "MDX 参数", "level": "advanced",
            "description": "一次处理的分段数量，增大可提速但更吃显存",
        },
        "mdx_hop_length": {
            "label": "跳长", "type": "integer", "default": 1024, "min": 256, "max": 8192,
            "group": "MDX 参数", "level": "advanced",
            "description": "MDX 频谱跳长，通常保持默认",
        },
        "mdx_enable_denoise": {
            "label": "分离前去噪", "type": "boolean", "default": False,
            "group": "MDX 参数", "level": "advanced",
            "description": "分离前先做一次降噪，可能损失细节",
        },
    },
    "vr": {
        "vr_batch_size": {
            "label": "批大小", "type": "integer", "default": 1, "min": 1, "max": 8,
            "group": "VR 参数", "level": "advanced",
            "description": "一次处理的分段数量，增大可提速但更吃显存",
        },
        "vr_window_size": {
            "label": "窗口大小", "type": "integer", "default": 512, "min": 320, "max": 1024,
            "group": "VR 参数", "level": "advanced",
            "description": "VR 推理窗口，通常保持 512",
        },
        "vr_aggression": {
            "label": "激进程度", "type": "integer", "default": 5, "min": 0, "max": 20,
            "group": "VR 参数", "level": "advanced",
            "description": "去伴奏强度，过大会伤到人声",
        },
        "vr_enable_tta": {
            "label": "TTA 增强", "type": "boolean", "default": False,
            "group": "VR 参数", "level": "advanced",
            "description": "测试时增强，质量更好但耗时成倍增加",
        },
        "vr_high_end_process": {
            "label": "高频补偿", "type": "boolean", "default": False,
            "group": "VR 参数", "level": "advanced",
            "description": "补回分离损失的高频",
        },
        "vr_enable_post_process": {
            "label": "后处理", "type": "boolean", "default": False,
            "group": "VR 参数", "level": "advanced",
            "description": "按阈值再过滤一遍残留伴奏",
        },
        "vr_post_process_threshold": {
            "label": "后处理阈值", "type": "number", "default": 0.2, "min": 0.0, "max": 1.0,
            "group": "VR 参数", "level": "advanced",
            "description": "后处理判定的阈值，仅在后处理开启时有意义",
        },
    },
    "mdxc": {
        "mdxc_segment_size": {
            "label": "分段长度", "type": "integer", "default": 256, "min": 32, "max": 1024,
            "group": "MDX-C 参数", "level": "advanced",
            "description": "MDX-C 分段帧长，越大越吃显存",
        },
        "mdxc_override_model_segment_size": {
            "label": "覆盖模型分段", "type": "boolean", "default": False,
            "group": "MDX-C 参数", "level": "advanced",
            "description": "用上面的分段长度覆盖模型自带设置",
        },
        "mdxc_overlap": {
            "label": "重叠片段数", "type": "integer", "default": None, "min": 1, "max": 16,
            "group": "MDX-C 参数", "level": "advanced",
            "description": "相邻分段参与混合的数量，留空使用已安装版本的默认值",
        },
        "mdxc_batch_size": {
            "label": "批大小", "type": "integer", "default": None, "min": 1, "max": 8,
            "group": "MDX-C 参数", "level": "advanced",
            "description": "一次处理的分段数量，留空使用模型默认值",
        },
        "mdxc_pitch_shift": {
            "label": "音高偏移", "type": "integer", "default": 0, "min": -12, "max": 12,
            "group": "MDX-C 参数", "level": "advanced",
            "description": "分离时的音高偏移（半音），0 表示不变",
        },
    },
    # Demucs 的开关在上游 argparse 里是 store_true 且默认值不可逆，无法安全地
    # 传 False 关闭；这里保留空表，只用默认参数，不暴露半开半闭的开关。
    "demucs": {},
    "roformer": {},
}

# 转换（Applio infer）在原有参数之外的进阶项。默认值对齐 Applio 的既有行为。
_VOICE_ADVANCED_SPECS = {
    "volume_envelope": {
        "label": "音量包络", "type": "number", "default": 1.0, "min": 0.0, "max": 1.0,
        "group": "细节", "level": "advanced",
        "description": "按原唱音量包络缩放，1 表示完全跟随",
    },
    "f0_autotune": {
        "label": "音高自动校准", "type": "boolean", "default": False,
        "group": "音高", "level": "advanced",
        "description": "把音高吸附到半音，适合走音明显的素材",
    },
    "f0_autotune_strength": {
        "label": "校准强度", "type": "number", "default": 1.0, "min": 0.0, "max": 1.0,
        "group": "音高", "level": "advanced",
        "description": "自动校准的作用强度，仅在开启校准后使用",
    },
    "proposed_pitch": {
        "label": "音高建议", "type": "boolean", "default": False,
        "group": "音高", "level": "advanced",
        "description": "使用模型给出的音高建议",
    },
    "proposed_pitch_threshold": {
        "label": "建议阈值", "type": "integer", "default": 155, "min": 50, "max": 1199,
        "group": "音高", "level": "advanced",
        "description": "音高建议的判定阈值，仅在开启建议后使用",
    },
    "sid": {
        "label": "说话人编号", "type": "integer", "default": 0, "min": 0, "max": 99,
        "group": "细节", "level": "advanced",
        "description": "多说话人模型的音色编号，单说话人保持 0",
    },
    "formant_shifting": {
        "label": "共振峰转换", "type": "boolean", "default": False,
        "group": "音色", "level": "advanced", "description": "启用共振峰位置和音色调整",
    },
    "formant_qfrency": {
        "label": "共振峰频率", "type": "number", "default": 1.0, "min": 0.0, "max": 2.0,
        "group": "音色", "level": "advanced",
        "description": "共振峰频率系数，影响音色（timbre），1 表示不变",
    },
    "formant_timbre": {
        "label": "共振峰音色", "type": "number", "default": 1.0, "min": 0.0, "max": 2.0,
        "group": "音色", "level": "advanced", "description": "启用共振峰转换时生效，1 表示保持",
    },
}

_VOICE_KEYS = _CONVERT_KEYS + tuple(_VOICE_ADVANCED_SPECS)
_SEPARATION_SPECS = {
    **_SEPARATION_COMMON_SPECS,
    **{key: spec for specs in _SEPARATION_FAMILY_SPECS.values() for key, spec in specs.items()},
}
_ARCH_TO_FAMILY = {
    "mdx-net": "mdx", "mdx": "mdx",
    "vr": "vr",
    "mdx-c": "mdxc", "mdxc": "mdxc",
    "demucs": "demucs",
    "roformer": "roformer",
}


def _separation_all_keys() -> tuple[str, ...]:
    keys = tuple(_SEPARATION_COMMON_SPECS)
    for specs in _SEPARATION_FAMILY_SPECS.values():
        keys += tuple(specs)
    return ("model",) + keys


_SEPARATION_KEYS = _separation_all_keys()

_PIPELINE_KEYS = {
    "separate_vocals": _SEPARATION_KEYS,
    "remove_backing": _SEPARATION_KEYS,
    "remove_reverb": _SEPARATION_KEYS,
    "denoise": _SEPARATION_KEYS,
    "extract_audio": (),
    "preview_clip": _VOICE_KEYS + ("start_seconds", "duration_seconds"),
    "convert": _VOICE_KEYS,
    "mix": ("vocals_db", "instrumental_db", "reverb", "normalize"),
}


def _separation_family(caps, model_id: str) -> str | None:
    """从 Worker 上报的 architecture 判断该模型适用哪组参数。"""
    for entry in _caps_list(caps, "separation"):
        if not isinstance(entry, dict) or entry.get("id") != model_id:
            continue
        architecture = str(entry.get("architecture") or "").strip().casefold()
        return _ARCH_TO_FAMILY.get(architecture)
    return None


def _caps_list(caps, key: str) -> list:
    value = (caps or {}).get(key)
    return value if isinstance(value, list) else []


def _separation_choices(caps, purpose: str) -> list[str]:
    """Select only models advertised for the requested processing purpose."""
    models = []
    for entry in _caps_list(caps, "separation"):
        if not isinstance(entry, dict):
            continue
        model_id = entry.get("id")
        if not isinstance(model_id, str) or not re.fullmatch(_TOKEN_RE, model_id):
            continue
        raw = entry.get("purpose")
        if isinstance(raw, str) and raw.strip():
            if _PURPOSE_ALIASES.get(raw.strip().lower()) != purpose:
                continue
        else:
            label = str(entry.get("label") or "").casefold()
            if purpose != "separation" or any(
                word in label for word in ("inst_", "instrumental", "karaoke", "deecho", "dereverb", "denoise")
            ):
                continue
        models.append(model_id)
    return models


def _voice_choices(caps) -> list[str]:
    return [e["id"] for e in _caps_list(caps, "voice")
            if isinstance(e, dict) and isinstance(e.get("id"), str) and e["id"]]


def _f0_choices(caps) -> list[str]:
    values = [v for v in _caps_list(caps, "f0_methods") if isinstance(v, str) and v]
    return values or ["rmvpe", "crepe", "fcpe"]


def _model_descriptor(label: str, choices: list[str], group: str, description: str) -> dict:
    return {"key": "model", "label": label, "type": "model",
            "default": choices[0] if choices else "", "choices": list(choices),
            "group": group, "level": "common", "description": description}


def pipeline_schema(caps) -> dict:
    """页面渲染用的参数描述；choices 一律是字符串数组（模型 id / 算法名）。"""
    f0 = _f0_choices(caps)

    def separation(kind: str) -> list[dict]:
        purpose = _SEPARATION_PURPOSE[kind]
        label = {"separation": "分离模型", "backing": "去和声模型", "reverb": "去混响模型", "denoise": "降噪模型"}[purpose]
        params = [_model_descriptor(label, _separation_choices(caps, purpose), "模型",
                                    "从工作机已就绪的模型中选择；页面不传递任何路径")]
        params += [{"key": key, **spec} for key, spec in _SEPARATION_COMMON_SPECS.items()]
        for family, specs in _SEPARATION_FAMILY_SPECS.items():
            params += [{"key": key, **spec, "arch": family} for key, spec in specs.items()]
        return params

    voice = _voice_choices(caps)
    convert_params = [
        _model_descriptor("转换模型", voice, "模型", "歌声转换使用的 RVC 模型"),
        {"key": "f0_method", "label": "音高算法", "type": "select", "default": f0[0],
         "choices": list(f0), "group": "音高", "level": "common",
         "description": "音高提取算法，影响速度与音准"},
        {"key": "pitch", "label": "升降调", "type": "integer", "default": 0,
         "min": -24, "max": 24, "group": "音高", "level": "common",
         "description": "以半音为单位，0 表示不变"},
        {"key": "index_rate", "label": "索引混合", "type": "number", "default": 0.75,
         "min": 0, "max": 1, "group": "细节", "level": "advanced",
         "description": "越高越贴近模型音色，过高可能发闷"},
        {"key": "protect", "label": "辅音保护", "type": "number", "default": 0.5,
         "min": 0, "max": 0.5, "group": "细节", "level": "advanced",
         "description": "保护清辅音与呼吸声"},
    ] + [{"key": key, **spec} for key, spec in _VOICE_ADVANCED_SPECS.items()]
    preview_params = [dict(item) for item in convert_params] + [
        {"key": "start_seconds", "label": "试听起点", "type": "number", "default": None,
         "min": 0, "max": 3600, "group": "试听范围", "level": "common",
         "description": "留空使用人声中段；填数字指定起点（秒）"},
        {"key": "duration_seconds", "label": "试听时长", "type": "number", "default": 15,
         "min": 1, "max": 120, "group": "试听范围", "level": "common",
         "description": "试听片段长度"},
    ]
    return {
        "separate_vocals": separation("separate_vocals"),
        "remove_backing": separation("remove_backing"),
        "remove_reverb": separation("remove_reverb"),
        "denoise": separation("denoise"),
        "preview_clip": preview_params,
        "convert": convert_params,
        "mix": [
            {"key": "vocals_db", "label": "人声增益", "type": "number", "default": 0,
             "min": -60, "max": 12, "group": "混音", "level": "common",
             "description": "人声相对于原音量的增减（dB）"},
            {"key": "instrumental_db", "label": "伴奏增益", "type": "number", "default": -6,
             "min": -60, "max": 12, "group": "混音", "level": "common",
             "description": "伴奏相对于原音量的增减（dB）"},
            {"key": "reverb", "label": "混响", "type": "number", "default": 0,
             "min": 0, "max": 1, "group": "混音", "level": "advanced",
             "description": "0 表示不加混响"},
            {"key": "normalize", "label": "响度归一", "type": "boolean", "default": True,
             "group": "混音", "level": "advanced", "description": "输出整体响度对齐"},
        ],
    }


def pipeline_presets() -> dict:
    return {name: {"id": name, "label": body["label"], "description": body["description"],
                   "params": body["params"]}
            for name, body in _PRESET_DEFINITIONS.items()}


def _default_pipeline_params(kind: str, caps) -> dict:
    f0 = _f0_choices(caps)
    if kind in _SEPARATION_PURPOSE:
        choices = _separation_choices(caps, _SEPARATION_PURPOSE[kind])
        return {"model": choices[0] if choices else ""}
    if kind in ("preview_clip", "convert"):
        out = {"model": (_voice_choices(caps) or [""])[0],
               "f0_method": "rmvpe" if "rmvpe" in f0 else f0[0],
               "pitch": 0, "index_rate": 0.75, "protect": 0.5}
        out.update({key: spec["default"] for key, spec in _VOICE_ADVANCED_SPECS.items()})
        if kind == "preview_clip":
            out.update({"start_seconds": None, "duration_seconds": 15})
        return out
    return {"vocals_db": 0, "instrumental_db": -6, "reverb": 0, "normalize": True}


def _check_number(key: str, value, low, high, *, integer: bool = False):
    if isinstance(value, bool) or not isinstance(value, int if integer else (int, float)):
        raise TtsError(422, "invalid_params", f"参数 {key} 类型不正确")
    if not low <= value <= high:
        raise TtsError(422, "invalid_params", f"参数 {key} 超出允许范围")
    return int(value) if integer else float(value)


def _check_spec(key: str, value, spec: dict):
    """按 schema 描述校验一个标量；布尔不接受 0/1，数字不接受字符串。"""
    kind = spec.get("type")
    if value is None and spec.get("default") is None:
        return None  # 可选项留空 = 不传，交给工作机用上游默认值
    if kind == "boolean":
        if not isinstance(value, bool):
            raise TtsError(422, "invalid_params", f"参数 {key} 类型不正确")
        return value
    return _check_number(key, value, spec["min"], spec["max"], integer=(kind == "integer"))


def _separation_param_values(params: dict) -> dict:
    """先按 schema 校验所有出现的键（包括别的架构的），供后续按架构筛选。"""
    values: dict = {}
    for key, spec in _SEPARATION_SPECS.items():
        if key in params and params[key] is not None:
            values[key] = _check_spec(key, params[key], spec)
    return values


def normalize_pipeline_params(kind: str, params, caps, *, strict: bool = True) -> dict:
    """按步骤白名单校验一个步骤的参数；未知键一律拒绝。

    ``strict=False`` 只给本次不执行的步骤（显式跳过/关闭关卡）用：仍拒绝未知键和
    错误类型，但不要求工作机已经有对应用途的模型，避免"跳过该步却被模型缺失挡住"。
    """
    allowed = _PIPELINE_KEYS.get(kind)
    if allowed is None:
        raise TtsError(422, "invalid_kind", "不支持的流水线步骤")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise TtsError(422, "invalid_params", "参数格式不正确")
    unknown = set(params) - set(allowed)
    if unknown:
        raise TtsError(422, "invalid_params", "包含不支持的参数")

    if kind == "extract_audio":
        return {}
    out = _default_pipeline_params(kind, caps)
    if kind in _SEPARATION_PURPOSE:
        choices = _separation_choices(caps, _SEPARATION_PURPOSE[kind])
        model = params.get("model", out["model"])
        if not isinstance(model, str) or (model and not re.fullmatch(_TOKEN_RE, model)):
            raise TtsError(422, "invalid_params", "分离模型编号不合法")
        if strict:
            if not choices:
                raise TtsError(422, "model_unavailable", "工作机尚未上报可用的分离模型")
            if model not in choices:
                raise TtsError(422, "invalid_params", "所选分离模型不在工作机当前可用列表中")
        provided = _separation_param_values(params)
        family = _separation_family(caps, model) if model else None
        # 只保留下发后真正会执行的键：通用 + 所选模型架构对应的一组。
        # 其他架构的键即使被前端送来也已经逐项校验过，这里不再向下传递。
        applicable = [*_SEPARATION_COMMON_SPECS,
                      *_SEPARATION_FAMILY_SPECS.get(family or "", {})]
        result = {"model": model}
        for key in applicable:
            spec = _SEPARATION_SPECS[key]
            if key in provided:
                result[key] = provided[key]
            elif spec["default"] is not None:
                result[key] = spec["default"]
        out = result
    elif kind in ("preview_clip", "convert"):
        choices = _voice_choices(caps)
        model = params.get("model", out["model"])
        if not isinstance(model, str) or (model and not re.fullmatch(_TOKEN_RE, model)):
            raise TtsError(422, "invalid_params", "转换模型编号不合法")
        if strict:
            if not choices:
                raise TtsError(422, "model_unavailable", "工作机尚未上报可用的转换模型")
            if model not in choices:
                raise TtsError(422, "invalid_params", "所选转换模型不在工作机当前可用列表中")
        f0_choices = _f0_choices(caps)
        f0 = params.get("f0_method", out["f0_method"])
        if not isinstance(f0, str) or f0 not in f0_choices:
            raise TtsError(422, "invalid_params", "音高算法不可用")
        out.update({
            "model": model, "f0_method": f0,
            "pitch": _check_number("pitch", params.get("pitch", out["pitch"]), -24, 24, integer=True),
            "index_rate": _check_number("index_rate", params.get("index_rate", out["index_rate"]), 0, 1),
            "protect": _check_number("protect", params.get("protect", out["protect"]), 0, 0.5),
        })
        for key, spec in _VOICE_ADVANCED_SPECS.items():
            out[key] = _check_spec(key, params.get(key, out[key]), spec)
        if kind == "preview_clip":
            start = params.get("start_seconds", out["start_seconds"])
            out.update({
                "start_seconds": None if start is None else _check_number("start_seconds", start, 0, 3600),
                "duration_seconds": _check_number("duration_seconds",
                                                  params.get("duration_seconds", out["duration_seconds"]),
                                                  1, 120),
            })
    else:
        out.update({
            "vocals_db": _check_number("vocals_db", params.get("vocals_db", out["vocals_db"]), -60, 12),
            "instrumental_db": _check_number("instrumental_db",
                                             params.get("instrumental_db", out["instrumental_db"]), -60, 12),
            "reverb": _check_number("reverb", params.get("reverb", out["reverb"]), 0, 1),
        })
        normalize = params.get("normalize", out["normalize"])
        if not isinstance(normalize, bool):
            raise TtsError(422, "invalid_params", "参数 normalize 类型不正确")
        out["normalize"] = normalize
    return out


# ---------- 服务 ----------

class TtsService:
    def __init__(self, engine: Engine | None, settings: Settings, clock):
        self.engine, self.s, self.clock = engine, settings, clock
        self.root = Path(settings.tts_dir)
        self.staging = self.root / "staging"

    # ----- 基础 -----
    @property
    def enabled(self) -> bool:
        return bool(self.s.tts_enabled and self.engine is not None)

    def now(self) -> int:
        return int(self.clock())

    def _ensure_ready(self) -> None:
        if not self.enabled:
            raise TtsError(503, "tts_disabled", "语音功能尚未启用")
        self.staging.mkdir(parents=True, exist_ok=True)
        try:
            self.staging.chmod(0o700)
        except OSError:
            pass

    def prepare(self) -> None:
        """给 HTTP 层准备暂存目录用（上传临时文件与正式暂存同盘，rename 才是原子的）。"""
        self._ensure_ready()

    def _staging_path(self, task_id: str, file_id: str) -> Path:
        # 只用两个 uuid 拼路径；浏览器给的名字只入库展示，不参与路径
        return self.staging / validate_id(task_id, "任务编号") / validate_id(file_id, "文件编号")

    # ----- 序列化 -----
    def _file_json(self, row) -> dict:
        m = row._mapping
        return {
            "id": m["id"], "name": m["name"], "path": m["path"], "size": int(m["size"] or 0),
            "sha256": m["sha256"], "ready": bool(m["ready"]), "kind": m["kind"],
            "job_id": m["job_id"], "staged": bool(m["staged"]),
            "transfer_error": m["transfer_error"],
            **({"windows_only": True} if m["size"] > self.s.tts_max_file_bytes else {}),
            **({"duration_seconds": m["duration_seconds"]} if m["duration_seconds"] is not None else {}),
        }

    def _job_json(self, row, *, include_log: bool = False) -> dict:
        m = row._mapping
        params = {}
        try:
            params = json.loads(m["params_json"] or "{}")
        except (TypeError, ValueError):
            params = {}
        try:
            input_ids = json.loads(m["input_ids"] or "[]")
        except (TypeError, ValueError):
            input_ids = []
        error = m["error"] or m["transfer_error"] or m["register_error"]
        out = {
            "id": m["id"], "task_id": m["task_id"], "kind": m["kind"], "status": m["status"],
            "progress": m["progress"], "phase": m["phase"], "created_at": m["created_at"],
            "started_at": m["started_at"], "ended_at": m["ended_at"], "error": error,
            "params": params, "input_ids": input_ids, "cancel_requested": bool(m["cancel_requested"]),
            "register_name": m["register_name"], "registered_at": m["registered_at"],
            **({"disk_bytes": m["disk_bytes"]} if m["disk_bytes"] is not None else {}),
        }
        if include_log:
            out["log"] = m["log"] or ""
        return out

    def _task_status(self, files, jobs) -> str:
        statuses = [j["status"] for j in jobs]
        if any(s in ("preparing", "running", "uploading_result") for s in statuses):
            return "running"
        if any(s == "queued" for s in statuses):
            return "queued"
        if statuses:
            if any(s in ("failed", "interrupted") for s in statuses):
                return "failed"
            if all(s == "cancelled" for s in statuses):
                return "cancelled"
            if all(s in JOB_TERMINAL for s in statuses):
                return "done"
            return "queued"
        if files:
            return "ready" if all(f["ready"] for f in files) else "draft"
        return "draft"

    def _task_json(self, c, row, *, include_deleting: bool = False, include_log: bool = False) -> dict:
        m = row._mapping
        sql = "SELECT * FROM tts_files WHERE task_id=:t"
        if not include_deleting:
            sql += " AND delete_requested=0"
        sql += " ORDER BY created_at, rowid"
        files = [self._file_json(r) for r in c.execute(text(sql), {"t": m["id"]})]
        jobs = [self._job_json(r, include_log=include_log) for r in c.execute(
            text("SELECT * FROM tts_jobs WHERE task_id=:t ORDER BY created_at, rowid"), {"t": m["id"]})]
        return {
            "id": m["id"], "name": m["name"], "created_at": m["created_at"],
            "updated_at": m["updated_at"], "archived": bool(m["archived"]), "files": files, "jobs": jobs, "status": self._task_status(files, jobs),
        }

    def _job_by_id(self, c, job_id: str):
        row = c.execute(text("SELECT * FROM tts_jobs WHERE id=:j"), {"j": job_id}).first()
        if row is None:
            raise TtsError(404, "job_not_found", "作业不存在")
        return row

    def _file_by_id(self, c, file_id: str, *, allow_deleting: bool = False):
        row = c.execute(text("SELECT * FROM tts_files WHERE id=:f"), {"f": file_id}).first()
        if row is None or (not allow_deleting and row._mapping["delete_requested"]):
            raise TtsError(404, "file_not_found", "文件不存在")
        return row

    def _task_by_id(self, c, task_id: str, *, allow_deleting: bool = False):
        row = c.execute(text("SELECT * FROM tts_tasks WHERE id=:t"), {"t": task_id}).first()
        if row is None or (not allow_deleting and row._mapping["delete_requested"]):
            raise TtsError(404, "task_not_found", "任务不存在")
        return row

    def _touch_task(self, c, task_id: str, now: int) -> None:
        c.execute(text("UPDATE tts_tasks SET updated_at=:n WHERE id=:t"), {"n": now, "t": task_id})

    # ================= 浏览器侧 =================

    def state(self) -> dict:
        self._ensure_ready()
        now = self.now()
        with self.engine.begin() as c:
            self._expire_leases(c, now)
            used = int(c.execute(text("SELECT COALESCE(SUM(size),0) FROM tts_files WHERE staged=1")).scalar_one())
            worker = c.execute(text("SELECT * FROM tts_workers ORDER BY last_seen_at DESC LIMIT 1")).first()
            tasks = [self._task_json(c, r) for r in c.execute(
                text("SELECT * FROM tts_tasks WHERE delete_requested=0 ORDER BY updated_at DESC, rowid DESC"))]
            active_job = None
            online = False
            gpu, caps = None, dict(EMPTY_CAPABILITIES)
            if worker is not None:
                w = worker._mapping
                online = now - int(w["last_seen_at"]) <= self.s.tts_online_seconds
                try:
                    gpu = json.loads(w["gpu_json"]) if w["gpu_json"] else None
                except (TypeError, ValueError):
                    gpu = None
                try:
                    caps = json.loads(w["capabilities_json"]) if w["capabilities_json"] else dict(EMPTY_CAPABILITIES)
                except (TypeError, ValueError):
                    caps = dict(EMPTY_CAPABILITIES)
                if online:
                    a = c.execute(text(
                        "SELECT job_id FROM tts_actions WHERE boot_id=:b AND status='claimed'"
                        " AND type='job' AND job_id IS NOT NULL LIMIT 1"), {"b": w["boot_id"]}).first()
                    active_job = a._mapping["job_id"] if a is not None else None
            return {
                "worker": {"online": online, "active_job": active_job, "gpu": gpu, "capabilities": caps},
                "tasks": tasks,
                "staging": {"used": used, "limit": int(self.s.tts_staging_limit_bytes)},
            }

    def get_job(self, job_id: str) -> dict:
        self._ensure_ready()
        with self.engine.begin() as c:
            return self._job_json(self._job_by_id(c, job_id), include_log=True)

    # ================= 模型下载（服务端队列） =================

    def _catalog(self) -> dict:
        return load_catalog(self.s.tts_model_catalog_path)

    @staticmethod
    def _download_json(row) -> dict:
        m = row._mapping
        return {
            "id": m["id"], "kind": m["kind"], "catalog_key": m["catalog_key"],
            "label": m["label"], "status": m["status"],
            "downloaded_bytes": int(m["downloaded_bytes"] or 0),
            "total_bytes": None if m["total_bytes"] is None else int(m["total_bytes"]),
            "error": m["error"], "attempts": int(m["attempts"] or 0),
            "created_at": m["created_at"], "updated_at": m["updated_at"],
            "done_at": m["done_at"],
        }

    def _worker_download_state(self, c) -> tuple[bool, int | None]:
        row = c.execute(text(
            "SELECT capabilities_json, last_seen_at FROM tts_workers ORDER BY last_seen_at DESC LIMIT 1")).first()
        if row is None:
            return False, None
        try:
            caps = json.loads(row._mapping["capabilities_json"] or "{}")
        except (TypeError, ValueError):
            return False, None
        if not isinstance(caps, dict):
            return False, None
        version = caps.get("model_catalog_version")
        version = int(version) if type(version) is int else None
        online = self.now() - int(row._mapping["last_seen_at"]) <= self.s.tts_online_seconds
        return online and caps.get("model_downloads") is True, version

    def list_downloads(self) -> dict:
        self._ensure_ready()
        try:
            catalog = self._catalog()
        except CatalogError as exc:
            raise TtsError(503, "catalog_unavailable", str(exc)) from None
        now = self.now()
        with self.engine.begin() as c:
            self._expire_leases(c, now)
            rows = c.execute(text(
                "SELECT * FROM tts_downloads ORDER BY created_at DESC, rowid DESC LIMIT 500")).all()
            supported, version = self._worker_download_state(c)
            return {
                "supported": supported,
                "worker_catalog_version": version,
                "items": [self._download_json(row) for row in rows],
                "catalog": catalog_summary(catalog),
            }

    def create_download(self, kind: str, key: str) -> dict:
        self._ensure_ready()
        if kind not in ("separation", "pretrained"):
            raise TtsError(422, "invalid_kind", "下载类型不正确")
        if not isinstance(key, str) or not key or len(key) > 300:
            raise TtsError(422, "invalid_key", "下载目录编号不正确")
        try:
            catalog = self._catalog()
        except CatalogError as exc:
            raise TtsError(503, "catalog_unavailable", str(exc)) from None
        entry = catalog.get(key)
        if entry is None or entry["kind"] != kind:
            raise TtsError(404, "unknown_catalog_key", "模型下载目录里没有这一项")
        if not entry["supported"]:
            raise TtsError(422, "unsupported_model", entry.get("reason") or "当前流程暂不支持该模型")
        now = self.now()
        with self.engine.begin() as c:
            supported, _ = self._worker_download_state(c)
            if not supported:
                raise TtsError(409, "worker_unsupported",
                               "当前工作机版本不支持模型下载，请先升级工作机")
            row = c.execute(text("SELECT * FROM tts_downloads WHERE catalog_key=:k"),
                            {"k": key}).first()
            if row is None:
                c.execute(text(
                    "INSERT INTO tts_downloads(id,kind,catalog_key,label,status,downloaded_bytes,"
                    "total_bytes,attempts,created_at,updated_at)"
                    " VALUES(:i,:k,:c,:l,'queued',0,NULL,0,:n,:n)"),
                    {"i": new_id(), "k": kind, "c": key, "l": entry["label"], "n": now})
            else:
                m = row._mapping
                if m["status"] in DOWNLOAD_ACTIVE or m["status"] == "done":
                    return self._download_json(row)
                # 上次失败：显式重试，从 0 开始并重新排队。
                c.execute(text(
                    "UPDATE tts_downloads SET status='queued', downloaded_bytes=0, total_bytes=NULL,"
                    " error=NULL, attempts=0, action_id=NULL, worker_boot=NULL, lease_until=NULL,"
                    " done_at=NULL, updated_at=:n WHERE id=:i"), {"n": now, "i": m["id"]})
            self._enqueue_next_download(c, now)
            row = c.execute(text("SELECT * FROM tts_downloads WHERE catalog_key=:k"),
                            {"k": key}).first()
            return self._download_json(row)

    def _enqueue_next_download(self, c, now: int) -> str | None:
        active = c.execute(text(
            "SELECT 1 FROM tts_actions WHERE type='model_download'"
            " AND status IN ('pending','claimed') LIMIT 1")).first()
        if active is not None:
            return None
        row = c.execute(text(
            "SELECT * FROM tts_downloads WHERE status='queued'"
            " ORDER BY created_at, rowid LIMIT 1")).first()
        if row is None:
            return None
        m = row._mapping
        aid = self._enqueue(c, "model_download", name=m["catalog_key"], now=now)
        c.execute(text("UPDATE tts_downloads SET action_id=:a, updated_at=:n WHERE id=:i"),
                  {"a": aid, "n": now, "i": m["id"]})
        return aid

    def create_task(self, name: str) -> dict:
        self._ensure_ready()
        name = validate_task_name(name)
        tid, now = new_id(), self.now()
        with self.engine.begin() as c:
            c.execute(text("INSERT INTO tts_tasks(id,name,status,created_at,updated_at)"
                           " VALUES(:i,:n,'draft',:t,:t)"), {"i": tid, "n": name, "t": now})
            self._enqueue(c, "task", task_id=tid, now=now)
            row = self._task_by_id(c, tid, allow_deleting=True)
            return self._task_json(c, row)

    def stage_input(self, task_id: str, name: str, tmp_path: Path, size: int, sha256: str) -> dict:
        """把浏览器上传的临时文件收进服务端暂存；返回 File（ready=false，等工作机分发）。"""
        self._ensure_ready()
        task_id = validate_id(task_id, "任务编号")
        name = validate_name(name, "文件名")
        sha256 = validate_sha(sha256)
        tmp_path = Path(tmp_path)
        if not tmp_path.is_file():
            raise TtsError(400, "empty_upload", "上传内容为空")
        real_size = tmp_path.stat().st_size
        if real_size != int(size) or real_size > self.s.tts_max_file_bytes:
            tmp_path.unlink(missing_ok=True)
            raise TtsError(413, "file_too_large", "文件超过单个上限")
        fid, now = new_id(), self.now()
        dest = self._staging_path(task_id, fid)
        try:
            with self.engine.begin() as c:
                self._task_by_id(c, task_id)
                used = int(c.execute(text("SELECT COALESCE(SUM(size),0) FROM tts_files WHERE staged=1")).scalar_one())
                if used + real_size > self.s.tts_staging_limit_bytes:
                    raise TtsError(507, "staging_full", "服务器暂存空间不足，请先删除或确认已下载的文件")
                dest.parent.mkdir(parents=True, exist_ok=True)
                try:
                    os.replace(tmp_path, dest)
                except OSError:
                    raise TtsError(500, "storage_error", "服务端暂存写入失败") from None
                try:
                    c.execute(text(
                        "INSERT INTO tts_files(id,task_id,name,path,size,sha256,ready,kind,staged,created_at,updated_at)"
                        " VALUES(:i,:t,:n,:p,:s,:h,0,'input',1,:now,:now)"),
                        {"i": fid, "t": task_id, "n": name, "p": f"input/{fid}", "s": real_size,
                         "h": sha256, "now": now})
                    self._touch_task(c, task_id, now)
                    self._enqueue(c, "upload", task_id=task_id, file_id=fid, now=now)
                except Exception:
                    dest.unlink(missing_ok=True)
                    raise
                return self._file_json(self._file_by_id(c, fid))
        except Exception:
            Path(tmp_path).unlink(missing_ok=True)
            raise

    def create_job(self, task_id: str, kind: str, input_ids, params) -> dict:
        self._ensure_ready()
        task_id = validate_id(task_id, "任务编号")
        if kind not in _PARAM_MODELS:
            raise TtsError(422, "invalid_kind", "不支持的作业类型")
        norm = validate_params(kind, params)
        if not isinstance(input_ids, list) or not input_ids or len(input_ids) > 16:
            raise TtsError(422, "invalid_inputs", "请选择 1–16 个输入文件")
        ids = []
        for raw in input_ids:
            fid = validate_id(raw, "输入文件编号")
            if fid in ids:
                raise TtsError(422, "invalid_inputs", "输入文件重复")
            ids.append(fid)
        jid, now = new_id(), self.now()
        with self.engine.begin() as c:
            self._task_by_id(c, task_id)
            for fid in ids:
                f = self._file_by_id(c, fid)
                m = f._mapping
                if m["task_id"] != task_id or m["kind"] != "input":
                    raise TtsError(409, "invalid_inputs", "输入文件不属于该任务")
                if not m["ready"]:
                    raise TtsError(409, "input_not_ready", "输入文件尚未同步到 Windows 工作机")
            c.execute(text(
                "INSERT INTO tts_jobs(id,task_id,kind,status,created_at,params_json,input_ids,updated_at)"
                " VALUES(:i,:t,:k,'queued',:now,:p,:ids,:now)"),
                {"i": jid, "t": task_id, "k": kind, "p": json.dumps(norm, ensure_ascii=False, sort_keys=True),
                 "ids": json.dumps(ids), "now": now})
            self._enqueue(c, "job", task_id=task_id, job_id=jid, now=now)
            self._touch_task(c, task_id, now)
            return self._job_json(self._job_by_id(c, jid))

    def cancel_job(self, job_id: str) -> dict:
        self._ensure_ready()
        job_id = validate_id(job_id, "作业编号")
        now = self.now()
        with self.engine.begin() as c:
            job = self._job_by_id(c, job_id)
            m = job._mapping
            if m["status"] in JOB_TERMINAL:
                return self._job_json(job)
            self._cancel_job_inline(c, job_id, now)
            after = self._job_by_id(c, job_id)._mapping
            if after["status"] == "cancelled":
                self._sync_run_after_job(c, job_id, "cancelled", now)
            self._touch_task(c, m["task_id"], now)
            return self._job_json(self._job_by_id(c, job_id))

    def register_model(self, job_id: str, name: str) -> dict:
        self._ensure_ready()
        job_id = validate_id(job_id, "作业编号")
        name = validate_name(name, "模型名")
        now = self.now()
        with self.engine.begin() as c:
            job = self._job_by_id(c, job_id)
            m = job._mapping
            if m["kind"] != "train":
                raise TtsError(409, "not_train_job", "只有训练作业可以登记模型")
            if m["status"] != "succeeded":
                raise TtsError(409, "job_not_succeeded", "训练尚未成功完成")
            if m["registered_at"] is not None:
                raise TtsError(409, "already_registered", "该模型已经登记过")
            existing = c.execute(text(
                "SELECT id,status FROM tts_actions WHERE job_id=:j AND type='register'"
                " AND status IN ('pending','claimed') LIMIT 1"), {"j": job_id}).first()
            if existing is not None:
                return {"queued": True, "job_id": job_id, "action_id": existing._mapping["id"]}
            c.execute(text("UPDATE tts_jobs SET register_name=:n, register_error=NULL, updated_at=:t WHERE id=:j"),
                      {"n": name, "t": now, "j": job_id})
            aid = self._enqueue(c, "register", task_id=m["task_id"], job_id=job_id, name=name, now=now)
            return {"queued": True, "job_id": job_id, "action_id": aid}

    def restore_file(self, file_id: str) -> dict:
        self._ensure_ready()
        file_id = validate_id(file_id, "文件编号")
        now = self.now()
        with self.engine.begin() as c:
            row = self._file_by_id(c, file_id)
            m = row._mapping
            if not m["ready"] and not (m["kind"] == "input" and m["staged"]):
                raise TtsError(409, "file_not_ready", "文件尚未在 Windows 校验完成")
            action = "restore" if m["ready"] else "upload"
            if m["size"] > self.s.tts_max_file_bytes:
                raise TtsError(413, "transfer_limit", "文件已保存在 Windows，大小超过服务器暂存上限")
            if m["ready"] and m["staged"]:
                return {"queued": False, "file": self._file_json(row)}
            existing = c.execute(text(
                "SELECT id FROM tts_actions WHERE file_id=:f AND type=:a"
                " AND status IN ('pending','claimed') LIMIT 1"), {"f": file_id, "a": action}).first()
            if existing is not None:
                return {"queued": True, "file": self._file_json(row), "action_id": existing._mapping["id"]}
            aid = self._enqueue(c, action, task_id=m["task_id"], file_id=file_id, now=now)
            return {"queued": True, "file": self._file_json(row), "action_id": aid}

    def download_path(self, file_id: str) -> tuple[Path, dict]:
        self._ensure_ready()
        file_id = validate_id(file_id, "文件编号")
        with self.engine.begin() as c:
            row = self._file_by_id(c, file_id)
            m = row._mapping
            if not m["ready"]:
                raise TtsError(409, "file_not_ready", "文件尚未在 Windows 校验完成")
            if not m["staged"]:
                raise TtsError(409, "file_not_staged", "文件尚未同步到服务器")
            path = self._staging_path(m["task_id"], file_id)
            if not path.is_file():
                c.execute(text("UPDATE tts_files SET staged=0, updated_at=:n WHERE id=:f"),
                          {"n": self.now(), "f": file_id})
                raise TtsError(409, "file_not_staged", "文件尚未同步到服务器")
            return path, self._file_json(row)

    def ack_file(self, file_id: str, size: int, sha256: str) -> dict:
        self._ensure_ready()
        file_id = validate_id(file_id, "文件编号")
        sha256 = validate_sha(sha256)
        if not isinstance(size, int) or size < 0:
            raise TtsError(422, "invalid_size", "文件大小不合法")
        now = self.now()
        with self.engine.begin() as c:
            row = self._file_by_id(c, file_id, allow_deleting=True)
            m = row._mapping
            if not m["ready"]:
                raise TtsError(409, "file_not_ready", "文件尚未在 Windows 校验完成")
            if int(m["size"] or 0) != size or (m["sha256"] or "") != sha256:
                raise TtsError(409, "hash_mismatch", "文件校验不一致，未删除服务器副本")
            if not m["staged"]:
                return self._file_json(row)
            path = self._staging_path(m["task_id"], file_id)
            path.unlink(missing_ok=True)
            c.execute(text("UPDATE tts_files SET staged=0, transfer_error=NULL, updated_at=:n WHERE id=:f"),
                      {"n": now, "f": file_id})
            return self._file_json(self._file_by_id(c, file_id, allow_deleting=True))

    def delete_task(self, task_id: str) -> dict:
        self._ensure_ready()
        task_id = validate_id(task_id, "任务编号")
        now = self.now()
        with self.engine.begin() as c:
            task = self._task_by_id(c, task_id, allow_deleting=True)
            m = task._mapping
            if m["delete_requested"]:
                return {"queued": True, "task_id": task_id}
            busy = c.execute(text(
                "SELECT 1 FROM tts_jobs WHERE task_id=:t AND status IN"
                " ('queued','preparing','running','uploading_result') LIMIT 1"), {"t": task_id}).first()
            if busy is not None:
                raise TtsError(409, "task_busy", "还有排队或运行中的作业，不能删除")
            c.execute(text("UPDATE tts_tasks SET delete_requested=1, error=NULL, updated_at=:n WHERE id=:t"),
                      {"n": now, "t": task_id})
            # 尚未被领取的分发/恢复/登记动作直接取消；已领取的让工作机自己收尾
            c.execute(text("UPDATE tts_actions SET status='cancelled', done_at=:n, updated_at=:n, error='任务已删除'"
                           " WHERE task_id=:t AND status='pending' AND type!='delete_task'"),
                      {"n": now, "t": task_id})
            self._enqueue(c, "delete_task", task_id=task_id, now=now)
            return {"queued": True, "task_id": task_id}

    def delete_file(self, file_id: str) -> dict:
        self._ensure_ready()
        file_id = validate_id(file_id, "文件编号")
        now = self.now()
        with self.engine.begin() as c:
            row = self._file_by_id(c, file_id, allow_deleting=True)
            m = row._mapping
            if m["delete_requested"]:
                return {"queued": True, "file_id": file_id}
            busy = c.execute(text(
                "SELECT 1 FROM tts_jobs WHERE status IN ('queued','preparing','running','uploading_result')"
                " AND (id=:j OR input_ids LIKE :like) LIMIT 1"),
                {"j": m["job_id"] or "", "like": f'%"{file_id}"%'}).first()
            if busy is not None:
                raise TtsError(409, "file_busy", "文件正被排队或运行中的作业使用，不能删除")
            # 还没被工作机取走的输入文件：Windows 端没有副本，直接删服务端暂存
            active_upload = c.execute(text(
                "SELECT 1 FROM tts_actions WHERE file_id=:f AND type='upload' AND status='claimed'"
            ), {"f": file_id}).first()
            if m["kind"] == "input" and not m["ready"] and not active_upload:
                path = self._staging_path(m["task_id"], file_id)
                path.unlink(missing_ok=True)
                c.execute(text("DELETE FROM tts_files WHERE id=:f"), {"f": file_id})
                c.execute(text("DELETE FROM tts_actions WHERE file_id=:f AND status IN ('pending','claimed')"),
                          {"f": file_id})
                self._touch_task(c, m["task_id"], now)
                return {"deleted": True, "file_id": file_id}
            c.execute(text("UPDATE tts_files SET delete_requested=1, transfer_error=NULL, updated_at=:n WHERE id=:f"),
                      {"n": now, "f": file_id})
            c.execute(text("UPDATE tts_actions SET status='cancelled', done_at=:n, updated_at=:n, error='文件已删除'"
                           " WHERE file_id=:f AND status='pending' AND type!='delete_file'"),
                      {"n": now, "f": file_id})
            self._enqueue(c, "delete_file", task_id=m["task_id"], file_id=file_id, now=now)
            return {"queued": True, "file_id": file_id}

    # ================= 目标流水线 =================

    def _capabilities(self, c) -> dict:
        row = c.execute(text(
            "SELECT capabilities_json FROM tts_workers ORDER BY last_seen_at DESC LIMIT 1")).first()
        if row is None:
            return dict(EMPTY_CAPABILITIES)
        try:
            caps = json.loads(row._mapping["capabilities_json"] or "{}")
        except (TypeError, ValueError):
            return dict(EMPTY_CAPABILITIES)
        out = dict(EMPTY_CAPABILITIES)
        out.update({k: v for k, v in caps.items() if isinstance(v, list)})
        return out

    def _run_by_id(self, c, run_id: str):
        row = c.execute(text("SELECT * FROM tts_runs WHERE id=:r"), {"r": run_id}).first()
        if row is None:
            raise TtsError(404, "run_not_found", "流水线运行不存在")
        return row

    def _steps(self, c, run_id: str):
        return c.execute(text("SELECT * FROM tts_steps WHERE run_id=:r ORDER BY position, rowid"),
                         {"r": run_id}).all()

    def _step_by_id(self, c, run_id: str, step_id: str):
        step_id = validate_id(step_id, "步骤编号")
        row = c.execute(text("SELECT * FROM tts_steps WHERE id=:s AND run_id=:r"),
                        {"s": step_id, "r": run_id}).first()
        if row is None:
            raise TtsError(404, "step_not_found", "流水线步骤不存在")
        return row

    @staticmethod
    def _loads(value, fallback):
        try:
            parsed = json.loads(value or "")
        except (TypeError, ValueError):
            return fallback
        return parsed if isinstance(parsed, type(fallback)) else fallback

    def _step_json(self, row) -> dict:
        m = row._mapping
        out = {
            "id": m["id"], "kind": m["kind"], "status": m["status"],
            "params": self._loads(m["params_json"], {}),
            "input_ids": self._loads(m["input_ids"], []),
            "output_ids": self._loads(m["output_ids"], []),
            "job_id": m["job_id"], "error": m["error"],
        }
        if m["decision"]:
            out["decision"] = m["decision"]
        return out

    def _run_json(self, c, row) -> dict:
        m = row._mapping
        trained = None
        if m["target"] in TRAIN_TARGETS:
            trained = c.execute(text("SELECT j.disk_bytes FROM tts_steps s JOIN tts_jobs j ON j.id=s.job_id"
                                     " WHERE s.run_id=:r AND s.kind='train'"), {"r": m["id"]}).first()
        return {
            "id": m["id"], "task_id": m["task_id"], "target": m["target"],
            "preset": m["preset"], "status": m["status"],
            "gate_enabled": bool(m["gate_enabled"]),
            "input_ids": self._loads(m["input_ids"], []),
            **({"cover_input_id": self._loads(m["params_json"], {}).get("_cover_input_id")}
               if m["target"] == "train_cover" else {}),
            "steps": [self._step_json(step) for step in self._steps(c, m["id"])],
            **({"checkpoints": self._training_checkpoints(c, m["id"]),
                "training_disk_bytes": trained[0] if trained is not None else None}
               if m["target"] in TRAIN_TARGETS else {}),
            "error": m["error"],
            "version": int(m["version"] or 0),
            "created_at": m["created_at"], "updated_at": m["updated_at"],
        }

    # ----- Run 快照（工作机 runs/<uuid>.json） -----

    def _run_snapshot(self, c, row) -> dict:
        """把 Run/Step/决策序列化成工作机可落盘的快照；路径字段一个都不带。"""
        m = row._mapping
        steps = []
        for step in self._steps(c, m["id"]):
            sm = step._mapping
            steps.append({
                "id": sm["id"], "kind": sm["kind"], "position": int(sm["position"]),
                "status": sm["status"],
                "params": self._loads(sm["params_json"], {}),
                "input_ids": self._loads(sm["input_ids"], []),
                "output_ids": self._loads(sm["output_ids"], []),
                "job_id": sm["job_id"], "error": sm["error"],
                "decision": sm["decision"],
                "created_at": sm["created_at"], "updated_at": sm["updated_at"],
            })
        return {
            "schema": SNAPSHOT_SCHEMA,
            "version": int(m["version"] or 0),
            "run": {
                "id": m["id"], "task_id": m["task_id"], "target": m["target"],
                "preset": m["preset"], "status": m["status"],
                "gate_enabled": bool(m["gate_enabled"]),
                "input_ids": self._loads(m["input_ids"], []),
                "params": self._loads(m["params_json"], {}),
                "error": m["error"],
                "created_at": m["created_at"], "updated_at": m["updated_at"],
                "steps": steps,
            },
        }

    def _poll_payload(self, c, action) -> dict:
        out = {"action": action}
        runs = self._pending_run_snapshots(c)
        if runs:
            out["runs"] = runs
        return out

    def _pending_run_snapshots(self, c) -> list[dict]:
        rows = c.execute(text(
            "SELECT * FROM tts_runs WHERE version>snapshot_ack"
            " ORDER BY updated_at DESC, rowid DESC LIMIT :n"), {"n": SNAPSHOT_BATCH}).all()
        return [self._run_snapshot(c, row) for row in rows]

    def _ack_run_snapshots(self, c, acks, now: int) -> int:
        """工作机落盘后回报版本；只推进 ack，绝不回退或改动 Run 状态。"""
        if not isinstance(acks, list):
            return 0
        done = 0
        for item in acks[:200]:
            if not isinstance(item, dict):
                continue
            try:
                run_id = validate_id(item.get("run_id"), "运行编号")
            except TtsError:
                continue
            version = item.get("version")
            if isinstance(version, bool) or not isinstance(version, int) or version < 0:
                continue
            row = c.execute(text("SELECT version, snapshot_ack FROM tts_runs WHERE id=:r"),
                            {"r": run_id}).first()
            if row is None:
                continue
            current = int(row._mapping["version"] or 0)
            ack = int(row._mapping["snapshot_ack"] or 0)
            target = min(version, current)
            if target > ack:
                c.execute(text("UPDATE tts_runs SET snapshot_ack=:v WHERE id=:r"),
                          {"v": target, "r": run_id})
                done += 1
        return done

    @staticmethod
    def _snapshot_ids(value, field: str, limit: int) -> list[str]:
        if value is None:
            return []
        if not isinstance(value, list) or len(value) > limit:
            raise TtsError(422, "invalid_snapshot", "快照里的文件编号列表不合法")
        return [validate_id(item, field) for item in value]

    def _normalize_run_snapshot(self, task_id: str, raw) -> dict:
        """校验工作机清单里的 Run 快照；未知结构/越界一律拒绝，由调用方计入跳过。"""
        if not isinstance(raw, dict):
            raise TtsError(422, "invalid_snapshot", "Run 快照格式不正确")
        if raw.get("schema") != SNAPSHOT_SCHEMA:
            raise TtsError(422, "invalid_snapshot", "不支持的 Run 快照版本")
        run = raw.get("run")
        if not isinstance(run, dict):
            raise TtsError(422, "invalid_snapshot", "Run 快照缺少运行信息")
        run_id = validate_id(run.get("id"), "运行编号")
        if validate_id(run.get("task_id"), "任务编号") != task_id:
            raise TtsError(422, "invalid_snapshot", "Run 快照不属于该项目")
        version = raw.get("version", run.get("version"))
        if isinstance(version, bool) or not isinstance(version, int) or not 0 <= version <= 2_000_000_000:
            raise TtsError(422, "invalid_snapshot", "Run 快照版本不合法")
        target = run.get("target")
        if target not in PIPELINE_TARGETS:
            raise TtsError(422, "invalid_snapshot", "Run 快照目标不合法")
        preset = run.get("preset") or "standard"
        if preset not in PRESETS:
            raise TtsError(422, "invalid_snapshot", "Run 快照预设不合法")
        status = run.get("status")
        if status not in RUN_STATUSES:
            raise TtsError(422, "invalid_snapshot", "Run 快照状态不合法")
        gate = run.get("gate_enabled", True)
        if not isinstance(gate, bool):
            raise TtsError(422, "invalid_snapshot", "Run 快照关卡开关不合法")
        inputs = self._snapshot_ids(run.get("input_ids"), "输入文件编号", 16)
        if not inputs or (target == "cover" and len(inputs) != 1):
            raise TtsError(422, "invalid_snapshot", "Run 快照必须只有一个输入")
        params = run.get("params") or {}
        if not isinstance(params, dict):
            raise TtsError(422, "invalid_snapshot", "Run 快照参数格式不正确")
        created = run.get("created_at")
        updated = run.get("updated_at")
        if not isinstance(created, int) or isinstance(created, bool):
            created = self.now()
        if not isinstance(updated, int) or isinstance(updated, bool):
            updated = created
        raw_steps = run.get("steps")
        if not isinstance(raw_steps, list) or not 1 <= len(raw_steps) <= SNAPSHOT_MAX_STEPS:
            raise TtsError(422, "invalid_snapshot", "Run 快照步骤数量不合法")
        steps, positions, step_ids = [], set(), set()
        for item in raw_steps:
            if not isinstance(item, dict):
                raise TtsError(422, "invalid_snapshot", "Run 快照步骤格式不正确")
            step_id = validate_id(item.get("id"), "步骤编号")
            kind = item.get("kind")
            if kind not in PIPELINE_KINDS:
                raise TtsError(422, "invalid_snapshot", "Run 快照步骤类型不合法")
            position = item.get("position")
            if (isinstance(position, bool) or not isinstance(position, int)
                    or not 0 <= position < SNAPSHOT_MAX_STEPS):
                raise TtsError(422, "invalid_snapshot", "Run 快照步骤顺序不合法")
            if step_id in step_ids or position in positions:
                raise TtsError(422, "invalid_snapshot", "Run 快照步骤重复")
            step_status = item.get("status")
            if step_status not in STEP_STATUSES:
                raise TtsError(422, "invalid_snapshot", "Run 快照步骤状态不合法")
            step_params = item.get("params") or {}
            if not isinstance(step_params, dict):
                raise TtsError(422, "invalid_snapshot", "Run 快照步骤参数格式不正确")
            job_id = item.get("job_id")
            if job_id is not None:
                job_id = validate_id(job_id, "作业编号")
            decision = item.get("decision")
            if decision is not None:
                decision = clean_text(decision, 16, fallback="") or None
            step_created = item.get("created_at")
            step_updated = item.get("updated_at")
            if not isinstance(step_created, int) or isinstance(step_created, bool):
                step_created = created
            if not isinstance(step_updated, int) or isinstance(step_updated, bool):
                step_updated = step_created
            steps.append({
                "id": step_id, "kind": kind, "position": position, "status": step_status,
                "params": step_params,
                "input_ids": self._snapshot_ids(item.get("input_ids"), "输入文件编号", SNAPSHOT_MAX_FILES),
                "output_ids": self._snapshot_ids(item.get("output_ids"), "产物编号", SNAPSHOT_MAX_FILES),
                "job_id": job_id, "error": clean_text(item.get("error"), 2000, fallback="") or None,
                "decision": decision, "created_at": step_created, "updated_at": step_updated,
            })
            step_ids.add(step_id)
            positions.add(position)
        snapshot = {
            "schema": SNAPSHOT_SCHEMA, "version": version,
            "run": {
                "id": run_id, "task_id": task_id, "target": target, "preset": preset,
                "status": status, "gate_enabled": gate, "input_ids": inputs,
                "params": params, "error": clean_text(run.get("error"), 2000, fallback="") or None,
                "created_at": created, "updated_at": updated, "steps": steps,
            },
        }
        if len(json.dumps(snapshot, ensure_ascii=False).encode("utf-8")) > 512 * 1024:
            raise TtsError(422, "invalid_snapshot", "Run 快照过大")
        return snapshot

    def _recover_run(self, c, task_id: str, raw, now: int) -> bool:
        """DB 丢失后从 Run 快照重建；服务器已有的 Run 保持原状，活动 Run 标中断。"""
        snap = self._normalize_run_snapshot(task_id, raw)
        run = snap["run"]
        existing = c.execute(text("SELECT * FROM tts_runs WHERE id=:r"), {"r": run["id"]}).first()
        if existing is not None:
            current = int(existing._mapping["version"] or 0)
            ack = int(existing._mapping["snapshot_ack"] or 0)
            target = min(snap["version"], current)
            if target > ack:
                c.execute(text("UPDATE tts_runs SET snapshot_ack=:v WHERE id=:r"),
                          {"v": target, "r": run["id"]})
            return False
        status = run["status"]
        steps = run["steps"]
        recovered = status in RUN_ACTIVE or any(s["status"] in ("queued", "running") for s in steps)
        version = snap["version"]
        updated_at = run["updated_at"]
        if recovered:
            # 快照只证明当时的队列位置，不代替执行；标记中断并要求用户重试/重新发起。
            status = "interrupted"
            version += 1
            updated_at = now
            for step in steps:
                if step["status"] in ("queued", "running"):
                    step["status"] = "interrupted"
                    step["updated_at"] = now
                    step["error"] = step["error"] or "服务器数据库恢复，步骤已中断，可重试"
        c.execute(text(
            "INSERT INTO tts_runs(id,task_id,target,preset,status,gate_enabled,input_ids,"
            "params_json,error,version,snapshot_ack,created_at,updated_at)"
            " VALUES(:i,:t,:g,:p,:s,:e,:ins,:pa,:err,:v,:ack,:c,:u)"),
            {"i": run["id"], "t": task_id, "g": run["target"], "p": run["preset"],
             "s": status, "e": 1 if run["gate_enabled"] else 0,
             "ins": json.dumps(run["input_ids"]),
             "pa": json.dumps(run["params"], ensure_ascii=False, sort_keys=True),
             "err": run["error"], "v": version, "ack": snap["version"],
             "c": run["created_at"], "u": updated_at})
        for step in steps:
            c.execute(text(
                "INSERT INTO tts_steps(id,run_id,kind,position,status,params_json,input_ids,"
                "output_ids,job_id,error,decision,created_at,updated_at)"
                " VALUES(:i,:r,:k,:o,:s,:p,:ins,:outs,:j,:e,:d,:c,:u)"),
                {"i": step["id"], "r": run["id"], "k": step["kind"], "o": step["position"],
                 "s": step["status"],
                 "p": json.dumps(step["params"], ensure_ascii=False, sort_keys=True),
                 "ins": json.dumps(step["input_ids"]), "outs": json.dumps(step["output_ids"]),
                 "j": step["job_id"], "e": step["error"], "d": step["decision"],
                 "c": step["created_at"], "u": step["updated_at"]})
        return True

    def pipeline(self) -> dict:
        self._ensure_ready()
        now = self.now()
        with self.engine.begin() as c:
            self._expire_leases(c, now)
            caps = self._capabilities(c)
            runs = [self._run_json(c, r) for r in c.execute(text(
                "SELECT * FROM tts_runs ORDER BY created_at DESC, rowid DESC LIMIT 200"))]
            archived = [r._mapping["id"] for r in c.execute(text(
                "SELECT id FROM tts_tasks WHERE archived=1 ORDER BY updated_at DESC, rowid DESC"))]
            return {"runs": runs, "archived": archived,
                    "schema": {**training.train_pipeline_schema(caps), **pipeline_schema(caps)},
                    "presets": pipeline_presets()}

    def get_run(self, run_id: str) -> dict:
        self._ensure_ready()
        run_id = validate_id(run_id, "运行编号")
        now = self.now()
        with self.engine.begin() as c:
            self._expire_leases(c, now)
            return self._run_json(c, self._run_by_id(c, run_id))

    def _pipeline_source(self, c, task_id: str, file_id: str):
        row = self._file_by_id(c, file_id)
        f = row._mapping
        if f["task_id"] != task_id or f["kind"] not in ("input", "output"):
            raise TtsError(409, "invalid_inputs", "输入文件不属于该项目")
        if not f["ready"]:
            raise TtsError(409, "input_not_ready", "输入文件尚未同步到 Windows 工作机")
        if Path(f["name"]).suffix.lower() not in _AUDIO_SUFFIXES | {".mp4"}:
            raise TtsError(422, "invalid_inputs", "请选择音频或带音轨的 MP4")
        try:
            path = safe_rel_path(f["path"], job_id=f["job_id"])
        except TtsError as exc:
            raise TtsError(409, "invalid_inputs", "文件路径不属于该项目的素材或产物目录") from exc
        if (f["kind"] == "input" and not path.startswith("input/")) or (
            f["kind"] == "output" and (not f["job_id"] or not path.startswith("jobs/"))
        ):
            raise TtsError(409, "invalid_inputs", "文件路径不属于该项目的素材或产物目录")
        return row

    def create_run(self, task_id: str, body: dict) -> dict:
        self._ensure_ready()
        task_id = validate_id(task_id, "任务编号")
        if not isinstance(body, dict):
            raise TtsError(422, "invalid_body", "提交内容格式不正确")
        target = body.get("target")
        if target in TRAIN_TARGETS:
            return self._create_training_run(task_id, body)
        if target in ("vocals", "custom"):
            return self._create_processing_run(task_id, body)
        if target != "cover":
            raise TtsError(422, "invalid_target", "当前不支持这个流水线目标")
        preset = body.get("preset") or "standard"
        if preset not in PRESETS:
            raise TtsError(422, "invalid_preset", "预设不存在")
        gate = body.get("gate_enabled", True)
        if not isinstance(gate, bool):
            raise TtsError(422, "invalid_gate", "关卡开关必须是布尔值")
        raw_skip = body.get("skip_steps") or []
        if not isinstance(raw_skip, list):
            raise TtsError(422, "invalid_skip", "跳过步骤格式不正确")
        skip_steps = set()
        for item in raw_skip:
            if not isinstance(item, str) or item not in SKIPPABLE_KINDS:
                raise TtsError(422, "invalid_skip", "只能跳过去和声、去混响或试听关卡")
            skip_steps.add(item)
        raw_params = body.get("params") or {}
        if not isinstance(raw_params, dict) or set(raw_params) - set(COVER_STEPS):
            raise TtsError(422, "invalid_params", "包含不支持的步骤参数")
        input_ids = body.get("input_ids")
        if not isinstance(input_ids, list) or len(input_ids) != 1:
            raise TtsError(422, "invalid_inputs", "翻唱一次只能选择一个就绪歌曲")
        input_id = validate_id(input_ids[0], "输入文件编号")

        now, run_id = self.now(), new_id()
        with self.engine.begin() as c:
            self._task_by_id(c, task_id)
            busy = c.execute(text(
                "SELECT 1 FROM tts_runs WHERE task_id=:t AND status IN"
                " ('queued','running','paused','waiting_user') LIMIT 1"), {"t": task_id}).first()
            if busy is not None:
                raise TtsError(409, "run_active", "该项目已有未结束的运行，请先取消或等待完成")
            self._pipeline_source(c, task_id, input_id)

            if any(not isinstance(value, dict) for value in raw_params.values()):
                raise TtsError(422, "invalid_params", "步骤参数格式不正确")
            caps = self._capabilities(c)
            params_by_kind = self._cover_params(caps, preset, raw_params, skip_steps, gate)

            c.execute(text(
                "INSERT INTO tts_runs(id,task_id,target,preset,status,gate_enabled,input_ids,"
                "params_json,created_at,updated_at) VALUES(:i,:t,:g,:p,'queued',:e,:ins,:pa,:n,:n)"),
                {"i": run_id, "t": task_id, "g": target, "p": preset, "e": 1 if gate else 0,
                 "ins": json.dumps([input_id]), "pa": json.dumps(params_by_kind, ensure_ascii=False,
                                                                 sort_keys=True), "n": now})
            plans = [
                ("separate_vocals", "pending", None),
                ("remove_backing", "skipped" if "remove_backing" in skip_steps else "pending",
                 "skip" if "remove_backing" in skip_steps else None),
                ("remove_reverb", "skipped" if "remove_reverb" in skip_steps else "pending",
                 "skip" if "remove_reverb" in skip_steps else None),
            ]
            if not gate:
                plans.append(("preview_clip", "skipped", "auto"))
            elif "preview_clip" in skip_steps:
                plans.append(("preview_clip", "skipped", "skip"))
            else:
                plans.append(("preview_clip", "pending", None))
            plans += [("convert", "pending", None), ("mix", "pending", None)]
            for position, (kind, status, decision) in enumerate(plans):
                c.execute(text(
                    "INSERT INTO tts_steps(id,run_id,kind,position,status,params_json,"
                    "created_at,updated_at,decision) VALUES(:i,:r,:k,:o,:s,:p,:n,:n,:d)"),
                    {"i": new_id(), "r": run_id, "k": kind, "o": position, "s": status,
                     "p": json.dumps(params_by_kind[kind], ensure_ascii=False, sort_keys=True),
                     "n": now, "d": decision})
            self._advance(c, run_id, now)
            self._touch_task(c, task_id, now)
            return self._run_json(c, self._run_by_id(c, run_id))

    @staticmethod
    def _cover_params(caps, preset, raw_params, skip_steps, gate, *, trained_model: bool = False):
        inactive = set(skip_steps & {"remove_backing", "remove_reverb"})
        if not gate or "preview_clip" in skip_steps:
            inactive.add("preview_clip")
        preset_params = _PRESET_DEFINITIONS[preset]["params"]
        convert_seed = {**preset_params.get("convert", {}), **raw_params.get("convert", {})}
        if trained_model:
            if convert_seed.get("model") not in (None, "") or raw_params.get("preview_clip", {}).get("model") not in (None, ""):
                raise TtsError(422, "invalid_model", "训练并翻唱会自动使用本次训练的模型")
            convert_seed["model"] = ""
        convert = normalize_pipeline_params("convert", convert_seed, caps, strict=not trained_model)
        preview_seed = {**{k: convert[k] for k in _VOICE_KEYS},
                        **preset_params.get("preview_clip", {}),
                        **raw_params.get("preview_clip", {})}
        preview = normalize_pipeline_params("preview_clip", preview_seed, caps,
                                            strict=not trained_model and "preview_clip" not in inactive)
        mix_seed = {**preset_params.get("mix", {}), **raw_params.get("mix", {})}
        return {
            "separate_vocals": normalize_pipeline_params(
                "separate_vocals", raw_params.get("separate_vocals", {}), caps),
            "remove_backing": normalize_pipeline_params(
                "remove_backing", raw_params.get("remove_backing", {}), caps,
                strict="remove_backing" not in inactive),
            "remove_reverb": normalize_pipeline_params(
                "remove_reverb", raw_params.get("remove_reverb", {}), caps,
                strict="remove_reverb" not in inactive),
            "preview_clip": preview,
            "convert": convert,
            "mix": normalize_pipeline_params("mix", mix_seed, caps),
        }

    def _create_processing_run(self, task_id: str, body: dict) -> dict:
        target = body["target"]
        preset = body.get("preset") or "standard"
        if preset not in PRESETS:
            raise TtsError(422, "invalid_preset", "预设不存在")
        ids = body.get("input_ids")
        if not isinstance(ids, list) or len(ids) != 1:
            raise TtsError(422, "invalid_inputs", "请选择一个已就绪的素材")
        fid = validate_id(ids[0], "输入文件编号")
        selected = body.get("steps")
        order = VOCAL_STEPS if target == "vocals" else CUSTOM_STEPS
        if (not isinstance(selected, list) or not selected or len(selected) > len(order)
                or any(not isinstance(kind, str) or kind not in order for kind in selected)
                or len(set(selected)) != len(selected)):
            raise TtsError(422, "invalid_steps", "所选步骤不符合当前目标")
        if "mix" in selected and not {"separate_vocals", "convert"} <= set(selected):
            raise TtsError(422, "invalid_steps", "混音需要先分离伴奏并转换人声")
        raw = body.get("params") or {}
        if not isinstance(raw, dict) or set(raw) - set(order):
            raise TtsError(422, "invalid_params", "包含不支持的步骤参数")
        run_id, now = new_id(), self.now()
        with self.engine.begin() as c:
            self._task_by_id(c, task_id)
            if c.execute(text("SELECT 1 FROM tts_runs WHERE task_id=:t AND status IN"
                              " ('queued','running','paused','waiting_user') LIMIT 1"), {"t": task_id}).first():
                raise TtsError(409, "run_active", "该项目已有未结束的运行")
            self._pipeline_source(c, task_id, fid)
            caps = self._capabilities(c)
            settings = {}
            for kind in order:
                if kind not in selected:
                    continue
                seed = raw.get(kind, {})
                if not isinstance(seed, dict):
                    raise TtsError(422, "invalid_params", "步骤参数格式不正确")
                defaults = _PRESET_DEFINITIONS[preset]["params"].get(kind, {})
                settings[kind] = normalize_pipeline_params(kind, {**defaults, **seed}, caps)
            c.execute(text(
                "INSERT INTO tts_runs(id,task_id,target,preset,status,gate_enabled,input_ids,"
                "params_json,created_at,updated_at) VALUES(:i,:t,:g,:p,'queued',0,:ins,:pa,:n,:n)"),
                {"i": run_id, "t": task_id, "g": target, "p": preset,
                 "ins": json.dumps([fid]), "pa": json.dumps(settings, ensure_ascii=False), "n": now})
            for position, (kind, params) in enumerate(settings.items()):
                c.execute(text(
                    "INSERT INTO tts_steps(id,run_id,kind,position,status,params_json,created_at,updated_at)"
                    " VALUES(:i,:r,:k,:o,'pending',:p,:n,:n)"),
                    {"i": new_id(), "r": run_id, "k": kind, "o": position,
                     "p": json.dumps(params, ensure_ascii=False, sort_keys=True), "n": now})
            self._advance(c, run_id, now)
            self._touch_task(c, task_id, now)
            return self._run_json(c, self._run_by_id(c, run_id))

    def _training_params(self, kind: str, value, caps, *, strict: bool = True) -> dict:
        if kind in ("separate_vocals", "remove_backing", "remove_reverb"):
            return normalize_pipeline_params(kind, value, caps, strict=strict)
        if kind == "register_checkpoint":
            if value:
                raise TtsError(422, "invalid_params", "登记参数由训练选择生成")
            return {}
        try:
            normalized = training.normalize_train_step_params(kind, value, caps, strict=strict)
            if kind == "train":
                pretrained = training.resolve_pretrained(
                    normalized["pretrained"], caps, normalized["sample_rate"], architecture=normalized["vocoder"])
                normalized["pretrained"] = pretrained["id"] or "none"
            return normalized
        except training.TrainingError as exc:
            raise TtsError(exc.status, exc.code, exc.detail) from exc

    def _create_training_run(self, task_id: str, body: dict) -> dict:
        target = body["target"]
        combined = target == "train_cover"
        preset = body.get("preset") or "standard"
        if preset not in PRESETS:
            raise TtsError(422, "invalid_preset", "预设不存在")
        raw_ids = body.get("input_ids")
        if not isinstance(raw_ids, list) or not 1 <= len(raw_ids) <= 16:
            raise TtsError(422, "invalid_inputs", "训练需要 1–16 个就绪素材")
        ids = [validate_id(fid, "输入文件编号") for fid in raw_ids]
        if len(set(ids)) != len(ids):
            raise TtsError(422, "invalid_inputs", "请勿重复选择素材")
        cover_id = validate_id(body.get("cover_input_id"), "翻唱素材编号") if combined else None
        raw_params = body.get("params") or {}
        allowed = training.TRAIN_KINDS - {"register"}
        if combined:
            allowed = allowed | set(COVER_STEPS)
        if not isinstance(raw_params, dict) or set(raw_params) - allowed:
            raise TtsError(422, "invalid_params", "包含不支持的步骤参数")
        if any(not isinstance(value, dict) for value in raw_params.values()):
            raise TtsError(422, "invalid_params", "步骤参数格式不正确")
        for gate in ("dataset_review", "checkpoint_compare"):
            if "excluded_ids" in (raw_params.get(gate) or {}) or "checkpoint_id" in (raw_params.get(gate) or {}):
                raise TtsError(422, "invalid_params", "训练期间才能选择片段和检查点")
        gate = body.get("gate_enabled", True)
        if not isinstance(gate, bool):
            raise TtsError(422, "invalid_gate", "关卡开关必须是布尔值")
        skips = body.get("skip_steps") or []
        if not isinstance(skips, list):
            raise TtsError(422, "invalid_skip", "跳过步骤格式不正确")
        try:
            plan = training.train_step_plan(gates=body.get("gates"),
                                           skip_steps=[kind for kind in skips if kind != "preview_clip" or not combined])
        except training.TrainingError as exc:
            raise TtsError(exc.status, exc.code, exc.detail) from exc
        now, run_id = self.now(), new_id()
        with self.engine.begin() as c:
            self._task_by_id(c, task_id)
            busy = c.execute(text(
                "SELECT 1 FROM tts_runs WHERE task_id=:t AND status IN"
                " ('queued','running','paused','waiting_user') LIMIT 1"), {"t": task_id}).first()
            if busy is not None:
                raise TtsError(409, "run_active", "该项目已有未结束的运行，请先取消或等待完成")
            for fid in (*ids, *((cover_id,) if cover_id else ())):
                self._pipeline_source(c, task_id, fid)
            caps = self._capabilities(c)
            params = {}
            for item in plan:
                kind = item["kind"]
                if kind == "register":
                    item["kind"] = kind = "register_checkpoint"
                params[kind] = self._training_params(kind, raw_params.get(kind, {}), caps,
                                                     strict=item["status"] != "skipped")
            rows = [(item["kind"], item["status"], item["decision"], params[item["kind"]]) for item in plan]
            if combined:
                cover_input = {kind: raw_params[kind] for kind in COVER_STEPS if kind in raw_params}
                cover_params = self._cover_params(caps, preset, cover_input, set(skips), gate, trained_model=True)
                for kind in COVER_STEPS:
                    decision = "auto" if kind == "preview_clip" and not gate else "skip" if kind in skips else None
                    rows.append((kind, "skipped" if decision else "pending", decision, cover_params[kind]))
                params["_cover_input_id"] = cover_id
            params_json = json.dumps(params, ensure_ascii=False, sort_keys=True)
            c.execute(text(
                "INSERT INTO tts_runs(id,task_id,target,preset,status,gate_enabled,input_ids,"
                "params_json,created_at,updated_at) VALUES(:i,:t,:g,:p,'queued',:e,:ins,:pa,:n,:n)"),
                {"i": run_id, "t": task_id, "g": target, "p": preset, "e": int(gate),
                 "ins": json.dumps(ids), "pa": params_json, "n": now})
            for position, (kind, status, decision, settings) in enumerate(rows):
                c.execute(text(
                    "INSERT INTO tts_steps(id,run_id,kind,position,status,params_json,"
                    "created_at,updated_at,decision) VALUES(:i,:r,:k,:o,:s,:p,:n,:n,:d)"),
                    {"i": new_id(), "r": run_id, "k": kind, "o": position, "s": status,
                     "p": json.dumps(settings, ensure_ascii=False, sort_keys=True), "n": now,
                     "d": decision})
            self._advance(c, run_id, now)
            self._touch_task(c, task_id, now)
            return self._run_json(c, self._run_by_id(c, run_id))

    def archive_task(self, task_id: str, archived) -> dict:
        self._ensure_ready()
        task_id = validate_id(task_id, "任务编号")
        if not isinstance(archived, bool):
            raise TtsError(422, "invalid_archive", "归档状态必须是布尔值")
        with self.engine.begin() as c:
            self._task_by_id(c, task_id)
            c.execute(text("UPDATE tts_tasks SET archived=:a, updated_at=:n WHERE id=:t"),
                      {"a": 1 if archived else 0, "n": self.now(), "t": task_id})
            pending = c.execute(text("SELECT 1 FROM tts_actions WHERE task_id=:t AND type='task' "
                                     "AND status='pending'"), {"t": task_id}).first()
            if pending is None:
                self._enqueue(c, "task", task_id=task_id)
            return {"task_id": task_id, "archived": archived}

    def control_run(self, run_id: str, action: str, step_id: str | None = None,
                    params: dict | None = None) -> dict:
        self._ensure_ready()
        run_id = validate_id(run_id, "运行编号")
        if action not in ("pause", "resume", "cancel", "retry", "continue", "skip", "preview", "cleanup"):
            raise TtsError(422, "invalid_action", "不支持的操作")
        now = self.now()
        with self.engine.begin() as c:
            self._expire_leases(c, now)
            run = self._run_by_id(c, run_id)
            step = self._step_by_id(c, run_id, step_id) if step_id else None
            if action == "pause":
                self._pause_run(c, run, now)
            elif action == "resume":
                self._resume_run(c, run, now)
            elif action == "cancel":
                self._cancel_run(c, run, now)
            elif action == "retry":
                self._retry_run(c, run, step, params, now)
            elif action == "continue":
                self._continue_run(c, run, step, params, now)
            elif action == "skip":
                self._skip_step(c, run, step, now)
            elif action == "cleanup":
                self._manual_checkpoint_cleanup(c, run, params, now)
            else:
                self._preview_step(c, run, step, params, now)
            self._touch_task(c, run._mapping["task_id"], now)
            return self._run_json(c, self._run_by_id(c, run_id))

    def preview_path(self, file_id: str) -> tuple[Path, dict, str]:
        """鉴权的试听流：优先服务器暂存，没有就先排队恢复，不发 ACK、不消费暂存。"""
        self._ensure_ready()
        file_id = validate_id(file_id, "文件编号")
        with self.engine.begin() as c:
            row = self._file_by_id(c, file_id)
            m = row._mapping
            if not m["ready"]:
                raise TtsError(409, "file_not_ready", "文件尚未在 Windows 校验完成")
            suffix = Path(m["name"] or "").suffix.lower()
            if suffix not in _AUDIO_SUFFIXES:
                raise TtsError(409, "not_audio", "该文件不是可试听的音频")
            staged = bool(m["staged"])
            path = self._staging_path(m["task_id"], file_id)
            if staged and not path.is_file():
                c.execute(text("UPDATE tts_files SET staged=0, updated_at=:n WHERE id=:f"),
                          {"n": self.now(), "f": file_id})
                staged = False
        if not staged:
            self.restore_file(file_id)
            raise TtsError(409, "file_restoring", "文件正在从 Windows 恢复，请稍后重试")
        return path, self._file_json(row), _MEDIA_TYPES.get(suffix, "application/octet-stream")

    # ----- 流水线内部调度 -----

    def _role_files(self, c, step_row) -> list:
        m = step_row._mapping
        out = []
        for fid in self._loads(m["output_ids"], []):
            row = c.execute(text("SELECT * FROM tts_files WHERE id=:f"), {"f": fid}).first()
            if row is not None:
                out.append(row)
        return out

    @staticmethod
    def _role_of(row) -> str:
        name = str(row._mapping["name"] or "").replace("\\", "/").rsplit("/", 1)[-1].lower()
        return TtsService._output_role(name)

    def _find_role(self, c, steps, before_position: int, role: str):
        for step in reversed(steps):
            if int(step._mapping["position"]) >= before_position:
                continue
            for row in self._role_files(c, step):
                if self._role_of(row) != role:
                    continue
                if not row._mapping["ready"]:
                    raise _StepUnavailable(f"上游产物「{role}」尚未就绪")
                return row
        return None

    def _jobs_output_ids(self, c, job_id: str) -> list[str]:
        return [r._mapping["id"] for r in c.execute(
            text("SELECT id FROM tts_files WHERE job_id=:j ORDER BY created_at, rowid"), {"j": job_id})]

    def _set_step(self, c, step_id: str, now: int, **fields) -> None:
        allowed = {"status", "job_id", "params_json", "input_ids", "output_ids",
                   "error", "decision"}
        sets, values = [], {"s": step_id, "n": now}
        for key, value in fields.items():
            if key not in allowed:
                continue
            sets.append(f"{key}=:{key}")
            values[key] = value
        if not sets:
            return
        c.execute(text(f"UPDATE tts_steps SET {', '.join(sets)}, updated_at=:n WHERE id=:s"), values)
        # 步骤状态（含关卡决策）变化也是 Run 的一个新版本，让工作机随后收到新快照。
        c.execute(text("UPDATE tts_runs SET version=version+1, updated_at=:n"
                       " WHERE id=(SELECT run_id FROM tts_steps WHERE id=:s)"),
                  {"n": now, "s": step_id})

    def _set_run(self, c, run_id: str, status: str, now: int, error: str | None = None) -> None:
        c.execute(text("UPDATE tts_runs SET status=:s, error=:e, version=version+1, updated_at=:n"
                       " WHERE id=:r"),
                  {"s": status, "e": error, "n": now, "r": run_id})

    def _training_checkpoints(self, c, run_id: str) -> list[dict]:
        trained = next((step for step in self._steps(c, run_id)
                        if step._mapping["kind"] == "train"), None)
        if trained is None:
            return []
        files = {file["name"]: file for row in self._role_files(c, trained)
                 if (file := self._file_json(row))["ready"]}
        index = files.get("voice.index") or files.get("model.index")
        if index is None:
            return []
        checkpoints = []
        for name, inference in files.items():
            matched = re.fullmatch(r"voice_(\d+)e_(\d+)s\.pth", name)
            if not matched:
                continue
            epoch, step = map(int, matched.groups())
            g, d = files.get(f"G_{step}.pth"), files.get(f"D_{step}.pth")
            if g is not None and d is not None:
                checkpoints.append({"id": inference["id"], "epoch": epoch, "step": step,
                                    "inference": inference, "index": index, "g": g, "d": d})
        return sorted(checkpoints, key=lambda item: (item["epoch"], item["step"]))

    def _training_inputs(self, c, run, step, steps) -> list[str]:
        sm, rm = step._mapping, run._mapping
        kind, position = sm["kind"], sm["position"]
        earlier = {row._mapping["kind"]: row for row in steps if row._mapping["position"] < position}

        def files_for(previous, expected):
            row = earlier.get(previous)
            if row is None or row._mapping["status"] not in ("succeeded", "waiting_user"):
                return []
            files = [self._file_json(item) for item in self._role_files(c, row)]
            return [file["id"] for file in files
                    if file["ready"] and self._output_role(file["name"]) == expected]

        if kind == "extract_audio":
            ids = self._loads(rm["input_ids"], [])
            try:
                for fid in ids:
                    self._pipeline_source(c, rm["task_id"], fid)
            except TtsError as exc:
                raise _StepUnavailable(exc.detail) from exc
            return ids
        if kind == "separate_vocals":
            return files_for("extract_audio", "audio")
        if kind in ("remove_backing", "remove_reverb", "prepare_dataset"):
            for previous in ("remove_reverb", "remove_backing", "separate_vocals"):
                if ids := files_for(previous, "vocals"):
                    return ids
        if kind == "dataset_review":
            return files_for("prepare_dataset", "clip")
        if kind in ("train", "checkpoint_compare"):
            excluded = set()
            if review := earlier.get("dataset_review"):
                excluded.update(self._loads(review._mapping["params_json"], {}).get("excluded_ids", []))
            clips = [fid for fid in files_for("prepare_dataset", "clip") if fid not in excluded]
            if kind == "train" or not clips:
                return clips
            choices = self._training_checkpoints(c, rm["id"])
            if choices:
                return [clips[0], choices[0]["index"]["id"], *[item["id"] for item in choices]]
        if kind == "register_checkpoint":
            choices = self._training_checkpoints(c, rm["id"])
            compare = earlier.get("checkpoint_compare")
            params = self._loads(compare._mapping["params_json"], {}) if compare is not None else {}
            register_params = self._loads(sm["params_json"], {})
            selected_id = register_params.get("checkpoint_id") or params.get("checkpoint_id")
            selected = next((item for item in choices if item["id"] == selected_id), None)
            if not selected_id and choices:
                selected = choices[-1]
            if selected:
                selected_refs = [selected[key]["id"] for key in ("inference", "index", "g", "d")]
                return selected_refs + register_params.get("cleanup_ids", [])
        return []

    @staticmethod
    def _output_role(name: str) -> str:
        name = name.lower()
        if match := re.fullmatch(r"(audio|vocals|instrumental|clip|preview)-\d+\.wav", name):
            return match[1]
        return _ROLE_BY_NAME.get(name, "")

    def _trained_cover(self, run, step) -> bool:
        return (run._mapping["target"] == "train_cover"
                and step._mapping["position"] >= len(training.TRAIN_STEP_ORDER))

    def _step_inputs(self, c, run, step) -> list[str]:
        m, rm = step._mapping, run._mapping
        kind, position = m["kind"], int(m["position"])
        steps = self._steps(c, rm["id"])
        cover_stage = self._trained_cover(run, step)
        if rm["target"] in TRAIN_TARGETS and not cover_stage:
            ids = self._training_inputs(c, run, step, steps)
            if not ids:
                raise _StepUnavailable("缺少上游素材或完整检查点")
            return ids
        if rm["target"] in ("vocals", "custom") and kind != "mix":
            previous = self._find_role(c, steps, position, "vocals") or self._find_role(c, steps, position, "audio")
            if previous is not None:
                return [previous._mapping["id"]]
            ids = self._loads(rm["input_ids"], [])
            if len(ids) != 1:
                raise _StepUnavailable("缺少输入素材")
            try:
                self._pipeline_source(c, rm["task_id"], ids[0])
            except TtsError as exc:
                raise _StepUnavailable(exc.detail) from exc
            return ids
        if cover_stage:
            steps = [item for item in steps if self._trained_cover(run, item)]
        if kind == "separate_vocals":
            ids = ([self._loads(rm["params_json"], {}).get("_cover_input_id")] if cover_stage
                   else self._loads(rm["input_ids"], []))
            if len(ids) != 1:
                raise _StepUnavailable("翻唱输入缺失")
            try:
                self._pipeline_source(c, rm["task_id"], ids[0])
            except TtsError as exc:
                raise _StepUnavailable(exc.detail) from exc
            return ids
        if kind in ("remove_backing", "remove_reverb", "preview_clip", "convert"):
            row = self._find_role(c, steps, position, "vocals")
            if row is None:
                raise _StepUnavailable("缺少可用的干声，无法继续")
            return [row._mapping["id"]]
        if kind == "mix":
            converted = self._find_role(c, steps, position, "converted")
            instrumental = self._find_role(c, steps, position, "instrumental")
            if converted is None or instrumental is None:
                raise _StepUnavailable("缺少转换音轨或伴奏，无法混音")
            return [converted._mapping["id"], instrumental._mapping["id"]]
        raise _StepUnavailable("未知步骤")

    def _create_step_job(self, c, run, step, input_ids: list[str], now: int) -> str:
        sm, rm = step._mapping, run._mapping
        jid = new_id()
        params_json = sm["params_json"]
        if sm["kind"] == "convert":
            params_json = json.dumps({**self._loads(params_json, {}), "_pipeline": True}, ensure_ascii=False)
        if self._trained_cover(run, step) and sm["kind"] in ("preview_clip", "convert"):
            registration = next(item._mapping for item in self._steps(c, rm["id"])
                                if item._mapping["kind"] == "register_checkpoint")
            model_id = "trained-" + self._loads(registration["params_json"], {}).get("registration_id",
                                                                                     registration["id"])
            params = self._loads(params_json, {})
            params["model"] = model_id
            params_json = json.dumps(params, ensure_ascii=False)
            self._set_step(c, sm["id"], now, params_json=params_json)
        if rm["target"] in TRAIN_TARGETS:
            params = self._loads(params_json, {})
            if sm["kind"] == "train":
                params["_pipeline"] = True
            if sm["kind"] == "register_checkpoint":
                steps = {item._mapping["kind"]: item._mapping for item in self._steps(c, rm["id"])}
                train_params = self._loads(steps["train"]["params_json"], {})
                compare = steps["checkpoint_compare"]
                params.update(label=train_params["name"], sample_rate=train_params["sample_rate"],
                              reviewed=compare["decision"] == "manual")
                params.setdefault("registration_id", sm["id"])
            params_json = json.dumps(params, ensure_ascii=False, sort_keys=True)
        c.execute(text(
            "INSERT INTO tts_jobs(id,task_id,kind,status,created_at,params_json,input_ids,updated_at)"
            " VALUES(:i,:t,:k,'queued',:n,:p,:ins,:n)"),
            {"i": jid, "t": rm["task_id"], "k": sm["kind"], "n": now, "p": params_json,
             "ins": json.dumps(input_ids)})
        self._set_step(c, sm["id"], now, status="queued", job_id=jid,
                       input_ids=json.dumps(input_ids), error=None)
        self._enqueue(c, "job", task_id=rm["task_id"], job_id=jid, now=now)
        if rm["status"] != "paused":
            self._set_run(c, rm["id"], "queued", now)
        return jid

    def _advance(self, c, run_id: str, now: int) -> None:
        """串行推进：同一时刻只允许一个步骤作业；关卡等待时队列里不留动作。"""
        run = self._run_by_id(c, run_id)
        rm = run._mapping
        if rm["status"] in RUN_TERMINAL:
            return
        steps = self._steps(c, run_id)
        if any(s._mapping["status"] in ("queued", "running", "waiting_user") for s in steps):
            return
        if rm["status"] == "paused":
            return
        pending = [s for s in steps if s._mapping["status"] == "pending"]
        if not pending:
            if any(s._mapping["status"] in ("failed", "interrupted") for s in steps):
                self._set_run(c, run_id, "failed", now,
                              rm["error"] or "有步骤已中断，可重试")
            else:
                self._set_run(c, run_id, "succeeded", now)
            return
        step = pending[0]
        try:
            inputs = self._step_inputs(c, run, step)
        except _StepUnavailable as exc:
            self._fail_step(c, run, step, str(exc), now)
            return
        if step._mapping["kind"] in training.TRAIN_GATE_KINDS:
            outputs = inputs if step._mapping["kind"] == "dataset_review" else []
            self._set_step(c, step._mapping["id"], now, status="waiting_user",
                           input_ids=json.dumps(inputs), output_ids=json.dumps(outputs))
            self._set_run(c, run_id, "waiting_user", now)
            return
        self._create_step_job(c, run, step, inputs, now)

    def _fail_step(self, c, run, step, message: str, now: int) -> None:
        sm, rm = step._mapping, run._mapping
        self._set_step(c, sm["id"], now, status="failed", error=message)
        self._set_run(c, rm["id"], "failed", now, error=message)
        self._cancel_remaining(c, rm["id"], int(sm["position"]), now, "前序步骤失败")

    def _cancel_remaining(self, c, run_id: str, after_position: int, now: int, message: str) -> None:
        for step in self._steps(c, run_id):
            sm = step._mapping
            if int(sm["position"]) <= after_position:
                continue
            if sm["status"] in ("pending", "queued", "waiting_user"):
                if sm["job_id"]:
                    self._cancel_job_inline(c, sm["job_id"], now)
                self._set_step(c, sm["id"], now, status="cancelled", error=message)

    def _sync_run_after_job(self, c, job_id: str, status: str, now: int) -> None:
        """作业结束与任务推进在同一事务里完成；没有产物或断线都不推进。"""
        row = c.execute(text("SELECT * FROM tts_steps WHERE job_id=:j LIMIT 1"),
                        {"j": job_id}).first()
        if row is None:
            return
        sm = row._mapping
        if sm["status"] in STEP_TERMINAL:
            return
        run = self._run_by_id(c, sm["run_id"])
        rm = run._mapping
        job = c.execute(text("SELECT * FROM tts_jobs WHERE id=:j"), {"j": job_id}).first()
        job_error = (job._mapping["error"] if job is not None else None) or None

        new_ids = self._jobs_output_ids(c, job_id)
        old_ids = self._loads(sm["output_ids"], [])
        merged = old_ids + [fid for fid in new_ids if fid not in old_ids]
        if sm["kind"] != "preview_clip" and status == "succeeded":
            merged = new_ids
        self._set_step(c, sm["id"], now, output_ids=json.dumps(merged))

        if status == "succeeded":
            files = [c.execute(text("SELECT * FROM tts_files WHERE id=:f"), {"f": fid}).first()
                     for fid in new_ids]
            found = {self._role_of(f) for f in files if f is not None and self._role_of(f)}
            missing = _STEP_REQUIRED_ROLES.get(sm["kind"], frozenset()) - found
            extra_roles = {"extract_audio": "audio", "prepare_dataset": "clip", "checkpoint_compare": "preview"}
            if (expected := extra_roles.get(sm["kind"])) and expected not in found:
                missing = missing | {expected}
            if rm["target"] in TRAIN_TARGETS and sm["kind"] == "train" and not self._training_checkpoints(c, rm["id"]):
                missing = missing | {"完整 G/D、推理权重和索引"}
            if missing:
                names = {"vocals": "vocals.wav", "instrumental": "instrumental.wav",
                         "converted": "converted.wav", "mix": "mix.wav"}
                label = "、".join(names.get(role, role) for role in sorted(missing))
                self._fail_step(c, run, row, f"产物缺少 {label}，无法继续", now)
                return
            if sm["kind"] == "checkpoint_compare":
                self._set_step(c, sm["id"], now, status="waiting_user", error=None)
                self._set_run(c, rm["id"], "paused" if rm["status"] == "paused" else "waiting_user", now)
                return
            if sm["kind"] == "preview_clip" and rm["gate_enabled"]:
                self._set_step(c, sm["id"], now, status="waiting_user", decision=None,
                               error=None)
                self._set_run(c, rm["id"], "paused" if rm["status"] == "paused" else "waiting_user", now)
                return
            self._set_step(c, sm["id"], now, status="succeeded", error=None)
            if rm["status"] == "paused":
                return
            self._advance(c, rm["id"], now)
            return
        if status == "cancelled":
            self._set_step(c, sm["id"], now, status="cancelled", error=job_error)
            self._set_run(c, rm["id"], "cancelled", now, job_error)
            self._cancel_remaining(c, rm["id"], int(sm["position"]), now, "运行已取消")
            return
        message = job_error or "工作机中断，作业没有完成"
        failed_status = "interrupted" if status == "interrupted" else "failed"
        self._set_step(c, sm["id"], now, status=failed_status, error=message)
        self._set_run(c, rm["id"], failed_status, now, message)
        self._cancel_remaining(c, rm["id"], int(sm["position"]), now, "前序步骤失败")

    def _mark_run_running(self, c, job_id: str, now: int) -> None:
        row = c.execute(text("SELECT * FROM tts_steps WHERE job_id=:j LIMIT 1"),
                        {"j": job_id}).first()
        if row is None:
            return
        sm = row._mapping
        if sm["status"] != "queued":
            return
        self._set_step(c, sm["id"], now, status="running")
        run = self._run_by_id(c, sm["run_id"])
        if run._mapping["status"] == "queued":
            self._set_run(c, sm["run_id"], "running", now)

    def _cancel_job_inline(self, c, job_id: str, now: int) -> None:
        job = c.execute(text("SELECT * FROM tts_jobs WHERE id=:j"), {"j": job_id}).first()
        if job is None or job._mapping["status"] in JOB_TERMINAL:
            return
        pending = c.execute(text(
            "SELECT id FROM tts_actions WHERE job_id=:j AND type='job' AND status='pending'"),
            {"j": job_id}).first()
        claimed = c.execute(text(
            "SELECT 1 FROM tts_actions WHERE job_id=:j AND type='job' AND status='claimed' LIMIT 1"),
            {"j": job_id}).first()
        if pending is not None:
            c.execute(text("UPDATE tts_actions SET status='cancelled', done_at=:n, updated_at=:n,"
                           " error='已取消' WHERE id=:a"), {"n": now, "a": pending._mapping["id"]})
        if claimed is None:
            # 没有工作机持有这个作业（排队中或已暂停撤回了动作），可以直接结束。
            c.execute(text("UPDATE tts_jobs SET status='cancelled', ended_at=:n, updated_at=:n,"
                           " phase='已取消' WHERE id=:j"), {"n": now, "j": job_id})
        else:
            c.execute(text("UPDATE tts_jobs SET cancel_requested=1, updated_at=:n WHERE id=:j"),
                      {"n": now, "j": job_id})

    def _pause_run(self, c, run, now: int) -> None:
        rm = run._mapping
        if rm["status"] in RUN_TERMINAL:
            raise TtsError(409, "run_finished", "运行已经结束")
        if rm["status"] == "paused":
            return
        self._set_run(c, rm["id"], "paused", now)
        # 还没被领走的步骤作业先撤回动作，避免暂停后工作机继续开工；续跑时重新排队。
        for step in self._steps(c, rm["id"]):
            sm = step._mapping
            if sm["status"] == "queued" and sm["job_id"]:
                job = c.execute(text("SELECT status FROM tts_jobs WHERE id=:j"),
                                {"j": sm["job_id"]}).first()
                if job is not None and job._mapping["status"] == "queued":
                    c.execute(text("UPDATE tts_actions SET status='cancelled', done_at=:n,"
                                   " updated_at=:n, error='已暂停' WHERE job_id=:j AND status='pending'"),
                              {"n": now, "j": sm["job_id"]})

    def _resume_run(self, c, run, now: int) -> None:
        rm = run._mapping
        if rm["status"] in RUN_TERMINAL:
            raise TtsError(409, "run_finished", "运行已经结束")
        if rm["status"] != "paused":
            return
        self._set_run(c, rm["id"], "queued", now)
        steps = self._steps(c, rm["id"])
        if any(s._mapping["status"] == "waiting_user" for s in steps):
            self._set_run(c, rm["id"], "waiting_user", now)
            return
        if any(s._mapping["status"] == "running" for s in steps):
            self._set_run(c, rm["id"], "running", now)
            return
        for step in steps:
            sm = step._mapping
            if sm["status"] != "queued" or not sm["job_id"]:
                continue
            action = c.execute(text(
                "SELECT status FROM tts_actions WHERE job_id=:j AND type='job'"
                " AND status IN ('pending','claimed') LIMIT 1"), {"j": sm["job_id"]}).first()
            if action is None:
                self._enqueue(c, "job", task_id=rm["task_id"], job_id=sm["job_id"], now=now)
            elif action._mapping["status"] == "claimed":
                self._set_run(c, rm["id"], "running", now)
            return
        self._advance(c, rm["id"], now)

    def _cancel_run(self, c, run, now: int) -> None:
        rm = run._mapping
        if rm["status"] in RUN_TERMINAL:
            return
        self._set_run(c, rm["id"], "cancelled", now)
        for step in self._steps(c, rm["id"]):
            sm = step._mapping
            if sm["status"] in STEP_TERMINAL:
                continue
            if sm["job_id"]:
                self._cancel_job_inline(c, sm["job_id"], now)
            self._set_step(c, sm["id"], now, status="cancelled")

    def _retry_run(self, c, run, step, params, now: int) -> None:
        rm = run._mapping
        if rm["status"] == "succeeded":
            raise TtsError(409, "run_succeeded", "已完成的运行请重新发起")
        steps = self._steps(c, rm["id"])
        if any(s._mapping["status"] in ("queued", "running") for s in steps):
            raise TtsError(409, "run_busy", "还有步骤在排队或运行，请先取消")
        target = step
        if target is None:
            target = next((s for s in steps if s._mapping["status"] in ("failed", "cancelled",
                                                                       "interrupted")), None)
        if target is None:
            raise TtsError(409, "nothing_to_retry", "没有可重试的步骤")
        tm = target._mapping
        if tm["status"] not in ("failed", "cancelled", "interrupted"):
            raise TtsError(409, "step_not_retryable", "该步骤不能重试")
        merged = self._loads(tm["params_json"], {})
        if params is not None:
            if not isinstance(params, dict):
                raise TtsError(422, "invalid_params", "参数格式不正确")
            merged = {**merged, **params}
        caps = self._capabilities(c)
        if rm["target"] in TRAIN_TARGETS and not self._trained_cover(run, target):
            if tm["kind"] in training.TRAIN_GATE_KINDS | {"register_checkpoint"}:
                normalized = self._loads(tm["params_json"], {})
                if params:
                    raise TtsError(422, "invalid_params", "重试时不能改动关卡或登记参数")
            else:
                normalized = self._training_params(tm["kind"], merged, caps)
        else:
            merged.pop("_pipeline", None)
            if self._trained_cover(run, target) and tm["kind"] in ("preview_clip", "convert"):
                if params and "model" in params:
                    raise TtsError(422, "invalid_model", "本次模型由流水线确定")
                normalized = normalize_pipeline_params(tm["kind"], merged, caps, strict=False)
            else:
                normalized = normalize_pipeline_params(tm["kind"], merged, caps)
        # 之后尚未执行的步骤回到待执行；原先明确跳过的步骤保持跳过。
        for later in steps:
            lm = later._mapping
            if int(lm["position"]) <= int(tm["position"]) or lm["status"] == "skipped":
                continue
            self._set_step(c, lm["id"], now, status="pending", job_id=None, output_ids="[]",
                           error=None)
        self._set_step(c, tm["id"], now, status="pending", job_id=None, output_ids="[]",
                       params_json=json.dumps(normalized, ensure_ascii=False, sort_keys=True),
                       error=None)
        self._set_run(c, rm["id"], "queued", now)
        self._advance(c, rm["id"], now)

    def _continue_run(self, c, run, step, params, now: int) -> None:
        rm = run._mapping
        if rm["status"] in ("cancelled", "failed"):
            raise TtsError(409, "run_finished", "运行已经结束")
        gate = step
        if gate is None:
            gate = next((s for s in self._steps(c, rm["id"])
                         if s._mapping["status"] == "waiting_user"), None)
        if gate is None:
            raise TtsError(409, "no_gate", "没有等待确认的试听关卡")
        gm = gate._mapping
        if gm["kind"] in training.TRAIN_GATE_KINDS and gm["status"] == "waiting_user":
            params = {} if params is None else params
            if not isinstance(params, dict):
                raise TtsError(422, "invalid_params", "关卡参数格式不正确")
            saved = self._loads(gm["params_json"], {})
            if gm["kind"] == "dataset_review":
                if set(params) - {"excluded_ids"}:
                    raise TtsError(422, "invalid_params", "质检只接受排除的片段编号")
                try:
                    saved["excluded_ids"] = training.normalize_excluded_ids(
                        params.get("excluded_ids", []), self._loads(gm["input_ids"], []))
                except training.TrainingError as exc:
                    raise TtsError(exc.status, exc.code, exc.detail) from exc
            else:
                if not gm["output_ids"] or not self._loads(gm["output_ids"], []):
                    raise TtsError(409, "preview_not_ready", "请先生成对比试听，或跳过关卡")
                if "checkpoint_id" not in params or set(params) - {"checkpoint_id", "cleanup_ids"} or not any(
                    item["id"] == params.get("checkpoint_id")
                    for item in self._training_checkpoints(c, rm["id"])
                ):
                    raise TtsError(422, "invalid_checkpoint", "请选择本次训练的完整检查点")
                checkpoint_id = params["checkpoint_id"]
                saved["checkpoint_id"] = checkpoint_id
                if "cleanup_ids" in params:
                    groups = self._training_checkpoints(c, rm["id"])
                    selected = next(item for item in groups if item["id"] == checkpoint_id)
                    cleanup = self._cleanup_confirmation(groups, selected, params["cleanup_ids"], now)
                    registration = next(item for item in self._steps(c, rm["id"])
                                        if item._mapping["kind"] == "register_checkpoint")
                    self._set_step(c, registration._mapping["id"], now,
                                   params_json=json.dumps(cleanup, ensure_ascii=False))
            self._set_step(c, gm["id"], now, status="succeeded", decision="manual",
                           params_json=json.dumps(saved, ensure_ascii=False), error=None)
            self._set_run(c, rm["id"], "queued", now)
            self._advance(c, rm["id"], now)
            return
        if gm["kind"] != "preview_clip" or gm["status"] != "waiting_user":
            raise TtsError(409, "no_gate", "该步骤不是等待确认的试听关卡")
        # 确认后 convert 复用刚才试听的参数；试听产物保留，不发送 ACK。
        preview_params = self._loads(gm["params_json"], {})
        convert_params = {k: preview_params[k] for k in _VOICE_KEYS if k in preview_params}
        if params is not None:
            if not isinstance(params, dict):
                raise TtsError(422, "invalid_params", "参数格式不正确")
            convert_params = normalize_pipeline_params("convert", {**convert_params, **params},
                                                       self._capabilities(c))
        self._set_step(c, gm["id"], now, status="succeeded", decision="manual", error=None)
        for later in self._steps(c, rm["id"]):
            if later._mapping["kind"] == "convert":
                self._set_step(c, later._mapping["id"], now,
                               params_json=json.dumps(convert_params, ensure_ascii=False,
                                                      sort_keys=True))
                break
        self._set_run(c, rm["id"], "queued", now)
        self._advance(c, rm["id"], now)

    def _manual_checkpoint_cleanup(self, c, run, params, now: int) -> None:
        rm = run._mapping
        if rm["target"] not in TRAIN_TARGETS or rm["status"] != "succeeded":
            raise TtsError(409, "cleanup_unavailable", "训练和首次登记完成后可清理其他检查点")
        if not isinstance(params, dict) or set(params) != {"checkpoint_id", "cleanup_ids"}:
            raise TtsError(422, "invalid_cleanup", "需要选择保留项并二次确认待删文件")
        groups = self._training_checkpoints(c, rm["id"])
        chosen = next((item for item in groups if item["id"] == params["checkpoint_id"]), None)
        if chosen is None or len(groups) < 2:
            raise TtsError(409, "cleanup_unavailable", "没有可清理的其他完整检查点")
        steps = {item._mapping["kind"]: item for item in self._steps(c, rm["id"])}
        previous = self._loads(steps["checkpoint_compare"]._mapping["params_json"], {}).get("checkpoint_id")
        if previous and previous != chosen["id"]:
            raise TtsError(409, "checkpoint_locked", "必须保留此前确认的检查点")
        confirmation = self._cleanup_confirmation(groups, chosen, params["cleanup_ids"], now)
        confirmation.update(checkpoint_id=chosen["id"], registration_id=new_id())
        step_id = steps["register_checkpoint"]._mapping["id"]
        self._set_step(c, step_id, now, params_json=json.dumps(confirmation, ensure_ascii=False),
                       status="pending", job_id=None, error=None)
        self._set_run(c, rm["id"], "queued", now)
        self._advance(c, rm["id"], now)

    @staticmethod
    def _cleanup_confirmation(groups, selected, requested, now: int) -> dict:
        expected = {item[role]["id"]: item[role] for item in groups if item["id"] != selected["id"]
                    for role in ("inference", "g", "d")}
        if not isinstance(requested, list) or any(not isinstance(fid, str) for fid in requested):
            raise TtsError(422, "invalid_cleanup", "确认的待删文件编号不合法")
        if len(requested) != len(expected) or set(requested) != set(expected):
            raise TtsError(409, "cleanup_changed", "检查点清单已变更，请重新查看并确认")
        return {"cleanup_ids": requested, "confirmed_by": "luckyrichor", "confirmed_at": now,
                "kept_epoch": selected["epoch"], "cleanup_files": [
                    {"id": file["id"], "name": file["name"], "size": file["size"], "sha256": file["sha256"]}
                    for file in expected.values()
                ], "cleanup_bytes": sum(file["size"] for file in expected.values())}

    def _skip_step(self, c, run, step, now: int) -> None:
        rm = run._mapping
        if rm["status"] in RUN_TERMINAL:
            raise TtsError(409, "run_finished", "运行已经结束")
        steps = self._steps(c, rm["id"])
        target = step
        if target is None:
            target = next((s for s in steps if s._mapping["status"] == "waiting_user"), None)
        if target is None:
            target = next((s for s in steps if s._mapping["status"] == "pending"
                           and s._mapping["kind"] in SKIPPABLE_KINDS), None)
        if target is None:
            raise TtsError(409, "nothing_to_skip", "没有可跳过的步骤")
        tm = target._mapping
        if tm["kind"] not in SKIPPABLE_KINDS | training.TRAIN_GATE_KINDS:
            raise TtsError(422, "not_skippable", "该步骤不能跳过")
        if tm["status"] in ("queued", "running"):
            raise TtsError(409, "step_busy", "步骤正在排队或运行，不能跳过")
        if tm["status"] not in ("pending", "waiting_user"):
            raise TtsError(409, "step_not_skippable", "该步骤不能跳过")
        self._set_step(c, tm["id"], now, status="skipped", decision="skip", error=None)
        if rm["status"] == "paused":
            return
        self._set_run(c, rm["id"], "queued", now)
        self._advance(c, rm["id"], now)

    def _preview_step(self, c, run, step, params, now: int) -> None:
        rm = run._mapping
        if rm["status"] in RUN_TERMINAL:
            raise TtsError(409, "run_finished", "运行已经结束")
        gate = step
        if gate is None:
            gate = next((s for s in self._steps(c, rm["id"])
                         if s._mapping["status"] == "waiting_user"), None)
        if gate is None:
            raise TtsError(409, "no_gate", "没有等待确认的试听关卡")
        gm = gate._mapping
        if gm["kind"] == "checkpoint_compare" and gm["status"] == "waiting_user":
            if gm["job_id"] or params:
                raise TtsError(409, "preview_already_requested", "检查点试听已生成或参数不合法")
            try:
                inputs = self._step_inputs(c, run, gate)
            except _StepUnavailable as exc:
                raise TtsError(409, "missing_outputs", str(exc)) from exc
            self._create_step_job(c, run, gate, inputs, now)
            return
        if gm["kind"] != "preview_clip" or gm["status"] != "waiting_user":
            raise TtsError(409, "no_gate", "只有等待确认的试听关卡可以重新试听")
        merged = self._loads(gm["params_json"], {})
        if params is not None:
            if not isinstance(params, dict):
                raise TtsError(422, "invalid_params", "参数格式不正确")
            merged = {**merged, **params}
        normalized = normalize_pipeline_params("preview_clip", merged, self._capabilities(c))
        inputs = self._loads(gm["input_ids"], [])
        if not inputs:
            try:
                inputs = self._step_inputs(c, run, gate)
            except _StepUnavailable as exc:
                raise TtsError(409, "step_unavailable", str(exc)) from None
        self._set_step(c, gm["id"], now, params_json=json.dumps(normalized, ensure_ascii=False,
                                                                sort_keys=True))
        self._set_run(c, rm["id"], "queued", now)
        self._create_step_job(c, run, self._step_by_id(c, rm["id"], gm["id"]), inputs, now)

    # ================= 工作机侧 =================

    def poll(self, boot_id: str, gpu, capabilities, run_acks=None) -> dict:
        self._ensure_ready()
        boot_id = validate_boot(boot_id)
        now = self.now()
        with self.engine.begin() as c:
            self._touch_worker(c, boot_id, gpu, capabilities, now)
            self._ack_run_snapshots(c, run_acks, now)
            self._reconcile(c, boot_id, now)
            can_download = isinstance(capabilities, dict) and capabilities.get("model_downloads") is True
            row = c.execute(text(
                "SELECT * FROM tts_actions WHERE boot_id=:b AND status='claimed'"
                " ORDER BY created_at, rowid LIMIT 1"), {"b": boot_id}).first()
            if row is not None:
                return self._poll_payload(c, self._action_json(c, row))
            for _ in range(20):
                cand = c.execute(text(
                    "SELECT * FROM tts_actions WHERE status='pending'"
                    " AND (type<>'model_download' OR :downloads=1)"
                    " ORDER BY created_at, rowid LIMIT 1"), {"downloads": int(can_download)}).first()
                if cand is None:
                    return self._poll_payload(c, None)
                a = cand._mapping
                if a["type"] == "job" and a["job_id"]:
                    job = c.execute(text("SELECT * FROM tts_jobs WHERE id=:j"), {"j": a["job_id"]}).first()
                    if job is None or job._mapping["status"] in JOB_TERMINAL:
                        c.execute(text("UPDATE tts_actions SET status='cancelled', done_at=:n, updated_at=:n"
                                       " WHERE id=:a"), {"n": now, "a": a["id"]})
                        continue
                    if job._mapping["cancel_requested"]:
                        c.execute(text("UPDATE tts_actions SET status='cancelled', done_at=:n, updated_at=:n,"
                                       " error='已取消' WHERE id=:a"), {"n": now, "a": a["id"]})
                        c.execute(text("UPDATE tts_jobs SET status='cancelled', ended_at=:n, updated_at=:n,"
                                       " phase='已取消' WHERE id=:j"), {"n": now, "j": a["job_id"]})
                        self._sync_run_after_job(c, a["job_id"], "cancelled", now)
                        continue
                    c.execute(text("UPDATE tts_jobs SET status='preparing', started_at=COALESCE(started_at,:n),"
                                   " phase=COALESCE(phase,'准备中'), updated_at=:n WHERE id=:j"),
                              {"n": now, "j": a["job_id"]})
                    self._mark_run_running(c, a["job_id"], now)
                elif a["type"] == "model_download":
                    download = c.execute(text(
                        "SELECT * FROM tts_downloads WHERE catalog_key=:k"),
                        {"k": a["name"] or ""}).first()
                    if download is None or download._mapping["status"] not in DOWNLOAD_ACTIVE:
                        c.execute(text("UPDATE tts_actions SET status='cancelled', done_at=:n, updated_at=:n"
                                       " WHERE id=:a"), {"n": now, "a": a["id"]})
                        continue
                    c.execute(text(
                        "UPDATE tts_downloads SET status='downloading', action_id=:a, worker_boot=:b,"
                        " lease_until=:l, attempts=attempts+1, updated_at=:n WHERE id=:i"),
                        {"a": a["id"], "b": boot_id, "l": now + self.s.tts_lease_seconds,
                         "n": now, "i": download._mapping["id"]})
                c.execute(text("UPDATE tts_actions SET status='claimed', boot_id=:b, lease_until=:l,"
                               " attempts=attempts+1, updated_at=:n WHERE id=:a"),
                          {"b": boot_id, "l": now + self.s.tts_lease_seconds, "n": now, "a": a["id"]})
                claimed = c.execute(text("SELECT * FROM tts_actions WHERE id=:a"), {"a": a["id"]}).first()
                return self._poll_payload(c, self._action_json(c, claimed))
            return self._poll_payload(c, None)

    def heartbeat(self, boot_id: str, gpu, capabilities, run_acks=None) -> dict:
        self._ensure_ready()
        boot_id = validate_boot(boot_id)
        now = self.now()
        with self.engine.begin() as c:
            self._touch_worker(c, boot_id, gpu, capabilities, now)
            self._ack_run_snapshots(c, run_acks, now)
            self._reconcile(c, boot_id, now)
            rows = c.execute(text(
                "SELECT * FROM tts_actions WHERE boot_id=:b AND status='claimed'"), {"b": boot_id}).all()
            cancel = False
            for r in rows:
                m = r._mapping
                c.execute(text("UPDATE tts_actions SET lease_until=:l, updated_at=:n WHERE id=:a"),
                          {"l": now + self.s.tts_lease_seconds, "n": now, "a": m["id"]})
                if m["type"] == "model_download" and m["name"]:
                    c.execute(text(
                        "UPDATE tts_downloads SET lease_until=:l, worker_boot=:b, updated_at=:n"
                        " WHERE catalog_key=:k AND status IN ('queued','downloading','validating')"),
                        {"l": now + self.s.tts_lease_seconds, "b": boot_id, "n": now,
                         "k": m["name"]})
                if m["type"] == "job" and m["job_id"]:
                    j = c.execute(text("SELECT cancel_requested,status FROM tts_jobs WHERE id=:j"),
                                  {"j": m["job_id"]}).first()
                    if j is not None and j._mapping["cancel_requested"] and j._mapping["status"] in JOB_ACTIVE:
                        cancel = True
            out = {"cancel_requested": cancel}
            runs = self._pending_run_snapshots(c)
            if runs:
                out["runs"] = runs
            return out

    def action_input(self, action_id: str, boot_id: str, file_id: str | None = None) -> tuple[Path, dict]:
        self._ensure_ready()
        action_id, boot_id = validate_id(action_id, "动作编号"), validate_boot(boot_id)
        now = self.now()
        with self.engine.begin() as c:
            action = self._claim_owned(c, action_id, boot_id, now)
            a = action._mapping
            if a["type"] == "upload":
                fid = a["file_id"]
            elif a["type"] == "job":
                jrow = c.execute(text("SELECT input_ids FROM tts_jobs WHERE id=:j"), {"j": a["job_id"]}).first()
                ids = json.loads((jrow._mapping["input_ids"] if jrow is not None else None) or "[]")
                if file_id is None:
                    if len(ids) != 1:
                        raise TtsError(409, "file_id_required", "该作业有多个输入，请指定 file_id")
                    fid = ids[0]
                else:
                    fid = validate_id(file_id, "文件编号")
                    if fid not in ids:
                        raise TtsError(409, "invalid_input", "该文件不是此作业的输入")
            elif a["type"] == "task":
                if file_id is None:
                    raise TtsError(409, "file_id_required", "请指定要读取的输入文件")
                fid = validate_id(file_id, "文件编号")
                f = self._file_by_id(c, fid)
                if f._mapping["task_id"] != a["task_id"] or f._mapping["kind"] != "input":
                    raise TtsError(409, "invalid_input", "该文件不是此任务的输入")
            else:
                raise TtsError(409, "no_input", "该动作没有可读取的输入文件")
            row = self._file_by_id(c, fid)
            m = row._mapping
            if not m["staged"]:
                raise TtsError(409, "file_not_staged", "文件尚未同步到服务器")
            path = self._staging_path(m["task_id"], fid)
            if not path.is_file():
                c.execute(text("UPDATE tts_files SET staged=0, updated_at=:n WHERE id=:f"),
                          {"n": now, "f": fid})
                raise TtsError(409, "file_not_staged", "文件尚未同步到服务器")
            return path, self._file_json(row)

    def put_output(self, action_id: str, boot_id: str, file_id: str, tmp_path: Path,
                   declared_size: int, declared_sha: str) -> dict:
        """工作机把产物传回服务端暂存；容量不足时保留 Windows 端文件并写可见的传输错误。"""
        self._ensure_ready()
        action_id, boot_id = validate_id(action_id, "动作编号"), validate_boot(boot_id)
        file_id = validate_id(file_id, "文件编号")
        declared_sha = validate_sha(declared_sha)
        if not isinstance(declared_size, int) or declared_size < 0:
            Path(tmp_path).unlink(missing_ok=True)
            raise TtsError(422, "invalid_size", "文件大小不合法")
        if declared_size > self.s.tts_max_file_bytes:
            Path(tmp_path).unlink(missing_ok=True)
            raise TtsError(413, "file_too_large", "文件超过单个上限")
        now = self.now()
        with self.engine.begin() as c:
            action = self._claim_owned(c, action_id, boot_id, now)
            a = action._mapping
            if a["type"] not in ("job", "restore"):
                raise TtsError(409, "invalid_action", "该动作不接受产物上传")
            row = self._file_by_id(c, file_id, allow_deleting=True)
            m = row._mapping
            if a["type"] == "job":
                if not a["job_id"] or m["job_id"] != a["job_id"] or m["kind"] != "output":
                    raise TtsError(409, "invalid_output", "该文件不是此作业的产物")
            else:
                if m["id"] != a["file_id"]:
                    raise TtsError(409, "invalid_output", "该文件不是此恢复动作的对象")
            if m["sha256"] and (m["sha256"] != declared_sha or int(m["size"] or 0) != declared_size):
                raise TtsError(409, "hash_mismatch", "文件元数据与实际内容不一致")
            real_size, real_sha = sha256_file(Path(tmp_path))
            if real_size != declared_size or real_sha != declared_sha:
                Path(tmp_path).unlink(missing_ok=True)
                raise TtsError(409, "hash_mismatch", "文件校验不一致，未写入服务器暂存")
            used = int(c.execute(text("SELECT COALESCE(SUM(size),0) FROM tts_files WHERE staged=1")).scalar_one())
            old = int(m["size"] or 0) if m["staged"] else 0
            if used - old + real_size > self.s.tts_staging_limit_bytes:
                msg = "服务器暂存空间不足，产物仍保留在 Windows 端，可稍后用恢复功能重传"
                c.execute(text("UPDATE tts_files SET transfer_error=:e, updated_at=:n WHERE id=:f"),
                          {"e": msg, "n": now, "f": file_id})
                if a["type"] == "job":
                    c.execute(text("UPDATE tts_jobs SET transfer_error=:e, updated_at=:n WHERE id=:j"),
                              {"e": msg, "n": now, "j": a["job_id"]})
                result = None
            else:
                dest = self._staging_path(m["task_id"], file_id)
                dest.parent.mkdir(parents=True, exist_ok=True)
                try:
                    os.replace(tmp_path, dest)
                except OSError:
                    raise TtsError(500, "storage_error", "服务端暂存写入失败") from None
                c.execute(text("UPDATE tts_files SET size=:s, sha256=:h, staged=1, ready=1, transfer_error=NULL,"
                               " staged_at=:n, updated_at=:n WHERE id=:f"),
                          {"s": real_size, "h": real_sha, "n": now, "f": file_id})
                result = self._file_json(self._file_by_id(c, file_id, allow_deleting=True))
        if result is None:
            Path(tmp_path).unlink(missing_ok=True)
            raise TtsError(507, "staging_full", msg)
        return result

    def record_stage_failure(self, action_id, boot_id, file_id, message):
        now = self.now()
        with self.engine.begin() as conn:
            action = self._claim_owned(conn, validate_id(action_id), validate_boot(boot_id), now)._mapping
            file = self._file_by_id(conn, validate_id(file_id))._mapping
            for_job = action["type"] == "job" and file["job_id"] == action["job_id"]
            for_restore = action["type"] == "restore" and file["id"] == action["file_id"]
            if for_job or for_restore:
                conn.execute(text("UPDATE tts_files SET transfer_error=:e WHERE id=:i"),
                             {"e": message, "i": file_id})
            if for_job:
                conn.execute(text("UPDATE tts_jobs SET transfer_error=:e WHERE id=:i"),
                             {"e": message, "i": action["job_id"]})

    def event(self, action_id: str, boot_id: str, body: dict) -> dict:
        self._ensure_ready()
        action_id, boot_id = validate_id(action_id, "动作编号"), validate_boot(boot_id)
        now = self.now()
        with self.engine.begin() as c:
            action = self._claim_owned(c, action_id, boot_id, now)
            a = action._mapping
            if a["type"] == "model_download":
                return self._download_event(c, a, body, now)
            if a["type"] != "job" or not a["job_id"]:
                raise TtsError(409, "invalid_action", "该动作不接受作业事件")
            job = self._job_by_id(c, a["job_id"])
            if job._mapping["status"] in JOB_TERMINAL:
                raise TtsError(409, "job_finished", "作业已经结束")
            status = body.get("status")
            if status is not None:
                if status not in EVENT_STATUSES:
                    raise TtsError(422, "invalid_status", "事件状态不合法")
                c.execute(text("UPDATE tts_jobs SET status=:s, updated_at=:n WHERE id=:j"),
                          {"s": status, "n": now, "j": a["job_id"]})
            progress = body.get("progress")
            if progress is not None:
                if not isinstance(progress, int) or not 0 <= progress <= 100:
                    raise TtsError(422, "invalid_progress", "进度必须是 0–100 的整数")
                c.execute(text("UPDATE tts_jobs SET progress=:p, updated_at=:n WHERE id=:j"),
                          {"p": progress, "n": now, "j": a["job_id"]})
            if body.get("phase") is not None:
                c.execute(text("UPDATE tts_jobs SET phase=:p, updated_at=:n WHERE id=:j"),
                          {"p": clean_text(body.get("phase"), 200), "n": now, "j": a["job_id"]})
            if body.get("log") is not None:
                log = str(body.get("log") or "")[-int(self.s.tts_log_tail_chars):]
                c.execute(text("UPDATE tts_jobs SET log=:l, updated_at=:n WHERE id=:j"),
                          {"l": log, "n": now, "j": a["job_id"]})
            for item in body.get("outputs") or []:
                self._upsert_output(c, job, item, now)
            return {"ok": True}

    def finish(self, action_id: str, boot_id: str, body: dict) -> dict:
        self._ensure_ready()
        action_id, boot_id = validate_id(action_id, "动作编号"), validate_boot(boot_id)
        status = body.get("status")
        if status not in TERMINAL_FINISH:
            raise TtsError(422, "invalid_status", "结束状态不合法")
        error = clean_text(body.get("error"), 2000, fallback="") or None
        now = self.now()
        with self.engine.begin() as c:
            row = c.execute(text("SELECT * FROM tts_actions WHERE id=:a"), {"a": action_id}).first()
            if row is None:
                raise TtsError(404, "action_not_found", "动作不存在")
            a = row._mapping
            if a["status"] == "done":
                return {"ok": True, "idempotent": True}
            if a["status"] != "claimed" or a["boot_id"] != boot_id or a["lease_until"] <= now:
                raise TtsError(409, "action_lease_lost", "动作租约已失效")
            if a["type"] == "job" and a["job_id"]:
                job = self._job_by_id(c, a["job_id"])
                for item in body.get("outputs") or []:
                    self._upsert_output(c, job, item, now)
                jm = job._mapping
                disk = body.get("disk_bytes")
                if jm["kind"] == "train" and type(disk) is int and 0 <= disk <= 1 << 52:
                    c.execute(text("UPDATE tts_jobs SET disk_bytes=:d WHERE id=:j"), {"d": disk, "j": jm["id"]})
                if (status == "succeeded" and jm["kind"] == "register_checkpoint" and
                        any(item.get("name") == "cleanup.json" for item in body.get("outputs") or [])):
                    params = self._loads(jm["params_json"], {})
                    for deleted in params.get("cleanup_ids", []):
                        c.execute(text("DELETE FROM tts_files WHERE id=:f AND task_id=:t"),
                                  {"f": deleted, "t": jm["task_id"]})
                        self._staging_path(jm["task_id"], deleted).unlink(missing_ok=True)
                self._finish_job(c, job, status, error, now)
            elif a["type"] == "model_download":
                row = c.execute(text("SELECT * FROM tts_downloads WHERE action_id=:a"),
                                {"a": action_id}).first()
                if row is not None:
                    downloaded = body.get("downloaded_bytes")
                    total = body.get("total_bytes")
                    if type(downloaded) is not int or downloaded < 0:
                        downloaded = int(row._mapping["downloaded_bytes"] or 0)
                    if type(total) is not int or total <= 0:
                        total = row._mapping["total_bytes"]
                    if status == "succeeded":
                        c.execute(text(
                            "UPDATE tts_downloads SET status='done', downloaded_bytes=:d,"
                            " total_bytes=COALESCE(:t,total_bytes), error=NULL, done_at=:n,"
                            " updated_at=:n WHERE id=:i"),
                            {"d": downloaded, "t": total, "n": now, "i": row._mapping["id"]})
                    else:
                        c.execute(text(
                            "UPDATE tts_downloads SET status='error', downloaded_bytes=:d,"
                            " total_bytes=COALESCE(:t,total_bytes), error=:e, done_at=:n,"
                            " updated_at=:n WHERE id=:i"),
                            {"d": downloaded, "t": total, "e": error or "模型下载失败",
                             "n": now, "i": row._mapping["id"]})
            elif a["type"] == "task" and status != "succeeded":
                c.execute(text("UPDATE tts_tasks SET error=:e, updated_at=:n WHERE id=:t"),
                          {"e": error or "Windows 任务目录创建失败", "n": now, "t": a["task_id"]})
            elif a["type"] == "upload" and a["file_id"]:
                if status == "succeeded":
                    path = body.get("path")
                    safe = safe_rel_path(path)
                    frow = self._file_by_id(c, a["file_id"], allow_deleting=True)
                    if frow._mapping["kind"] == "input" and not safe.startswith("input/"):
                        raise TtsError(422, "invalid_path", "输入文件必须位于 input/ 下")
                    m = frow._mapping
                    self._stage_file(m["task_id"], m["id"]).unlink(missing_ok=True)
                    c.execute(text("UPDATE tts_files SET path=:p, ready=1, staged=0, staged_at=NULL,"
                                   " transfer_error=NULL, updated_at=:n WHERE id=:f"),
                              {"p": safe, "n": now, "f": a["file_id"]})
                else:
                    c.execute(text("UPDATE tts_files SET transfer_error=:e, updated_at=:n WHERE id=:f"),
                              {"e": error or "同步到 Windows 失败", "n": now, "f": a["file_id"]})
            elif a["type"] == "restore" and a["file_id"]:
                if status == "succeeded":
                    if body.get("path") is not None:
                        safe = safe_rel_path(body.get("path"))
                        c.execute(text("UPDATE tts_files SET path=:p, transfer_error=NULL, updated_at=:n"
                                       " WHERE id=:f"), {"p": safe, "n": now, "f": a["file_id"]})
                else:
                    c.execute(text("UPDATE tts_files SET transfer_error=:e, updated_at=:n WHERE id=:f"),
                              {"e": error or "恢复传输失败", "n": now, "f": a["file_id"]})
            elif a["type"] == "register" and a["job_id"]:
                if status == "succeeded":
                    c.execute(text("UPDATE tts_jobs SET registered_at=:n, register_error=NULL, updated_at=:n"
                                   " WHERE id=:j"), {"n": now, "j": a["job_id"]})
                else:
                    c.execute(text("UPDATE tts_jobs SET register_error=:e, updated_at=:n WHERE id=:j"),
                              {"e": error or "模型登记失败", "n": now, "j": a["job_id"]})
            elif a["type"] == "delete_file" and a["file_id"]:
                if status == "succeeded":
                    frow = c.execute(text("SELECT task_id FROM tts_files WHERE id=:f"), {"f": a["file_id"]}).first()
                    c.execute(text("DELETE FROM tts_files WHERE id=:f"), {"f": a["file_id"]})
                    c.execute(text("DELETE FROM tts_actions WHERE file_id=:f AND id<>:action AND status IN ('pending','claimed')"),
                              {"f": a["file_id"], "action": action_id})
                    if frow is not None:
                        self._stage_file(frow._mapping["task_id"], a["file_id"]).unlink(missing_ok=True)
                        self._touch_task(c, frow._mapping["task_id"], now)
                else:
                    c.execute(text("UPDATE tts_files SET delete_requested=0, transfer_error=:e, updated_at=:n"
                                   " WHERE id=:f"), {"e": error or "Windows 端删除失败", "n": now, "f": a["file_id"]})
            elif a["type"] == "delete_task" and a["task_id"]:
                if status == "succeeded":
                    c.execute(text("DELETE FROM tts_actions WHERE task_id=:t AND id<>:action AND status IN ('pending','claimed')"),
                              {"t": a["task_id"], "action": action_id})
                    c.execute(text("DELETE FROM tts_tasks WHERE id=:t"), {"t": a["task_id"]})
                    shutil.rmtree(self.staging / a["task_id"], ignore_errors=True)
                else:
                    c.execute(text("UPDATE tts_tasks SET delete_requested=0, error=:e, updated_at=:n WHERE id=:t"),
                              {"e": error or "Windows 端删除失败", "n": now, "t": a["task_id"]})
            c.execute(text("UPDATE tts_actions SET status='done', done_at=:n, updated_at=:n, error=:e"
                           " WHERE id=:a"), {"n": now, "e": error, "a": action_id})
            if a["type"] == "model_download":
                # 当前动作落库为 done 之后再派发下一个，避免唯一索引把它当成仍在排队。
                self._enqueue_next_download(c, now)
            return {"ok": True}

    def inventory(self, boot_id: str, tasks) -> dict:
        """从工作机清单恢复索引：只补缺、不覆盖已有的服务端状态。"""
        self._ensure_ready()
        boot_id = validate_boot(boot_id)
        if not isinstance(tasks, list):
            raise TtsError(422, "invalid_inventory", "清单格式不正确")
        now = self.now()
        counts = {"tasks_added": 0, "files_added": 0, "jobs_added": 0, "skipped": 0}
        with self.engine.begin() as c:
            self._touch_worker(c, boot_id, None, None, now)
            for item in tasks[:1000]:
                try:
                    tid = validate_id(item.get("id"), "任务编号")
                    name = validate_name(item.get("name"), "任务名")
                    created = int(item.get("created_at") or now)
                except (TtsError, TypeError, ValueError, AttributeError):
                    counts["skipped"] += 1
                    continue
                exists = c.execute(text("SELECT 1 FROM tts_tasks WHERE id=:t"), {"t": tid}).first()
                if exists is None:
                    c.execute(text("INSERT INTO tts_tasks(id,name,status,created_at,updated_at,archived)"
                                   " VALUES(:i,:n,'draft',:c,:u,:a)"),
                              {"i": tid, "n": name, "c": created, "u": now, "a": int(item.get("archived") is True)})
                    counts["tasks_added"] += 1
                for f in (item.get("files") or [])[:SNAPSHOT_MAX_FILES]:
                    try:
                        info = self._inventory_file(f, tid)
                    except (TtsError, TypeError, ValueError, AttributeError):
                        counts["skipped"] += 1
                        continue
                    if c.execute(text("SELECT 1 FROM tts_files WHERE id=:f"), {"f": info["id"]}).first() is None:
                        c.execute(text(
                            "INSERT INTO tts_files(id,task_id,name,path,size,sha256,ready,kind,job_id,"
                            "staged,created_at,updated_at,duration_seconds) VALUES(:i,:t,:n,:p,:s,:h,:r,:k,:j,0,:c,:u,:d)"),
                            {**info, "t": tid, "c": now, "u": now})
                        counts["files_added"] += 1
                for j in (item.get("jobs") or [])[:200]:
                    try:
                        info = self._inventory_job(j, tid)
                    except (TtsError, TypeError, ValueError, AttributeError):
                        counts["skipped"] += 1
                        continue
                    existing = c.execute(text("SELECT * FROM tts_jobs WHERE id=:j"), {"j": info["id"]}).first()
                    if existing is not None:
                        continue
                    c.execute(text(
                        "INSERT INTO tts_jobs(id,task_id,kind,status,progress,phase,created_at,started_at,"
                        "ended_at,error,params_json,input_ids,log,updated_at,disk_bytes) VALUES(:i,:t,:k,:s,:p,:ph,:c,"
                        ":st,:en,:e,:pa,:ins,:log,:u,:disk)"),
                        {**info, "t": tid, "u": now})
                    counts["jobs_added"] += 1
                # Run/Step/决策只从该项目的 runs/*.json 恢复；服务器已有的 Run 不覆盖。
                for raw_run in (item.get("runs") or [])[:50]:
                    try:
                        self._recover_run(c, tid, raw_run, now)
                    except (TtsError, TypeError, ValueError, KeyError, AttributeError):
                        counts["skipped"] += 1
        return counts

    # ================= 清扫 =================

    def _expire_leases(self, conn, now):
        rows = conn.execute(text(
            "SELECT * FROM tts_actions WHERE status='claimed' AND lease_until<=:n"
        ), {"n": now}).all()
        for row in rows:
            self._expire_action(conn, row._mapping, now)
        return len(rows)

    def sweep(self) -> dict:
        """Expire recoverable server copies. The task catalog is permanent."""
        out = {"leases": 0, "staged": 0, "orphans": 0, "actions": 0}
        if not self.enabled:
            return out
        now = self.now()
        with self.engine.begin() as conn:
            out["leases"] = self._expire_leases(conn, now)
            stale = conn.execute(text(
                "SELECT id,task_id FROM tts_files WHERE ready=1 AND staged=1 AND staged_at<=:cutoff"
            ), {"cutoff": now - self.s.tts_retention_seconds}).all()
            for row in stale:
                self._staging_path(row.task_id, row.id).unlink(missing_ok=True)
                conn.execute(text("UPDATE tts_files SET staged=0, staged_at=NULL WHERE id=:i"), {"i": row.id})
            out["staged"] = len(stale)
            out["actions"] = conn.execute(
                text("DELETE FROM tts_actions WHERE status IN ('done','cancelled') AND done_at<:c"),
                {"c": now - 86400}).rowcount
            conn.execute(text("DELETE FROM tts_workers WHERE last_seen_at<:c"), {"c": now - 30 * 86400})
        out["orphans"] = self._sweep_files(now)
        return out

    # ================= 内部 =================

    def _enqueue(self, c, type_: str, *, task_id=None, file_id=None, job_id=None, name=None, now=None) -> str:
        aid, now = new_id(), (self.now() if now is None else now)
        try:
            c.execute(text(
                "INSERT INTO tts_actions(id,type,task_id,file_id,job_id,name,status,created_at,updated_at)"
                " VALUES(:i,:y,:t,:f,:j,:n,'pending',:now,:now)"),
                {"i": aid, "y": type_, "t": task_id, "f": file_id, "j": job_id, "n": name,
                 "now": now})
        except Exception:
            # 唯一索引挡重复排队：返回已有动作编号，调用方保持幂等
            row = c.execute(text(
                "SELECT id FROM tts_actions WHERE type=:y AND status='pending'"
                " AND IFNULL(task_id,'')=:t AND IFNULL(file_id,'')=:f AND IFNULL(job_id,'')=:j"),
                {"y": type_, "t": task_id or "", "f": file_id or "", "j": job_id or ""}).first()
            if row is None:
                raise
            return row._mapping["id"]
        return aid

    def _action_json(self, c, row) -> dict:
        m = row._mapping
        out = {"id": m["id"], "type": m["type"], "task": None}
        if m["task_id"]:
            task = c.execute(text("SELECT * FROM tts_tasks WHERE id=:t"), {"t": m["task_id"]}).first()
            out["task"] = self._task_json(c, task, include_deleting=True) if task is not None else None
        if m["file_id"]:
            f = c.execute(text("SELECT * FROM tts_files WHERE id=:f"), {"f": m["file_id"]}).first()
            if f is not None:
                out["file"] = self._file_json(f)
        if m["job_id"]:
            j = c.execute(text("SELECT * FROM tts_jobs WHERE id=:j"), {"j": m["job_id"]}).first()
            if j is not None:
                out["job"] = self._job_json(j)
                if out["job"]["kind"] == "train" and out["job"]["params"].get("_pipeline") is True:
                    out["job"]["transfer_limit_bytes"] = self.s.tts_max_file_bytes
        if m["name"]:
            out["name"] = m["name"]
        return out

    def _download_event(self, c, action, body: dict, now: int) -> dict:
        """模型下载的字节进度；只接受工作机实测数字，不推算百分比。"""
        row = c.execute(text("SELECT * FROM tts_downloads WHERE action_id=:a"),
                        {"a": action["id"]}).first()
        if row is None:
            raise TtsError(409, "invalid_action", "下载队列里没有这个动作")
        status = body.get("status")
        if status is not None:
            if status not in ("downloading", "validating"):
                raise TtsError(422, "invalid_status", "下载事件状态不合法")
            c.execute(text("UPDATE tts_downloads SET status=:s, updated_at=:n WHERE id=:i"),
                      {"s": status, "n": now, "i": row._mapping["id"]})
        downloaded = body.get("downloaded_bytes")
        total = body.get("total_bytes")
        if downloaded is not None:
            if type(downloaded) is not int or downloaded < 0:
                raise TtsError(422, "invalid_progress", "下载字节数不合法")
            c.execute(text("UPDATE tts_downloads SET downloaded_bytes=:d, updated_at=:n WHERE id=:i"),
                      {"d": downloaded, "n": now, "i": row._mapping["id"]})
        if total is not None:
            if type(total) is not int or total <= 0:
                raise TtsError(422, "invalid_progress", "总字节数不合法")
            if downloaded is not None and type(downloaded) is int and downloaded > total:
                raise TtsError(422, "invalid_progress", "已下载字节数超过总大小")
            c.execute(text("UPDATE tts_downloads SET total_bytes=:t, updated_at=:n WHERE id=:i"),
                      {"t": total, "n": now, "i": row._mapping["id"]})
        return {"ok": True}

    def _claim_owned(self, c, action_id: str, boot_id: str, now: int):
        row = c.execute(text("SELECT * FROM tts_actions WHERE id=:a"), {"a": action_id}).first()
        if row is None:
            raise TtsError(404, "action_not_found", "动作不存在")
        m = row._mapping
        if m["status"] != "claimed" or m["boot_id"] != boot_id or m["lease_until"] <= now:
            raise TtsError(409, "action_lease_lost", "动作不属于当前工作机或租约已失效")
        c.execute(text("UPDATE tts_actions SET lease_until=:l, updated_at=:n WHERE id=:a"),
                  {"l": now + self.s.tts_lease_seconds, "n": now, "a": action_id})
        return row

    def _touch_worker(self, c, boot_id: str, gpu, capabilities, now: int) -> None:
        gpu_json = json.dumps(gpu, ensure_ascii=False, sort_keys=True) if gpu is not None else None
        caps_json = json.dumps(capabilities, ensure_ascii=False, sort_keys=True) if capabilities is not None else None
        if caps_json is not None and len(caps_json) > 65536:
            raise TtsError(413, "capabilities_too_large", "能力清单过大")
        c.execute(text(
            "INSERT INTO tts_workers(boot_id,gpu_json,capabilities_json,last_seen_at,created_at,updated_at)"
            " VALUES(:b,:g,:c,:n,:n,:n)"
            " ON CONFLICT(boot_id) DO UPDATE SET last_seen_at=:n, updated_at=:n,"
            " gpu_json=COALESCE(:g,gpu_json), capabilities_json=COALESCE(:c,capabilities_json)"),
            {"b": boot_id, "g": gpu_json, "c": caps_json, "n": now})

    def _reconcile(self, c, boot_id: str, now: int) -> None:
        """处理别的 boot 留下的动作和本 boot 超时的租约：作业中断，其余动作重排队。"""
        rows = c.execute(text("SELECT * FROM tts_actions WHERE status='claimed'")).all()
        for row in rows:
            m = row._mapping
            if m["boot_id"] == boot_id and m["lease_until"] is not None and int(m["lease_until"]) > now:
                continue
            self._expire_action(c, m, now)

    def _expire_action(self, c, m, now: int) -> None:
        if m["type"] == "model_download":
            row = c.execute(text("SELECT * FROM tts_downloads WHERE action_id=:a"),
                            {"a": m["id"]}).first()
            if row is not None:
                if int(m["attempts"] or 0) >= DOWNLOAD_MAX_ATTEMPTS:
                    message = "下载多次中断，已停止自动重试；可在模型库里重新点击下载"
                    c.execute(text(
                        "UPDATE tts_downloads SET status='error', error=:e, done_at=:n,"
                        " action_id=NULL, worker_boot=NULL, lease_until=NULL, updated_at=:n"
                        " WHERE id=:i"), {"e": message, "n": now, "i": row._mapping["id"]})
                    c.execute(text("UPDATE tts_actions SET status='done', done_at=:n, updated_at=:n,"
                                   " error=:e WHERE id=:a"),
                              {"n": now, "e": message, "a": m["id"]})
                    self._enqueue_next_download(c, now)
                    return
                c.execute(text(
                    "UPDATE tts_downloads SET status='queued', action_id=NULL, worker_boot=NULL,"
                    " lease_until=NULL, updated_at=:n WHERE id=:i"),
                    {"n": now, "i": row._mapping["id"]})
        if m["type"] == "job" and m["job_id"]:
            job = c.execute(text("SELECT status FROM tts_jobs WHERE id=:j"), {"j": m["job_id"]}).first()
            if job is not None and job._mapping["status"] in JOB_ACTIVE:
                c.execute(text("UPDATE tts_jobs SET status='interrupted', ended_at=:n, updated_at=:n,"
                               " phase='已中断', error=COALESCE(error,:e) WHERE id=:j"),
                          {"n": now, "e": "Windows 工作机离线或租约超时，作业已中断", "j": m["job_id"]})
                self._sync_run_after_job(c, m["job_id"], "interrupted", now)
            c.execute(text("UPDATE tts_actions SET status='done', done_at=:n, updated_at=:n,"
                           " error=COALESCE(error,'租约超时') WHERE id=:a"), {"n": now, "a": m["id"]})
            return
        # 上传/恢复/登记/删除这类动作可安全重试，回到待领取
        c.execute(text("UPDATE tts_actions SET status='pending', boot_id=NULL, lease_until=NULL,"
                       " updated_at=:n WHERE id=:a"), {"n": now, "a": m["id"]})

    def _finish_job(self, c, job, status: str, error: str | None, now: int) -> None:
        m = job._mapping
        if m["status"] in JOB_TERMINAL:
            return
        progress = 100 if status == "succeeded" else m["progress"]
        phase = {"succeeded": "已完成", "failed": "失败", "cancelled": "已取消",
                 "interrupted": "已中断"}[status]
        c.execute(text(
            "UPDATE tts_jobs SET status=:s, progress=:p, phase=:ph, ended_at=:n, updated_at=:n,"
            " error=CASE WHEN :s='succeeded' THEN error ELSE COALESCE(:e,error) END WHERE id=:j"),
            {"s": status, "p": progress, "ph": phase, "n": now, "e": error, "j": m["id"]})
        self._touch_task(c, m["task_id"], now)
        self._sync_run_after_job(c, m["id"], status, now)

    def _upsert_output(self, c, job, item, now: int) -> None:
        if not isinstance(item, dict):
            raise TtsError(422, "invalid_output", "产物信息格式不正确")
        fid = validate_id(item.get("id"), "产物编号")
        name = validate_name(item.get("name"), "产物名")
        size = item.get("size")
        jm = job._mapping
        is_checkpoint = (jm["kind"] == "train" and self._loads(jm["params_json"], {}).get("_pipeline")
                         and Path(name).suffix.lower() in {".pth", ".index"})
        limit = max(self.s.tts_max_file_bytes, TRAIN_FILE_LIMIT) if is_checkpoint else self.s.tts_max_file_bytes
        if type(size) is not int or not 0 <= size <= limit:
            raise TtsError(422, "invalid_size", "产物大小不合法")
        sha = validate_sha(item.get("sha256"))
        path = safe_rel_path(item.get("path"), job_id=jm["id"])
        ready = True if item.get("ready") is None else bool(item.get("ready"))
        duration = item.get("duration_seconds")
        if type(duration) not in (int, float) or not 0 < duration <= 86400:
            duration = None
        existing = c.execute(text("SELECT * FROM tts_files WHERE id=:f"), {"f": fid}).first()
        if existing is None:
            c.execute(text(
                "INSERT INTO tts_files(id,task_id,name,path,size,sha256,ready,kind,job_id,staged,"
                "created_at,updated_at,duration_seconds) VALUES(:i,:t,:n,:p,:s,:h,:r,'output',:j,0,:now,:now,:d)"),
                {"i": fid, "t": jm["task_id"], "n": name, "p": path, "s": size, "h": sha,
                 "r": 1 if ready else 0, "j": jm["id"], "now": now, "d": duration})
            return
        em = existing._mapping
        if em["job_id"] != jm["id"]:
            raise TtsError(409, "output_conflict", "产物编号已被其他作业占用")
        if em["staged"] and (int(em["size"] or 0) != size or em["sha256"] != sha or em["path"] != path):
            raise TtsError(409, "output_conflict", "已缓存的产物不能被覆盖")
        c.execute(text("UPDATE tts_files SET name=:n, path=:p, size=:s, sha256=:h, ready=:r, updated_at=:u, duration_seconds=COALESCE(:d,duration_seconds)"
                       " WHERE id=:f"),
                  {"n": name, "p": path, "s": size, "h": sha, "r": 1 if ready else 0,
                   "u": now, "f": fid, "d": duration})

    def _inventory_file(self, item, task_id: str) -> dict:
        if not isinstance(item, dict):
            raise TtsError(422, "invalid_file", "文件清单格式不正确")
        fid = validate_id(item.get("id"), "文件编号")
        kind = item.get("kind")
        if kind not in FILE_KINDS:
            kind = "output" if item.get("job_id") else "input"
        size = item.get("size")
        name = validate_name(item.get("name"), "文件名")
        checkpoint = kind == "output" and Path(name).suffix.lower() in {".pth", ".index"}
        limit = max(self.s.tts_max_file_bytes, TRAIN_FILE_LIMIT) if checkpoint else self.s.tts_max_file_bytes
        if type(size) is not int or not 0 <= size <= limit:
            raise TtsError(422, "invalid_size", "文件大小不合法")
        path = item.get("path")
        path = safe_rel_path(path) if path else (f"input/{fid}" if kind == "input" else None)
        sha = item.get("sha256")
        duration = item.get("duration_seconds")
        return {
            "d": duration if type(duration) in (int, float) and 0 < duration <= 86400 else None,
            "id": fid, "i": fid, "name": name, "n": name, "path": path, "p": path,
            "s": size, "h": validate_sha(sha) if sha else None, "r": 1 if item.get("ready") else 0,
            "k": kind, "j": validate_id(item.get("job_id"), "作业编号") if item.get("job_id") else None,
        }

    def _inventory_job(self, item, task_id: str) -> dict:
        if not isinstance(item, dict):
            raise TtsError(422, "invalid_job", "作业清单格式不正确")
        jid = validate_id(item.get("id"), "作业编号")
        kind = item.get("kind")
        # 流水线步骤作业与历史 separate/convert/train 共用一张表；恢复时都保留。
        if kind not in _PARAM_MODELS and kind not in PIPELINE_KINDS:
            raise TtsError(422, "invalid_kind", "作业类型不合法")
        status = item.get("status")
        if status not in JOB_STATUSES:
            raise TtsError(422, "invalid_status", "作业状态不合法")
        if status not in JOB_TERMINAL:
            item = dict(item, phase="已中断", error="从 Windows 清单恢复，旧作业不会重新执行",
                        ended_at=self.now())
            status = "interrupted"
        params = item.get("params") or {}
        input_ids = item.get("input_ids") or []
        if not isinstance(params, dict) or not isinstance(input_ids, list):
            raise TtsError(422, "invalid_inventory", "作业清单格式不正确")
        for fid in input_ids[:SNAPSHOT_MAX_FILES]:
            validate_id(fid, "输入编号")
        progress = item.get("progress")
        if progress is not None and (not isinstance(progress, int) or not 0 <= progress <= 100):
            progress = None
        log = str(item.get("log") or "")[-int(self.s.tts_log_tail_chars):]
        disk_bytes = item.get("disk_bytes")
        return {
            "disk": disk_bytes if type(disk_bytes) is int and 0 <= disk_bytes <= 1 << 52 else None,
            "id": jid, "status": status,
            "i": jid, "k": kind, "s": status, "p": progress,
            "ph": clean_text(item.get("phase"), 200) or None,
            "c": int(item.get("created_at") or self.now()),
            "st": item.get("started_at"), "en": item.get("ended_at"),
            "e": clean_text(item.get("error"), 2000) or None,
            "pa": json.dumps(params, ensure_ascii=False, sort_keys=True)[:20000],
            "ins": json.dumps([validate_id(x, "输入编号") for x in input_ids], ensure_ascii=False),
            "log": log,
        }

    def _stage_file(self, task_id: str, file_id: str) -> Path:
        try:
            return self._staging_path(task_id, file_id)
        except TtsError:
            return Path("/nonexistent")

    def _sweep_files(self, now: int) -> int:
        """删掉不在库里的暂存文件 / 残缺 .part；同时把盘上已不存在的文件标回未暂存。"""
        orphans = 0
        if not self.staging.exists():
            return 0
        with self.engine.begin() as c:
            staged = {r._mapping["id"] for r in c.execute(text("SELECT id FROM tts_files WHERE staged=1")).all()}
            for f in self.staging.rglob("*"):
                if not f.is_file():
                    continue
                if f.suffix == ".part":
                    if now - int(f.stat().st_mtime) > 3600:
                        f.unlink(missing_ok=True)
                        orphans += 1
                    continue
                if f.name not in staged:
                    if now - int(f.stat().st_mtime) > 3600:
                        f.unlink(missing_ok=True)
                        orphans += 1
            for fid in list(staged):
                row = c.execute(text("SELECT task_id FROM tts_files WHERE id=:f"), {"f": fid}).first()
                if row is None:
                    continue
                p = self._staging_path(row._mapping["task_id"], fid)
                if not p.is_file():
                    c.execute(text("UPDATE tts_files SET staged=0, updated_at=:n WHERE id=:f"),
                              {"n": now, "f": fid})
        return orphans
