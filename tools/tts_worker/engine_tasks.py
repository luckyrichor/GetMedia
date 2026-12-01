"""Fixed command lines for the three Windows GPU operations."""
from __future__ import annotations

from pathlib import Path
import shutil
from threading import Event

from .config import WorkerConfig
from .models import ModelRegistry
from .paths import assert_chain_safe, ensure_dir, is_reparse_point
from .process import ProcessResult, ProcessRunner
from .safezip import ZipLimits, extract_zip


AUDIO = frozenset({".wav", ".flac", ".mp3", ".m4a", ".ogg", ".aac", ".opus", ".aiff", ".wma"})
FORMATS = frozenset({"wav", "mp3", "flac", "ogg", "m4a"})
METHODS = frozenset({"rmvpe", "crepe", "fcpe"})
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

    def run(arguments, phase, bounds, *, cwd=None, extra=None, total_epochs=None):
        if cancel.is_set():
            raise JobCancelled("作业已取消")
        low, high = bounds
        report(low if low else None, phase)

        def on_progress(percent, _phase):
            report(None if percent is None else round(low + (high - low) * percent / 100), phase)

        result = ProcessRunner(log_path=log, cancel_event=cancel, phase=phase, total_epochs=total_epochs,
                               progress_callback=on_progress).run(
            arguments, cwd=cwd or config.applio_root, env={**env, **(extra or {})},
            timeout=config.command_timeout)
        if result.cancelled or cancel.is_set():
            raise JobCancelled("作业已取消")
        if not result.ok or any(marker in result.tail for marker in FAILURE_MARKERS):
            raise RuntimeError(explain_failure(phase, result))

    if kind in {"separate", "convert"}:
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
        logs = ensure_dir(folder / "training")
        _copy_reference(config.root, config.applio_root / "logs/reference", logs / "reference")
        rate = params.get("sample_rate", 40000)
        if rate not in (32000, 40000, 48000):
            raise ValueError("采样率不受支持")
        train_opts = [*command, "-c", f"INDEX_ENTRY = {INDEX_ENTRY!r}\n{TRAIN_ENTRY}",
                      "train", "--model-name", "voice", "--sample-rate", str(rate)]
        pretrained = params.get("pretrained", "default")
        if pretrained == "none":
            train_opts += ["--no-pretrained"]
        elif pretrained != "default":
            base = models.resolve_pretrained(pretrained)
            if int(base["sample_rate"]) != rate:
                raise ValueError("底模与训练采样率不同")
            train_opts += ["--pretrained", "--custom-pretrained",
                           "--g-pretrained-path", str(base["g_path"]),
                           "--d-pretrained-path", str(base["d_path"])]
        else:
            models_dir = config.applio_root / "rvc/models/pretraineds/hifi-gan"
            for label in ("G", "D"):
                checkpoint = models_dir / f"f0{label}{rate // 1000}k.pth"
                assert_chain_safe(config.root, checkpoint)
                if not checkpoint.is_file():
                    raise ValueError("Applio 目录缺少该采样率的默认底模")
            train_opts += ["--pretrained"]
        extra = {"APPLIO_LOGS_DIR": str(logs)}
        common = ["--model-name", "voice", "--sample-rate", str(rate), "--cpu-cores", str(config.cpu_cores)]
        run([*app_command, "preprocess", *common, "--dataset-path", str(dataset)],
            "数据预处理", (0, 12), extra=extra)
        run([*app_command, "extract", *common, "--gpu", "0", "--f0-method", "rmvpe"],
            "特征提取", (12, 32), extra=extra)
        epochs = _number(params, "epochs", 20, 1, 10000, int)
        interval = min(int(epochs), int(_number(params, "save_every", 5, 1, 100, int)))
        run([*train_opts, "--gpu", "0", "--total-epoch", epochs, "--save-every-epoch", str(interval),
             "--batch-size", _number(params, "batch_size", 2, 1, 16, int),
             "--save-every-weights", "--checkpointing"], "训练模型", (32, 96),
            extra=extra, total_epochs=int(epochs))
        project = logs / "voice"
        exports = list(project.glob("voice_*.pth"))
        if not exports:
            raise RuntimeError("训练未生成可用于推理的模型")
        model = max(exports, key=lambda p: p.stat().st_mtime_ns)
        index = max(project.glob("*.index"), key=lambda p: p.stat().st_mtime_ns, default=None)
        if index is None or not index.stat().st_size:
            raise RuntimeError("训练未生成可用索引")
        assert_chain_safe(config.root, model)
        shutil.copyfile(model, out / "model.pth")
        assert_chain_safe(config.root, index)
        shutil.copyfile(index, out / "model.index")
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
