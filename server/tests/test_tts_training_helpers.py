"""训练（目标 A）纯辅助模块的单元测试：计划、参数、角色、检查点、质检与清理。"""
from __future__ import annotations

import pytest

from getmedia import tts_training as t

JOB = "a" * 32
OTHER_JOB = "b" * 32


def _out(name, size, **extra):
    return {"name": name, "size": size,
            "path": extra.pop("path", f"jobs/{JOB}/output/{name}"), **extra}


def _caps(**over):
    caps = {
        "separation": [
            {"id": "sep-generic", "label": "通用分离", "purpose": "separation"},
            {"id": "sep-karaoke", "label": "去和声", "purpose": "backing"},
            {"id": "sep-reverb", "label": "去混响", "purpose": "reverb"},
            {"id": "sep-denoise", "label": "降噪", "purpose": "denoise"},
        ],
        "pretrained": [
            {"id": "builtin-hifigan-f0-40k", "label": "HiFi-GAN 40k", "sample_rate": 40000,
             "f0": True, "architecture": "HiFi-GAN", "builtin": True,
             "g_present": True, "d_present": True, "compatible": True,
             "files": {"g": "f0G40k.pth", "d": "f0D40k.pth"},
             "directory": "applio/rvc/models/pretraineds/hifi-gan"},
            {"id": "builtin-hifigan-f0-32k", "label": "HiFi-GAN 32k", "sample_rate": 32000,
             "f0": True, "architecture": "HiFi-GAN", "builtin": True,
             "g_present": True, "d_present": True,
             "files": {"g": "f0G32k.pth", "d": "f0D32k.pth"},
             "directory": "applio/rvc/models/pretraineds/hifi-gan"},
            {"id": "builtin-refinegan-f0-32k", "label": "RefineGAN 32k", "sample_rate": 32000,
             "f0": True, "architecture": "RefineGAN", "builtin": True,
             "g_present": True, "d_present": True,
             "files": {"g": "g.pth", "d": "d.pth"},
             "directory": "applio/rvc/models/pretraineds/refinegan/32k"},
            {"id": "builtin-refinegan-f0-24k", "label": "RefineGAN 24k", "sample_rate": 24000,
             "f0": True, "architecture": "RefineGAN", "builtin": True,
             "g_present": True, "d_present": True,
             "files": {"g": "g.pth", "d": "d.pth"},
             "directory": "applio/rvc/models/pretraineds/refinegan/24k"},
            {"id": "broken-g", "label": "缺 G", "sample_rate": 40000, "f0": True,
             "architecture": "HiFi-GAN", "g_present": False, "d_present": True,
             "files": {"g": "f0G40k.pth", "d": "f0D40k.pth"},
             "directory": "applio/rvc/models/pretraineds/hifi-gan"},
            {"id": "no-f0", "label": "无 f0", "sample_rate": 40000, "f0": False,
             "architecture": "HiFi-GAN", "g_present": True, "d_present": True,
             "files": {"g": "g.pth", "d": "d.pth"}, "directory": "x"},
            {"id": "hifigan-48k", "label": "HiFi-GAN 48k", "sample_rate": 48000,
             "f0": True, "architecture": "HiFi-GAN", "g_present": True, "d_present": True,
             "files": {"g": "g.pth", "d": "d.pth"}, "directory": "x"},
            {"id": "mrf-40k", "label": "MRF HiFi-GAN", "sample_rate": 40000,
             "f0": True, "architecture": "MRF HiFi-GAN", "g_present": True, "d_present": True,
             "files": {"g": "g.pth", "d": "d.pth"}, "directory": "x"},
        ],
    }
    caps.update(over)
    return caps


def _train_caps(**over):
    body = {"name": "voice-a", "sample_rate": 40000, "epochs": 20,
            "batch_size": 2, "save_every": 5, "pretrained": "default"}
    body.update(over)
    return t.normalize_train_step_params("train", body)


def _error(code):
    return pytest.raises(t.TrainingError, match=code)


# ---------------- 步骤计划 ----------------

def test_plan_order_and_positions():
    plan = t.train_step_plan()
    assert [row["kind"] for row in plan] == list(t.TRAIN_STEP_ORDER)
    assert [row["position"] for row in plan] == list(range(len(plan)))
    assert all(row["status"] == "pending" for row in plan)
    assert [row["worker"] for row in plan] == [True, True, True, True, True, False,
                                               True, True, False]


def test_plan_default_gates_active():
    plan = t.train_step_plan()
    by_kind = {row["kind"]: row for row in plan}
    assert by_kind["dataset_review"]["gate"] == "active"
    assert by_kind["dataset_review"]["status"] == "pending"
    assert by_kind["checkpoint_compare"]["gate"] == "active"


