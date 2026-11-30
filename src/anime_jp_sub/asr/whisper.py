# -*- coding: utf-8 -*-
"""faster-whisper 封装：模型预检（不自动下载）、整批复用实例、热词注入与 CUDA 自动回退。"""

from __future__ import annotations

import ctypes
import dataclasses
import logging
import os
import subprocess
import time
from pathlib import Path
from typing import Any, Callable

from ..core.config import AsrConfig
from ..core.models import JobCancelledError, TranscriptSegment, Word

log = logging.getLogger(__name__)

_MODEL_REPO = "Systran/faster-whisper-large-v3"
_HF_TREE_URL = f"https://huggingface.co/{_MODEL_REPO}/tree/main"
_MIRROR_TREE_URL = f"https://hf-mirror.com/{_MODEL_REPO}/tree/main"
_REQUIRED_FILES = ("model.bin", "config.json", "tokenizer.json", "preprocessor_config.json")
_VOCAB_FILES = ("vocabulary.json", "vocabulary.txt")
_WINDOWS_CUBLAS_DLLS = ("cublas64_12.dll", "cublasLt64_12.dll")


def _fmt_size(size_bytes: int) -> str:
    if size_bytes <= 0:
        return "0 B"
    val = float(size_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if val < 1024.0 or unit == "GB":
            return f"{val:.0f} {unit}" if unit == "B" else f"{val:.1f} {unit}" if unit != "GB" else f"{val:.2f} {unit}"
        val /= 1024.0
    return f"{size_bytes} B"


def inspect_model(model_path: Path) -> dict[str, Any]:
    """逐项核对 Whisper large-v3 必需的 5 个文件，绝不自动下载。"""
    model_path = Path(model_path)
    dir_exists = model_path.is_dir()
    files: list[dict[str, Any]] = []
    missing: list[str] = []

    def _entry(name: str, expected: str, dl_name: str, fp: Path | None) -> dict[str, Any]:
        size = 0
        ok = False
        if fp is not None and fp.is_file():
            try:
                size = fp.stat().st_size
                ok = size > 0
            except OSError:
                size = 0
                ok = False
        return {
            "name": name,
            "expected": expected,
            "ok": ok,
            "size_bytes": size,
            "size_text": _fmt_size(size) if ok else "缺失",
            "download_url_hf": f"https://huggingface.co/{_MODEL_REPO}/resolve/main/{dl_name}",
            "download_url_mirror": f"https://hf-mirror.com/{_MODEL_REPO}/resolve/main/{dl_name}",
        }

    for name in _REQUIRED_FILES:
        fp = (model_path / name) if dir_exists else None
        item = _entry(name, name, name, fp)
        files.append(item)
        if not item["ok"]:
            missing.append(name)

    matched_vocab: Path | None = None
    if dir_exists:
        for v in _VOCAB_FILES:
            cand = model_path / v
            if cand.is_file():
                try:
                    if cand.stat().st_size > 0:
                        matched_vocab = cand
                        break
                except OSError:
                    continue
    vocab_name = matched_vocab.name if matched_vocab else "vocabulary.json"
    vocab_item = _entry(vocab_name, "vocabulary.json", "vocabulary.json", matched_vocab)
    files.append(vocab_item)
    if not vocab_item["ok"]:
        missing.append("vocabulary.json")

    error = ""
    if missing:
        error = (
            f"缺少 Whisper 模型文件（{', '.join(missing)}）\n"
            f"请手动从 HuggingFace（或国内镜像 https://hf-mirror.com）下载 CTranslate2 格式模型：\n"
            f"  仓库：{_MODEL_REPO}\n"
            f"  放到：{model_path}\n"
            f"  必需 5 个文件：model.bin / config.json / tokenizer.json / preprocessor_config.json / vocabulary.json"
        )

    present_count = sum(1 for f in files if f["ok"])
    return {
        "ok": len(missing) == 0,
        "path": str(model_path),
        "dir_exists": dir_exists,
        "repo": _MODEL_REPO,
        "hf_url": _HF_TREE_URL,
        "mirror_url": _MIRROR_TREE_URL,
        "files": files,
        "missing": missing,
        "present_count": present_count,
        "total_count": len(files),
        "error": error,
    }


def check_model(model_path: Path) -> str | None:
    """检查模型目录是否齐全；齐全返回 None，缺失返回给用户看的下载说明（绝不自动下载）。"""
    err = inspect_model(model_path)["error"]
    return err or None


def _query_nvidia_gpu() -> tuple[str, int | None] | None:
    """通过 nvidia-smi 获取首块 NVIDIA 显卡名称和显存（MB），无 N 卡或命令不可用时返回 None。"""
    kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": 2,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        cp = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
            **kwargs,
        )
        if cp.returncode != 0:
            return None
        first = (cp.stdout or "").strip().splitlines()
        if not first:
            return None
        parts = [p.strip() for p in first[0].split(",")]
        name = parts[0] if parts else ""
        if not name:
            return None
        vram_mb: int | None = None
        if len(parts) >= 2:
            try:
                vram_mb = int(float(parts[1]))
            except ValueError:
                vram_mb = None
        return name, vram_mb
    except Exception:  # noqa: BLE001
        return None


