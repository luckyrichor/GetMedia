"""训练目标的步骤计划、参数白名单和底模兼容规则。"""
from __future__ import annotations

import re
import unicodedata
from typing import Mapping

# ---------- 常量 ----------


#: A 的串行步骤顺序。``register`` 与门控没有 Worker 作业。
TRAIN_STEP_ORDER = (
    "extract_audio",
    "separate_vocals",
    "remove_backing",
    "remove_reverb",
    "prepare_dataset",
    "dataset_review",
    "train",
    "checkpoint_compare",
    "register",
)
TRAIN_KINDS = frozenset(TRAIN_STEP_ORDER)

TRAIN_STEP_LABELS = {
    "extract_audio": "提取音轨",
    "separate_vocals": "分离人声",
    "remove_backing": "去和声",
    "remove_reverb": "去混响",
    "prepare_dataset": "准备数据集",
    "dataset_review": "数据质检",
    "train": "训练模型",
    "checkpoint_compare": "检查点试听",
    "register": "登记模型",
}

#: 没有 Worker 作业的步骤（门控/登记由服务端状态机直接推进）。
TRAIN_GATE_KINDS = frozenset({"dataset_review", "checkpoint_compare"})
TRAIN_NO_WORKER_KINDS = frozenset({"dataset_review", "register"})
TRAIN_GATES = frozenset({"dataset_review", "checkpoint_compare", "preview_clip"})
TRAIN_SKIPPABLE_KINDS = frozenset({"remove_backing", "remove_reverb",
                                   "dataset_review", "checkpoint_compare"})

#: 门控的四种记录状态；``confirm`` 只在用户确认后写入，不在初始计划里出现。

TRAIN_RATES = (32000, 40000, 48000)
#: RefineGAN 的 24 kHz 只做库存展示：训练 CLI 没有 24000 这个选项。
INVENTORY_ONLY_RATES = (24000,)

#: 2026-12-01 只用一份约 34.84 秒的真实音轨实测：batch 2 稳定。
#: 4/8 的最终测量回来前不放开，宁可让页面给出可读提示。
TRAIN_BATCH_DEFAULT = 2
TRAIN_BATCH_MAX = 50
TRAIN_BATCH_NOTE = "40 kHz 短样本实测 batch 2 和 4 均通过，超过 4 可能超出 8 GB 显存"

#: 训练作业的内部开关：强制按阶段保留全部检查点，不做只留最新。
#: 这些键不允许从浏览器传入，由服务端建作业时合并。

TRAIN_EPOCHS_MIN, TRAIN_EPOCHS_MAX = 1, 10000
TRAIN_SAVE_EVERY_MAX = 100
TRAIN_NAME_MAX = 64


#: 明确从零训练才不使用底模；其余情况缺 G/D 一律是可读的阻塞说明。
PRETRAINED_ZERO_NOTE = "只有明确选择从零训练（pretrained=none）时才不使用底模"
PRETRAINED_NETWORK_NOTE = "不会联网下载底模；请检查 Windows 上的文件名与目录"

#: 本次集成确认可用的架构/采样率矩阵。HiFi-GAN 为训练主路径，
#: RefineGAN 32 kHz 可用，24 kHz 仅库存展示，MRF 未开放。
ARCHITECTURE_RATES = {
    "HiFi-GAN": (32000, 40000, 48000),
    "RefineGAN": (24000, 32000),
}
UNSUPPORTED_ARCHITECTURES = frozenset({"MRF HiFi-GAN"})

TRAIN_ENUMS = {
    "vocoder": ("HiFi-GAN", "RefineGAN", "MRF HiFi-GAN"),
    "f0_method": ("rmvpe", "crepe", "fcpe"),
    "cut_preprocess": ("Automatic", "Skip", "Simple"),
    "normalization_mode": ("none", "pre", "post"),
    "chunk_len": tuple(str(i / 2) for i in (6, 1, 2, 3, 4, 5, 7, 8, 9, 10)),
    "overlap_len": ("0.3", "0.0", "0.1", "0.2", "0.4"),
    "index_algorithm": ("Auto", "Faiss", "KMeans"),
}
DATASET_OPTIONS = {
    "clip_seconds": (10.0, 3.0, 60.0, "目标片长", "每段的目标秒数，优先从附近静音处切分"),
    "min_seconds": (1.0, 0.2, 60.0, "最短片长", "短于此值的独立片段排除，原件保留"),
    "silence_threshold_db": (-45.0, -80.0, -10.0, "静音阈值", "低于此 dBFS 的片段视为静音"),
    "normalization_dbfs": (-23.0, -35.0, -10.0, "响度目标", "归一化到此 RMS dBFS，并限制峰值"),
}
TRAIN_FLAGS = {"checkpointing": True, "cache_data_in_gpu": False, "process_effects": False}