def test_plan_gate_auto_and_skip_are_distinct():
    auto = {row["kind"]: row for row in t.train_step_plan(
        gates={"dataset_review": False, "checkpoint_compare": False})}
    assert (auto["dataset_review"]["status"], auto["dataset_review"]["decision"],
            auto["dataset_review"]["gate"]) == ("skipped", "auto", "auto")
    assert auto["checkpoint_compare"]["decision"] == "auto"
    assert "未经试听挑选" in auto["checkpoint_compare"]["reason"]

    skip = {row["kind"]: row for row in t.train_step_plan(
        gates={"checkpoint_compare": True}, skip_steps=["checkpoint_compare"])}
    assert (skip["checkpoint_compare"]["status"], skip["checkpoint_compare"]["decision"],
            skip["checkpoint_compare"]["gate"]) == ("skipped", "skip", "skip")


def test_plan_missing_backing_or_reverb_model_skips_with_reason():
    plan = {row["kind"]: row for row in t.train_step_plan(
        has_backing_model=False, has_reverb_model=False)}
    assert plan["remove_backing"]["status"] == "skipped"
    assert "Karaoke" in plan["remove_backing"]["reason"]
    assert plan["remove_reverb"]["status"] == "skipped"
    assert plan["separate_vocals"]["status"] == "pending"


def test_plan_rejects_unknown_gate_and_bad_skip():
    with _error("invalid_gates"):
        t.train_step_plan(gates={"unknown": True})
    with _error("invalid_gates"):
        t.train_step_plan(gates={"dataset_review": "yes"})
    with _error("invalid_skip"):
        t.train_step_plan(skip_steps=["train"])
    with _error("invalid_skip"):
        t.train_step_plan(skip_steps=["preview_clip"])


# ---------------- 训练参数 ----------------

def test_train_defaults_and_batch_is_measured_value():
    params = _train_caps()
    assert params["batch_size"] == t.TRAIN_BATCH_DEFAULT == 2
    assert params["save_every"] == 5
    assert params["pretrained"] == "default"


def test_train_sample_rate_validation():
    assert _train_caps(sample_rate=32000)["sample_rate"] == 32000
    assert _train_caps(sample_rate=48000)["sample_rate"] == 48000
    with _error("rate_not_supported"):
        _train_caps(sample_rate=24000)
    with _error("invalid_params"):
        _train_caps(sample_rate=44100)
    with _error("invalid_params"):
        _train_caps(sample_rate=True)


def test_train_model_name_rules():
    assert _train_caps(name="我的 模型-1_测试·")["name"] == "我的 模型-1_测试·"
    for bad in ("", " 名称", "名称 ", "a/b", "a\\b", "a:b", "CON", "nul.txt", "名字.",
                "名" * 65, "---"):
        with pytest.raises(t.TrainingError):
            _train_caps(name=bad)


def test_train_unknown_keys_and_pretrained_shape():
    with _error("invalid_params"):
        _train_caps(unknown=1)
    assert _train_caps(pretrained="none")["pretrained"] == "none"
    assert _train_caps(pretrained="custom-model.v1")["pretrained"] == "custom-model.v1"
    with _error("invalid_params"):
        _train_caps(pretrained="../evil")
    with _error("invalid_params"):
        _train_caps(pretrained=1)


def test_step_params_reject_unknown_and_bad_shapes():
    with _error("invalid_excluded_ids"):
        t.normalize_train_step_params("dataset_review", {"excluded_ids": ["zz"]})
    with _error("invalid_excluded_ids"):
        t.normalize_train_step_params("dataset_review", {"excluded_ids": [JOB, JOB]})
    assert t.normalize_train_step_params("dataset_review", {"excluded_ids": [JOB]})
    assert t.normalize_train_step_params(
        "checkpoint_compare", {}) == {"checkpoint_id": None, "preview_seconds": 10}
    with _error("invalid_params"):
        t.normalize_train_step_params("checkpoint_compare", {"checkpoint_id": "../x"})
    with _error("invalid_params"):
        t.normalize_train_step_params("checkpoint_compare", {"preview_seconds": 0})
    for kind in ("extract_audio", "prepare_dataset", "register"):
        with _error("invalid_params"):
            t.normalize_train_step_params(kind, {"x": 1})