def _check_cublas_runtime() -> tuple[bool, list[str], str]:
    """检查 Windows 下 ctranslate2 所需的 cuBLAS 12 运行库是否齐全。"""
    ct2_dir = ""
    try:
        import ctranslate2

        ct2_dir = str(Path(ctranslate2.__file__).resolve().parent)
    except Exception:  # noqa: BLE001
        return False, list(_WINDOWS_CUBLAS_DLLS), ""

    if os.name != "nt":
        return True, [], ct2_dir

    extra_dirs: list[Path] = [Path(ct2_dir)]
    try:
        import nvidia.cublas as nv_cublas  # type: ignore[import-not-found]

        for p in getattr(nv_cublas, "__path__", []):
            extra_dirs.append(Path(p) / "bin")
    except Exception:  # noqa: BLE001
        pass

    missing: list[str] = []
    for dll in _WINDOWS_CUBLAS_DLLS:
        if any((d / dll).is_file() for d in extra_dirs):
            continue
        try:
            ctypes.WinDLL(dll)
        except OSError:
            missing.append(dll)
    return len(missing) == 0, missing, ct2_dir


def inspect_compute_device(compute_type: str = "int8") -> dict[str, Any]:
    """探测当前实际会使用的推理设备（GPU CUDA / cuBLAS 缺失回退 / 纯 CPU）。"""
    gpu_info = _query_nvidia_gpu()
    gpu_name = gpu_info[0] if gpu_info else ""
    vram_mb = gpu_info[1] if gpu_info else None
    vram_text = f"{vram_mb / 1024:.1f} GB" if vram_mb else ""
    gpu_desc = f"{gpu_name} ({vram_text})" if (gpu_name and vram_text) else gpu_name

    cuda_count = 0
    try:
        import ctranslate2

        cuda_count = int(ctranslate2.get_cuda_device_count())
    except Exception:  # noqa: BLE001
        cuda_count = 0

    if cuda_count > 0:
        cublas_ok, missing_dlls, ct2_dir = _check_cublas_runtime()
        if cublas_ok:
            label = f"GPU (CUDA / {compute_type}) · {gpu_desc}" if gpu_desc else f"GPU (CUDA / {compute_type})"
            return {
                "device": "cuda",
                "status": "ready",
                "label": label,
                "gpu_name": gpu_name,
                "vram_mb": vram_mb,
                "cuda_count": cuda_count,
                "cublas_ok": True,
                "missing_dlls": [],
                "ct2_dir": ct2_dir,
                "hint": "",
            }
        missing_str = " / ".join(missing_dlls)
        who = gpu_desc or "NVIDIA GPU"
        hint = (
            f"检测到 {who}，但缺少 {missing_str}，推理时会自动回退 CPU。"
            f"可运行 pip install nvidia-cublas-cu12 或将上述 DLL 放入 {ct2_dir} 后重启。"
        )
        return {
            "device": "cpu",
            "status": "warn",
            "label": f"CPU 回退（缺少 {missing_str}）",
            "gpu_name": gpu_name,
            "vram_mb": vram_mb,
            "cuda_count": cuda_count,
            "cublas_ok": False,
            "missing_dlls": missing_dlls,
            "ct2_dir": ct2_dir,
            "hint": hint,
        }

    if gpu_name:
        return {
            "device": "cpu",
            "status": "warn",
            "label": f"CPU（检测到 {gpu_desc}，但 CUDA 不可用）",
            "gpu_name": gpu_name,
            "vram_mb": vram_mb,
            "cuda_count": 0,
            "cublas_ok": False,
            "missing_dlls": [],
            "ct2_dir": "",
            "hint": "检测到 NVIDIA 显卡但 ctranslate2 无法启用 CUDA，建议更新显卡驱动或检查 CUDA 环境。",
        }

    return {
        "device": "cpu",
        "status": "cpu",
        "label": "CPU (int8)",
        "gpu_name": "",
        "vram_mb": None,
        "cuda_count": 0,
        "cublas_ok": False,
        "missing_dlls": [],
        "ct2_dir": "",
        "hint": "未检测到 NVIDIA GPU，将使用 CPU 推理（速度较慢，约 10~20 分钟/集）。",
    }


def _pick_device(compute_type: str) -> tuple[str, str]:
    try:
        import ctranslate2

        if ctranslate2.get_cuda_device_count() > 0:
            return "cuda", compute_type
    except Exception:  # noqa: BLE001
        pass
    return "cpu", "int8"


