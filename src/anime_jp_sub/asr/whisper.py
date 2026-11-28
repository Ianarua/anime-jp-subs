# -*- coding: utf-8 -*-
"""faster-whisper 封装：模型预检（不自动下载）、整批复用实例、热词注入与 CUDA 自动回退。"""

from __future__ import annotations

import dataclasses
import logging
import time
from pathlib import Path

from ..core.config import AsrConfig
from ..core.models import TranscriptSegment, Word

log = logging.getLogger(__name__)

_REQUIRED_FILES = ("model.bin", "config.json", "tokenizer.json", "preprocessor_config.json")
_VOCAB_FILES = ("vocabulary.json", "vocabulary.txt")


def check_model(model_path: Path) -> str | None:
    """检查模型目录是否齐全；齐全返回 None，缺失返回给用户看的下载说明（绝不自动下载）。"""
    missing: list[str] = []
    if not model_path.is_dir():
        missing = [*_REQUIRED_FILES, "vocabulary.json"]
    else:
        for name in _REQUIRED_FILES:
            if not (model_path / name).is_file():
                missing.append(name)
        if not any((model_path / v).is_file() for v in _VOCAB_FILES):
            missing.append("vocabulary.json")
    if not missing:
        return None
    return (
        f"缺少 Whisper 模型文件（{', '.join(missing)}）\n"
        f"请手动从 HuggingFace（或国内镜像 https://hf-mirror.com）下载 CTranslate2 格式模型：\n"
        f"  仓库：Systran/faster-whisper-large-v3\n"
        f"  放到：{model_path}\n"
        f"  必需 5 个文件：model.bin / config.json / tokenizer.json / preprocessor_config.json / vocabulary.json"
    )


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
    ) -> tuple[list[TranscriptSegment], float]:
        from faster_whisper.vad import VadOptions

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
        log.info("  [转写] 开始，音频总长 %.1f 分钟...", total_dur / 60.0)

        for seg in segments:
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
            if now - last_log >= 5.0:
                pct = (float(seg.end) / total_dur * 100.0) if total_dur else 0.0
                log.info(
                    "  [转写] 已识别 %.1f/%.1f 分钟 (%.0f%%) 耗时 %.0fs，共 %d 段",
                    float(seg.end) / 60.0,
                    total_dur / 60.0,
                    pct,
                    now - t0,
                    len(result),
                )
                last_log = now

        log.info("  [转写] 完成，共 %d 段，用时 %.0fs", len(result), time.monotonic() - t0)
        return result, total_dur

    def transcribe(
        self,
        wav_path: Path,
        hotwords: str | None = None,
    ) -> tuple[list[TranscriptSegment], float]:
        self._ensure_loaded(force_cpu=False)
        try:
            return self._run_once(wav_path, hotwords=hotwords)
        except Exception as exc:  # noqa: BLE001
            if self._device == "cuda" and _is_cuda_runtime_error(exc):
                log.warning(
                    "  [!] CUDA 运行失败（%s），自动回退 CPU 重跑。"
                    "若需启用 GPU，请检查 cublas64_12.dll / cublasLt64_12.dll。",
                    exc,
                )
                self._model = None
                self._ensure_loaded(force_cpu=True)
                return self._run_once(wav_path, hotwords=hotwords)
            raise