def test_train_schema_and_pipeline_schema():
    schema = t.train_param_schema(_caps(), step="train")
    by_key = {item["key"]: item for item in schema}
    assert by_key["batch_size"]["default"] == 2
    assert by_key["batch_size"]["max"] == 50
    assert "batch 2" in by_key["batch_size"]["description"]
    assert by_key["pretrained"]["choices"][:2] == ["default", "none"]
    assert "builtin-hifigan-f0-40k" in by_key["pretrained"]["choices"]
    assert "builtin-hifigan-f0-32k" not in by_key["pretrained"]["choices"]
    assert set(t.train_pipeline_schema(_caps())) == {
        "separate_vocals", "remove_backing", "remove_reverb", "dataset_review",
        "train", "checkpoint_compare", "prepare_dataset"}
    for items in t.train_pipeline_schema(_caps()).values():
        for item in items:
            assert {"key", "label", "type", "default", "group", "level", "description"} <= set(item)


# ---------------- 输入 ----------------


# ---------------- 多输入/输出角色 ----------------


# ---------------- 检查点解析与归组 ----------------


# ---------------- 底模 ----------------

def test_pretrained_choices_exact_rate_and_architecture():
    assert t.pretrained_choices(_caps(), 40000) == ["builtin-hifigan-f0-40k"]
    assert t.pretrained_choices(_caps(), 32000) == ["builtin-hifigan-f0-32k"]
    assert t.pretrained_choices(_caps(), 32000, architecture="RefineGAN") == [
        "builtin-refinegan-f0-32k"]
    assert t.pretrained_choices(_caps(), 40000, architecture="MRF HiFi-GAN") == []


def test_pretrained_missing_files_explained_with_name_and_directory():
    summary = t.summarize_pretrained(_caps(), 40000)
    broken = {item["id"]: item for item in summary["missing"]}
    assert broken["broken-g"]["missing_files"] == ["f0G40k.pth"]
    assert broken["broken-g"]["directory"].endswith("hifi-gan")
    assert any("f0G40k.pth" in note for note in summary["notes"])
    assert any("无 f0" in note and "f0 版本" in note for note in summary["notes"])
    assert t.resolve_pretrained("builtin-hifigan-f0-40k", _caps(), 40000)["g"] == "f0G40k.pth"


def test_pretrained_rate_matrix_and_inventory_only():
    summary = t.summarize_pretrained(_caps(), 24000, architecture="RefineGAN")
    assert summary["supported"] is False
    assert any("24 kHz" in note and "库存" in note for note in summary["notes"])
    assert t.explain_pretrained_gap(_caps(), 24000, architecture="RefineGAN")["can_start"] is False
    assert t.summarize_pretrained(_caps(), 32000, architecture="MRF HiFi-GAN")["supported"] is False


def test_pretrained_empty_caps_gives_readable_zero_and_network_notes():
    gap = t.explain_pretrained_gap({}, 40000)
    assert gap["can_start"] is False
    assert "从零训练" in gap["message"]
    assert "不会联网下载" in gap["message"]
    with _error("pretrained_unavailable"):
        t.resolve_pretrained("default", {}, 40000)


def test_resolve_pretrained_default_custom_and_none():
    assert t.resolve_pretrained("default", _caps(), 40000)["id"] == "builtin-hifigan-f0-40k"
    assert t.resolve_pretrained("builtin-hifigan-f0-40k", _caps(), 40000)["mode"] == "pretrained"
    none = t.resolve_pretrained("none", _caps(), 40000)
    assert none["zero_mode"] is True and none["g"] is None
    with _error("pretrained_unavailable"):
        t.resolve_pretrained("builtin-hifigan-f0-32k", _caps(), 40000)


# ---------------- 质检 ----------------

def test_excluded_ids_must_be_subset_and_keep_one():
    clips = ["1" * 32, "2" * 32, "3" * 32]
    assert t.normalize_excluded_ids(["3" * 32, "1" * 32], clips) == ["1" * 32, "3" * 32]
    assert t.normalize_excluded_ids([], clips) == []
    with _error("invalid_excluded_ids"):
        t.normalize_excluded_ids(["4" * 32], clips)
    with _error("invalid_excluded_ids"):
        t.normalize_excluded_ids(["1" * 32, "1" * 32], clips)
    with _error("invalid_excluded_ids"):
        t.normalize_excluded_ids(clips, clips)
    with _error("invalid_excluded_ids"):
        t.normalize_excluded_ids(["zz"], clips)
    with _error("invalid_clips"):
        t.normalize_excluded_ids([], [])


# ---------------- 清理计划 ----------------

def _checkpoint_items():
    return [
        _out("voice_e5_s100.pth", 10, sha256="a" * 64, id="1" * 32),
        _out("voice_e5_s100.index", 20, sha256="b" * 64, id="2" * 32),
        _out("voice_e5_s110.pth", 30, sha256="c" * 64, id="3" * 32),
        _out("voice_e5_s110.index", 40, sha256="d" * 64, id="4" * 32),
    ]