def _is_cuda_runtime_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return any(k in msg for k in ("cublas", "cudnn", "cudart", "cuda"))


class WhisperTranscriber:
    """整批复用同一个已加载的 WhisperModel，避免每集重复加载 3GB 权重。"""

    def __init__(self, model_path: Path, cfg: AsrConfig):
        self.model_path = Path(model_path)
        self.cfg = cfg
        self._model = None
        self._device = ""
        self._compute_type = ""

    def _ensure_loaded(self, force_cpu: bool = False) -> None:
        if self._model is not None and not force_cpu:
            return
        from faster_whisper import WhisperModel

        device, ctype = ("cpu", "int8") if force_cpu else _pick_device(self.cfg.compute_type)
        if device == "cpu" and not force_cpu:
            log.warning("  [转写] 未检测到可用 CUDA，回退 CPU（速度会慢很多）")
        log.info("  [转写] 加载模型 %s（%s / %s）...", self.model_path.name, device, ctype)
        self._model = WhisperModel(str(self.model_path), device=device, compute_type=ctype)
        self._device = device
        self._compute_type = ctype

    def _run_once(
        self,
        wav_path: Path,
        hotwords: str | None = None,
        cancel_event: Any = None,
        on_progress: Callable[[float], None] | None = None,
    ) -> tuple[list[TranscriptSegment], float]:
        from faster_whisper.vad import VadOptions

        if cancel_event is not None and cancel_event.is_set():
            raise JobCancelledError("任务已取消")

        vad_params = dataclasses.asdict(
            VadOptions(
                threshold=self.cfg.vad_threshold,
                min_speech_duration_ms=self.cfg.vad_min_speech_ms,
                max_speech_duration_s=self.cfg.vad_max_speech_s,
                min_silence_duration_ms=self.cfg.vad_min_silence_ms,
                speech_pad_ms=self.cfg.vad_speech_pad_ms,
            )
        )
        kwargs: dict = {
            "language": self.cfg.language,
            "beam_size": self.cfg.beam_size,
            "vad_filter": self.cfg.vad_filter,
            "vad_parameters": vad_params,
            "word_timestamps": True,
            "condition_on_previous_text": False,
        }
        if hotwords and self.cfg.use_dict_hotwords:
            kwargs["hotwords"] = hotwords

        segments, info = self._model.transcribe(str(wav_path), **kwargs)
        total_dur = float(info.duration or 0.0)
        result: list[TranscriptSegment] = []
        t0 = time.monotonic()
        last_log = 0.0
        last_cb = 0.0
        log.info("  [转写] 开始，音频总长 %.1f 分钟...", total_dur / 60.0)
        if on_progress is not None:
            on_progress(0.0)

        for seg in segments:
            if cancel_event is not None and cancel_event.is_set():
                raise JobCancelledError("任务已取消")
            words = [
                Word(start=float(w.start), end=float(w.end), text=w.word)
                for w in (seg.words or [])
                if w.word
            ]
            result.append(
                TranscriptSegment(
                    start=float(seg.start),
                    end=float(seg.end),
                    text=(seg.text or "").strip(),
                    words=words,
                )
            )
            now = time.monotonic()
            pct = min(100.0, (float(seg.end) / total_dur * 100.0)) if total_dur else 0.0
            if on_progress is not None and now - last_cb >= 0.4:
                on_progress(pct)
                last_cb = now
            if now - last_log >= 5.0:
                log.info(
                    "  [转写] 已识别 %.1f/%.1f 分钟 (%.0f%%) 耗时 %.0fs，共 %d 段",
                    float(seg.end) / 60.0,
                    total_dur / 60.0,
                    pct,
                    now - t0,
                    len(result),
                )
                last_log = now

        if on_progress is not None:
            on_progress(100.0)
        log.info("  [转写] 完成，共 %d 段，用时 %.0fs", len(result), time.monotonic() - t0)
        return result, total_dur

    def transcribe(
        self,
        wav_path: Path,
        hotwords: str | None = None,
        cancel_event: Any = None,
        on_progress: Callable[[float], None] | None = None,
    ) -> tuple[list[TranscriptSegment], float]:
        if cancel_event is not None and cancel_event.is_set():
            raise JobCancelledError("任务已取消")
        self._ensure_loaded(force_cpu=False)
        try:
            return self._run_once(wav_path, hotwords=hotwords, cancel_event=cancel_event, on_progress=on_progress)
        except JobCancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            if self._device == "cuda" and _is_cuda_runtime_error(exc):
                log.warning(
                    "  [!] CUDA 运行失败（%s），自动回退 CPU 重跑。"
                    "若需启用 GPU，请检查 cublas64_12.dll / cublasLt64_12.dll。",
                    exc,
                )
                self._model = None
                self._ensure_loaded(force_cpu=True)
                return self._run_once(wav_path, hotwords=hotwords, cancel_event=cancel_event, on_progress=on_progress)
            raise