_GATE_DEFAULT = {"dataset_review": True, "checkpoint_compare": True, "preview_clip": False}

_TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_ID_RE = re.compile(r"^[0-9a-f]{32}$")

# 两种 Applio/RVC 常见的检查点命名族。解析不出来的一律进 unclassified，
# 不猜、不按“最近修改”自动配对。
# 旧版 Faiss 产物的名字里没有 epoch/step，必须靠 Worker 上报的 hint 才能归组。

_WINDOWS_RESERVED = frozenset({
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
})


class TrainingError(Exception):
    """与 ``TtsError`` 同形状的业务错误；由调用方映射成 HTTP 响应。"""

    def __init__(self, status: int, code: str, detail: str):
        super().__init__(code)
        self.status, self.code, self.detail = status, code, detail

    def as_dict(self) -> dict:
        return {"detail": self.detail, "code": self.code}


# ---------- 步骤计划 ----------

def _require_id(value, field: str = "编号") -> str:
    if not isinstance(value, str) or not _ID_RE.match(value):
        raise TrainingError(422, "invalid_id", f"{field} 必须是 32 位十六进制编号")
    return value


def _require_int(value, field: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TrainingError(422, "invalid_params", f"参数 {field} 类型不正确")
    if not low <= value <= high:
        raise TrainingError(422, "invalid_params", f"参数 {field} 超出允许范围")
    return value


def normalize_train_gates(value) -> dict:
    """校验接口新增的 gates 对象；未知键和错误类型直接拒绝。"""
    if value is None:
        return dict(_GATE_DEFAULT)
    if not isinstance(value, Mapping):
        raise TrainingError(422, "invalid_gates", "门控开关格式不正确")
    unknown = set(value) - TRAIN_GATES
    if unknown:
        raise TrainingError(422, "invalid_gates", "包含不支持的门控开关")
    out = dict(_GATE_DEFAULT)
    for key, item in value.items():
        if not isinstance(item, bool):
            raise TrainingError(422, "invalid_gates", f"门控开关 {key} 必须是布尔值")
        out[key] = item
    return out


def _normalize_skip_steps(value) -> set[str]:
    if value is None:
        return set()
    if not isinstance(value, (list, tuple)):
        raise TrainingError(422, "invalid_skip", "跳过步骤格式不正确")
    out = set()
    for item in value:
        if not isinstance(item, str) or item not in TRAIN_SKIPPABLE_KINDS:
            raise TrainingError(422, "invalid_skip", "只能跳过可选的分离步骤或门控")
        out.add(item)
    return out


def train_step_plan(*, gates=None, skip_steps=(), has_backing_model: bool = True,
                    has_reverb_model: bool = True) -> list[dict]:
    """生成 A 的初始步骤行（交给 ``TtsService`` 落库）。

    每行字段：``kind/position/label/status/decision/gate/worker/params/reason``。
    门控只有三种初始状态：``active``（等用户确认）、``auto``（接口关闭）、
    ``skip``（用户显式跳过）；``confirm`` 在用户确认后由
    ``mark_gate_confirmed`` 写入，不在建 Run 时预置。

    去和声/去混响在正式库缺模型时**跳过并说明原因**，不拿近似模型顶替。
    """
    normalized_gates = normalize_train_gates(gates)
    skip = _normalize_skip_steps(skip_steps)

    rows: list[dict] = []
    for position, kind in enumerate(TRAIN_STEP_ORDER):
        status, decision, gate_state, reason = "pending", None, None, None
        if kind in ("remove_backing", "remove_reverb"):
            have = has_backing_model if kind == "remove_backing" else has_reverb_model
            explicitly = kind in skip
            if not have:
                status, decision = "skipped", "skip"
                reason = ("工作机没有可用于去和声的模型（正式库未提供 Karaoke），"
                          "已跳过该步骤" if kind == "remove_backing" else
                          "工作机没有可用于去混响的模型，已跳过该步骤")
            elif explicitly:
                status, decision = "skipped", "skip"
                reason = "用户选择跳过该步骤"
        elif kind in TRAIN_GATE_KINDS:
            enabled = bool(normalized_gates.get(kind))
            explicitly = kind in skip
            if enabled and not explicitly:
                gate_state = "active"
            elif explicitly:
                status, decision, gate_state = "skipped", "skip", "skip"
                reason = ("用户跳过检查点试听，直接登记最后一个完整检查点；"
                          "所有文件保留，登记结果标注未经试听挑选"
                          if kind == "checkpoint_compare" else
                          "用户跳过数据质检，所有片段保留")
            else:
                status, decision, gate_state = "skipped", "auto", "auto"
                reason = ("接口关闭检查点试听，直接登记最后一个完整检查点；"
                          "所有文件保留，登记结果标注未经试听挑选"
                          if kind == "checkpoint_compare" else
                          "接口关闭数据质检，所有片段保留")
        rows.append({
            "kind": kind,
            "position": position,
            "label": TRAIN_STEP_LABELS[kind],
            "status": status,
            "decision": decision,
            "gate": gate_state,
            "worker": kind not in TRAIN_NO_WORKER_KINDS,
            "params": {},
            "reason": reason,
        })
    return rows


# ---------- 参数 schema 与严格校验 ----------

def _caps_list(caps, key: str) -> list:
    value = (caps or {}).get(key) if isinstance(caps, Mapping) else None
    return value if isinstance(value, list) else []


def _purpose_alias(value: str) -> str:
    return {
        "separate": "separation", "separation": "separation", "separate_vocals": "separation",
        "backing": "backing", "remove_backing": "backing",
        "reverb": "reverb", "dereverb": "reverb", "remove_reverb": "reverb",
    }.get(value.strip().lower(), value.strip().lower())


def separation_choices(caps, purpose: str) -> list[str]:
    """按用途筛分离模型；调用方可传入 ``tts._separation_choices`` 的结果覆盖。"""
    out = []
    for entry in _caps_list(caps, "separation"):
        if not isinstance(entry, Mapping):
            continue
        model_id = entry.get("id")
        if not isinstance(model_id, str) or not _TOKEN_RE.match(model_id):
            continue
        raw = entry.get("purpose")
        if isinstance(raw, str) and raw.strip():
            if _purpose_alias(raw) != purpose:
                continue
        else:
            label = str(entry.get("label") or "").casefold()
            if purpose != "separation" or any(
                word in label for word in
                ("inst_", "instrumental", "karaoke", "deecho", "dereverb", "denoise")
            ):
                continue
        out.append(model_id)
    return out


def _entry_architecture(entry: Mapping) -> str:
    value = entry.get("architecture")
    if isinstance(value, str) and value.strip():
        return value.strip()
    text = f"{entry.get('id','')} {entry.get('label','')}".casefold()
    if "refinegan" in text:
        return "RefineGAN"
    if "mrf" in text:
        return "MRF HiFi-GAN"
    if "hifi" in text:
        return "HiFi-GAN"
    return ""


def _entry_complete(entry: Mapping) -> bool:
    return bool(entry.get("g_present", True) and entry.get("d_present", True)
                and entry.get("compatible", True) and entry.get("available", True))


def _missing_files(entry: Mapping) -> list[str]:
    files = entry.get("files") if isinstance(entry.get("files"), Mapping) else {}
    missing = []
    if not entry.get("g_present", True):
        missing.append(str(files.get("g") or "g.pth"))
    if not entry.get("d_present", True):
        missing.append(str(files.get("d") or "d.pth"))
    return missing


def pretrained_choices(caps, sample_rate: int, *, architecture: str = "HiFi-GAN",
                       f0_required: bool = True) -> list[str]:
    """当前采样率 + 架构下 G/D 完整、可用的底模 ID（不再含 default/none）。"""
    if not _architecture_status(architecture, sample_rate)[0]:
        return []
    out = []
    for entry in _caps_list(caps, "pretrained"):
        if not isinstance(entry, Mapping) or not _entry_complete(entry):
            continue
        entry_id = entry.get("id")
        if entry_id in ("default", "none") or not isinstance(entry_id, str):
            continue
        if int(entry.get("sample_rate") or 0) != sample_rate:
            continue
        if architecture and _entry_architecture(entry) != architecture:
            continue
        if f0_required and not bool(entry.get("f0")):
            continue
        out.append(entry_id)
    return out


def _schema_item(key, label, type_, default, *, group, level="common", description,
                 minimum=None, maximum=None, choices=None, step=None) -> dict:
    item = {"key": key, "label": label, "type": type_, "default": default,
            "group": group, "level": level, "description": description}
    if step:
        item["step"] = step
    if minimum is not None:
        item["min"] = minimum
    if maximum is not None:
        item["max"] = maximum
    if choices is not None:
        item["choices"] = list(choices)
    return item


def train_param_schema(caps=None, *, step: str = "train", sample_rate: int = 40000,
                       architecture: str = "HiFi-GAN") -> list[dict]:
    """页面参数描述；与 ``tts.pipeline_schema`` 的字段形状一致。"""
    if step not in TRAIN_KINDS:
        raise TrainingError(422, "invalid_kind", "不支持的训练步骤")
    if step == "train":
        rate_choices = [str(rate) for rate in TRAIN_RATES]
        return [
            _schema_item("name", "模型名", "string", "", group="模型", level="common",
                         description="登记到模型库时使用的名字，不含路径"),
            _schema_item("sample_rate", "采样率", "select", "40000", group="模型",
                         level="common", choices=rate_choices,
                         description="只支持 32/40/48 kHz；24 kHz 仅在库存中展示"),
            _schema_item("epochs", "训练轮数", "integer", 20, group="训练",
                         level="common", minimum=TRAIN_EPOCHS_MIN, maximum=TRAIN_EPOCHS_MAX,
                         description="总训练轮数"),
            _schema_item("batch_size", "批大小", "integer", TRAIN_BATCH_DEFAULT, group="训练",
                         level="advanced", minimum=1, maximum=TRAIN_BATCH_MAX,
                         description=TRAIN_BATCH_NOTE),
            _schema_item("save_every", "保存间隔", "integer", 5, group="训练",
                         level="advanced", minimum=1, maximum=TRAIN_SAVE_EVERY_MAX,
                         description="每多少轮保存一次检查点；不能超过训练轮数"),
            _schema_item("pretrained", "底模", "select", "default", group="底模",
                         level="common",
                         choices=["default", "none"] + pretrained_choices(
                             caps, sample_rate, architecture=architecture),
                         description="自动使用同采样率同架构的完整 G/D，可明确选择从零训练"),
            *[_schema_item(key, label, "select", TRAIN_ENUMS[key][0], group=group, level="advanced",
                          choices=list(TRAIN_ENUMS[key]), description=description)
              for key, label, group, description in (
                  ("vocoder", "声码器", "模型", "声码器必须与底模的架构一致"),
                  ("f0_method", "音高提取", "特征", "从训练片段提取基频的算法"),
                  ("cut_preprocess", "二次切片", "预处理", "由 Applio 再次切分已质检的片段"),
                  ("normalization_mode", "归一化时机", "预处理", "在 Applio 过滤前或过滤后做归一化"),
                  ("chunk_len", "二次切片秒数", "预处理", "Simple 切片时的片段长度"),
                  ("overlap_len", "切片重叠秒数", "预处理", "Simple 切片时两段的重叠长度"),
                  ("index_algorithm", "索引算法", "训练", "转换时用于检索相近音色特征"),
              )],
            *[_schema_item(key, label, "boolean", TRAIN_FLAGS[key], group="训练", level="advanced",
                          description=description)
              for key, label, description in (
                  ("checkpointing", "节省显存", "用更多重算开销降低训练显存峰值"),
                  ("cache_data_in_gpu", "显存缓存数据", "可能超出 8 GB 显存，默认关闭"),
                  ("process_effects", "关闭预处理滤镜", "按 Applio 选项保留原始动态"),
              )],
            _schema_item("include_mutes", "静音样本数", "integer", 2, group="特征",
                         level="advanced", minimum=0, maximum=10, description="Applio 用于校准的静音参考"),
        ]
    if step in ("separate_vocals", "remove_backing", "remove_reverb"):
        purpose = {"separate_vocals": "separation", "remove_backing": "backing",
                   "remove_reverb": "reverb"}[step]
        choices = separation_choices(caps, purpose)
        return [_schema_item("model", "分离模型", "model", choices[0] if choices else "",
                             group="模型", description="从工作机已就绪的模型中选择；页面不传路径",
                             choices=choices)]
    if step == "prepare_dataset":
        return [_schema_item(key, label, "number", default, group="数据集", minimum=low, maximum=high,
                             description=description)
                for key, (default, low, high, label, description) in DATASET_OPTIONS.items()]
    if step == "dataset_review":
        return [_schema_item("excluded_ids", "排除的片段", "string", [], group="质检",
                             level="advanced",
                             description="质检只排除这些片段，不删除文件；至少保留一条可试听片段")]
    if step == "checkpoint_compare":
        return [
            _schema_item("checkpoint_id", "试听检查点", "model", "", group="检查点",
                         description="从已核实的完整检查点中选择；默认取最后一个完整检查点"),
            _schema_item("preview_seconds", "试听时长", "integer", 10, group="检查点",
                         level="advanced", minimum=1, maximum=120,
                         description="每个检查点生成同一时长的比对稿"),
        ]
    return []


def train_pipeline_schema(caps=None) -> dict:
    """A 的完整页面 schema；只返回真正会执行的步骤。"""
    return {kind: train_param_schema(caps, step=kind) for kind in TRAIN_STEP_ORDER
            if kind not in ("extract_audio", "register")}


def normalize_train_step_params(kind: str, params, caps=None, *, strict: bool = True,
                                sample_rate: int | None = None,
                                separation_choices_override=None) -> dict:
    """严格校验一个 A 步骤的参数；未知键/错误类型/越界一律 422。

    ``strict=False`` 给本次不会执行的步骤用：仍拒绝未知键与错误类型，但不要求
    工作机已经有对应模型。
    """
    if kind not in TRAIN_KINDS:
        raise TrainingError(422, "invalid_kind", "不支持的训练步骤")
    if params is None:
        params = {}
    if not isinstance(params, Mapping):
        raise TrainingError(422, "invalid_params", "参数格式不正确")
    params = dict(params)

    if kind == "train":
        allowed = {"name", "sample_rate", "epochs", "batch_size", "save_every", "pretrained", "include_mutes"}
        allowed.update(TRAIN_ENUMS, TRAIN_FLAGS)
        unknown = set(params) - allowed
        if unknown:
            raise TrainingError(422, "invalid_params", "包含不支持的参数")
        name = _validate_model_name(params.get("name"))
        rate = params.get("sample_rate", sample_rate or 40000)
        rate = _validate_sample_rate(rate)
        epochs = _require_int(params.get("epochs", 20), "epochs",
                              TRAIN_EPOCHS_MIN, TRAIN_EPOCHS_MAX)
        batch = _require_int(params.get("batch_size", TRAIN_BATCH_DEFAULT), "batch_size",
                             1, TRAIN_BATCH_MAX)
        save_every = _require_int(params.get("save_every", 5), "save_every",
                                  1, TRAIN_SAVE_EVERY_MAX)
        if save_every > epochs:
            raise TrainingError(422, "invalid_params", "保存间隔不能超过训练轮数")
        choice = params.get("pretrained", "default")
        if not isinstance(choice, str):
            raise TrainingError(422, "invalid_params", "底模选择格式不正确")
        # 底模本身的可用性由 resolve_pretrained 校验。
        if choice not in ("default", "none") and not _TOKEN_RE.match(choice):
            raise TrainingError(422, "invalid_params", "底模编号不合法")
        settings = {"name": name, "sample_rate": rate, "epochs": epochs,
                    "batch_size": batch, "save_every": save_every, "pretrained": choice}
        for key, options in TRAIN_ENUMS.items():
            selected = params.get(key, options[0])
            if selected not in options:
                raise TrainingError(422, "invalid_params", f"参数 {key} 的选项不合法")
            settings[key] = selected
        for key, default in TRAIN_FLAGS.items():
            enabled = params.get(key, default)
            if not isinstance(enabled, bool):
                raise TrainingError(422, "invalid_params", f"参数 {key} 必须是布尔值")
            settings[key] = enabled
        settings["include_mutes"] = _require_int(params.get("include_mutes", 2), "include_mutes", 0, 10)
        return settings

    if kind in ("separate_vocals", "remove_backing", "remove_reverb"):
        unknown = set(params) - {"model"}
        if unknown:
            raise TrainingError(422, "invalid_params", "包含不支持的参数")
        purpose = {"separate_vocals": "separation", "remove_backing": "backing",
                   "remove_reverb": "reverb"}[kind]
        choices = list(separation_choices_override) if separation_choices_override is not None \
            else separation_choices(caps, purpose)
        model = params.get("model", choices[0] if choices else "")
        if not isinstance(model, str) or (model and not _TOKEN_RE.match(model)):
            raise TrainingError(422, "invalid_params", "分离模型编号不合法")
        if strict:
            if not choices:
                raise TrainingError(422, "model_unavailable", "工作机尚未上报可用的分离模型")
            if model not in choices:
                raise TrainingError(422, "invalid_params", "所选分离模型不在工作机当前可用列表中")
        return {"model": model}

    if kind == "prepare_dataset":
        if set(params) - DATASET_OPTIONS.keys():
            raise TrainingError(422, "invalid_params", "数据整理参数不受支持")
        result = {}
        for key, (default, low, high, _, _) in DATASET_OPTIONS.items():
            value = params.get(key, default)
            if type(value) not in (int, float) or not low <= value <= high:
                raise TrainingError(422, "invalid_params", f"参数 {key} 超出允许范围")
            result[key] = value
        if result["min_seconds"] > result["clip_seconds"]:
            raise TrainingError(422, "invalid_params", "最短片长不能超过目标片长")
        return result
    if kind == "dataset_review":
        unknown = set(params) - {"excluded_ids"}
        if unknown:
            raise TrainingError(422, "invalid_params", "包含不支持的参数")
        # 这里只校验形状；是否属于本次片段由 normalize_excluded_ids 判断。
        return {"excluded_ids": _normalize_id_list(params.get("excluded_ids", []))}

    if kind == "checkpoint_compare":
        unknown = set(params) - {"checkpoint_id", "preview_seconds"}
        if unknown:
            raise TrainingError(422, "invalid_params", "包含不支持的参数")
        checkpoint_id = params.get("checkpoint_id")
        if checkpoint_id is not None:
            if (not isinstance(checkpoint_id, str) or not checkpoint_id
                    or len(checkpoint_id) > 120
                    or any(ch in checkpoint_id for ch in "/\\:\x00")
                    or checkpoint_id != checkpoint_id.strip()):
                raise TrainingError(422, "invalid_params", "检查点编号不合法")
        return {
            "checkpoint_id": checkpoint_id,
            "preview_seconds": _require_int(params.get("preview_seconds", 10),
                                            "preview_seconds", 1, 120),
        }

    # 提取和登记不接收路径或模型文件名。
    if params:
        raise TrainingError(422, "invalid_params", "该步骤不接受参数")
    return {}


def _validate_sample_rate(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TrainingError(422, "invalid_params", "采样率必须是整数")
    if value in INVENTORY_ONLY_RATES:
        raise TrainingError(422, "rate_not_supported",
                            "24 kHz 只在库存中展示，训练 CLI 不支持该采样率")
    if value not in TRAIN_RATES:
        raise TrainingError(422, "invalid_params", "采样率只支持 32/40/48 kHz")
    return value


def _validate_model_name(value) -> str:
    if not isinstance(value, str) or not value:
        raise TrainingError(422, "invalid_model_name", "模型名不能为空")
    if value != value.strip():
        raise TrainingError(422, "invalid_model_name", "模型名首尾不能有空白")
    if value.endswith("."):
        raise TrainingError(422, "invalid_model_name", "模型名不能以点结尾")
    if len(value) > TRAIN_NAME_MAX:
        raise TrainingError(422, "invalid_model_name", "模型名不能超过 64 个字符")
    if value.split(".")[0].upper() in _WINDOWS_RESERVED:
        raise TrainingError(422, "invalid_model_name", "模型名不能使用 Windows 保留名")
    has_text = False
    for ch in value:
        category = unicodedata.category(ch)
        if category[0] in ("L", "N"):
            has_text = True
        elif category[0] == "M" or ch in " -_·・‧•･⋅":
            continue
        else:
            raise TrainingError(422, "invalid_model_name",
                                "模型名只能包含文字、数字、空格、连字符、下划线和中点")
    if not has_text:
        raise TrainingError(422, "invalid_model_name", "模型名不能只有符号或空格")
    return value


# ---------- 质检排除 ----------

def _normalize_id_list(value) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        raise TrainingError(422, "invalid_excluded_ids", "排除片段必须是编号数组")
    out, seen = [], set()
    for item in value:
        try:
            fid = _require_id(item, "片段编号")
        except TrainingError:
            raise TrainingError(422, "invalid_excluded_ids", "排除片段编号不合法") from None
        if fid in seen:
            raise TrainingError(422, "invalid_excluded_ids", "排除片段编号重复")
        seen.add(fid)
        out.append(fid)
    return out


def normalize_excluded_ids(value, clip_ids) -> list[str]:
    """质检排除：必须是本次准备数据集片段 ID 的子集，且不能把片段排除光。"""
    clips = _normalize_id_list(clip_ids)
    if not clips:
        raise TrainingError(422, "invalid_clips", "没有可质检的片段")
    excluded = _normalize_id_list(value)
    unknown = [fid for fid in excluded if fid not in set(clips)]
    if unknown:
        raise TrainingError(422, "invalid_excluded_ids", "排除的片段不属于本次数据集")
    if len(excluded) >= len(clips):
        raise TrainingError(422, "invalid_excluded_ids",
                            "不能排除全部片段，至少保留一条用于试听和训练检查")
    return [fid for fid in clips if fid in set(excluded)]


# ---------- 底模兼容说明 ----------

def _architecture_status(architecture: str, sample_rate: int) -> tuple[bool, str]:
    if architecture in UNSUPPORTED_ARCHITECTURES:
        return False, f"{architecture} 本次集成未开放，不能用于训练"
    rates = ARCHITECTURE_RATES.get(architecture)
    if rates is None:
        return False, f"未知底模架构 {architecture or '（空）'}，不能用于训练"
    if sample_rate in INVENTORY_ONLY_RATES:
        return False, "24 kHz 不在训练 CLI 选项，只在库存中展示"
    if sample_rate not in rates:
        supported = "、".join(f"{rate // 1000} kHz" for rate in rates)
        return False, f"{architecture} 只支持 {supported}，{sample_rate // 1000} kHz 不可用"
    return True, ""


def summarize_pretrained(caps, sample_rate: int, *, architecture: str = "HiFi-GAN",
                         f0_required: bool = True) -> dict:
    """解释同采样率/同架构底模的可用、缺文件与不可用组合。

    返回的 ``missing`` 明确到文件名和目录，``notes`` 供页面直接展示；
    这里不访问网络，也不会把缺失项当成可用。
    """
    if isinstance(sample_rate, bool) or not isinstance(sample_rate, int):
        raise TrainingError(422, "invalid_params", "采样率必须是整数")
    usable, missing, incompatible = [], [], []
    for entry in _caps_list(caps, "pretrained"):
        if not isinstance(entry, Mapping):
            continue
        entry_id = entry.get("id")
        if not isinstance(entry_id, str) or entry_id in ("default", "none"):
            continue
        entry_arch = _entry_architecture(entry)
        entry_rate = int(entry.get("sample_rate") or 0)
        if entry_arch != architecture or entry_rate != sample_rate:
            if entry_arch == architecture and entry_rate in INVENTORY_ONLY_RATES:
                incompatible.append({
                    "id": entry_id, "label": entry.get("label") or entry_id,
                    "sample_rate": entry_rate, "architecture": entry_arch,
                    "reason": "24 kHz 不在训练 CLI 选项，只在库存中展示",
                })
            elif entry_arch == architecture and entry_rate != sample_rate:
                incompatible.append({
                    "id": entry_id, "label": entry.get("label") or entry_id,
                    "sample_rate": entry_rate, "architecture": entry_arch,
                    "reason": f"采样率不是 {sample_rate} Hz",
                })
            continue
        if not _entry_complete(entry):
            missing_files = _missing_files(entry)
            missing.append({
                "id": entry_id, "label": entry.get("label") or entry_id,
                "files": dict(entry.get("files") or {}),
                "missing_files": missing_files,
                "directory": entry.get("directory"),
                "reason": ("G/D 不完整或与当前架构不匹配" if missing_files
                           else "工作机将该底模标记为不可用"),
            })
            continue
        if f0_required and not bool(entry.get("f0")):
            incompatible.append({
                "id": entry_id, "label": entry.get("label") or entry_id,
                "sample_rate": entry_rate, "architecture": entry_arch,
                "reason": "该底模不是 f0 版本，与当前训练流程不匹配",
            })
            continue
        usable.append(entry_id)

    supported, rate_reason = _architecture_status(architecture, sample_rate)
    if not supported:
        usable = []
    notes = []
    if not supported:
        notes.append(rate_reason)
    if missing:
        for item in missing:
            files = "、".join(item["missing_files"])
            location = item.get("directory") or "底模目录"
            if files:
                notes.append(f"{item['label']} 缺少 {files}（目录 {location}），不能选用")
            else:
                notes.append(f"{item['label']} 不可用：{item['reason']}")
    if incompatible and supported:
        for item in incompatible:
            notes.append(f"{item['label']} 不可用：{item['reason']}")
    if not usable and supported:
        notes.append(f"没有 {architecture} {sample_rate} Hz 的完整底模；"
                     f"{PRETRAINED_NETWORK_NOTE}")
    return {
        "architecture": architecture,
        "sample_rate": sample_rate,
        "supported": supported,
        "usable": usable,
        "missing": missing,
        "incompatible": incompatible,
        "notes": notes,
        "zero_mode_note": PRETRAINED_ZERO_NOTE,
        "network_note": PRETRAINED_NETWORK_NOTE,
    }


def explain_pretrained_gap(caps, sample_rate: int, *, architecture: str = "HiFi-GAN",
                           f0_required: bool = True) -> dict:
    """给页面的一行/多行说明；``can_start`` 表示不选 none 也能开始训练。"""
    summary = summarize_pretrained(caps, sample_rate, architecture=architecture,
                                   f0_required=f0_required)
    lines = list(summary["notes"])
    if summary["usable"]:
        lines.insert(0, f"可用的 {architecture} {sample_rate} Hz 底模："
                        + "、".join(summary["usable"]))
    if not lines:
        lines.append(f"工作机尚未上报 {architecture} {sample_rate} Hz 的底模清单")
    lines.append(summary["zero_mode_note"])
    lines.append(summary["network_note"])
    return {**summary, "can_start": bool(summary["usable"]), "message": "\n".join(lines)}


def resolve_pretrained(choice, caps, sample_rate: int, *, architecture: str = "HiFi-GAN",
                       f0_required: bool = True) -> dict:
    """把 ``default`` / ``none`` / 底模 ID 解析成明确的 G/D 来源。

    ``none`` 是唯一允许不用底模的路径，返回里带 ``zero_mode=True`` 供界面标注。
    """
    if not isinstance(choice, str) or not choice:
        raise TrainingError(422, "invalid_params", "底模选择格式不正确")
    summary = summarize_pretrained(caps, sample_rate, architecture=architecture,
                                   f0_required=f0_required)
    if choice == "none":
        return {"mode": "none", "id": None, "g": None, "d": None, "zero_mode": True,
                "note": PRETRAINED_ZERO_NOTE}
    if not summary["supported"]:
        raise TrainingError(422, "pretrained_unavailable", summary["notes"][0]
                            if summary["notes"] else "当前采样率/架构不可用")
    candidates = [entry for entry in _caps_list(caps, "pretrained")
                  if isinstance(entry, Mapping) and entry.get("id") in summary["usable"]]
    if choice == "default":
        selected = next((entry for entry in candidates if entry.get("builtin")), None) \
            or (candidates[0] if candidates else None)
        if selected is None:
            detail = "；".join(summary["notes"]) or "没有可用底模"
            raise TrainingError(422, "pretrained_unavailable",
                                f"没有 {architecture} {sample_rate} Hz 的完整底模：{detail}")
    else:
        selected = next((entry for entry in candidates if entry.get("id") == choice), None)
        if selected is None:
            detail = "；".join(summary["notes"]) or "底模不在当前可用清单"
            raise TrainingError(422, "pretrained_unavailable",
                                f"所选底模不可用：{detail}")
    files = selected.get("files") if isinstance(selected.get("files"), Mapping) else {}
    return {
        "mode": "pretrained",
        "id": selected.get("id"),
        "g": files.get("g"),
        "d": files.get("d"),
        "directory": selected.get("directory"),
        "zero_mode": False,
        "note": f"{selected.get('label') or selected.get('id')}（{architecture} "
                f"{sample_rate} Hz）",
    }
