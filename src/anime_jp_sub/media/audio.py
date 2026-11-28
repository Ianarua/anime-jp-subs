# -*- coding: utf-8 -*-
"""音轨选择与 16kHz 单声道 WAV 抽取。"""

from __future__ import annotations

from pathlib import Path

from ..core.models import MediaInfo, SubtitleLine, TrackInfo
from ..subtitle.srt import load_srt
from ..tools import ToolRegistry, run_cmd
from .probe import CHINESE_LANGS, JAPANESE_LANGS


def pick_audio(media: MediaInfo) -> TrackInfo | None:
    """优先选日语音频轨；找不到则退回第一条音轨。"""
    if not media.audios:
        return None
    for a in media.audios:
        if a.language in JAPANESE_LANGS:
            return a
    return media.audios[0]


def extract_wav(tools: ToolRegistry, mkv: Path, audio: TrackInfo, wav_path: Path) -> Path:
    """按全局 stream_index 抽取 16kHz 单声道 WAV（供 Whisper 听写）。"""
    ffmpeg = tools.require("ffmpeg")
    wav_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg, "-y", "-v", "error",
        "-i", str(mkv),
        "-map", f"0:{audio.stream_index}",
        "-ac", "1", "-ar", "16000",
        str(wav_path),
    ]
    code, out = run_cmd(cmd)
    if code != 0 or not wav_path.is_file():
        raise RuntimeError(f"抽取音频失败: {out[:200]}")
    return wav_path


def extract_cn_subtitles(
    tools: ToolRegistry,
    media: MediaInfo,
    out_srt: Path,
) -> list[SubtitleLine]:
    """若原片存在中文字幕软轨，抽成 SRT 供 LLM 语义/人名纠错参考；失败或无轨返回空列表。"""
    chi = next((s for s in media.subtitles if s.language in CHINESE_LANGS), None)
    if chi is None:
        return []
    try:
        ffmpeg = tools.require("ffmpeg")
        code, _ = run_cmd([
            ffmpeg, "-y", "-v", "error",
            "-i", str(media.path),
            "-map", f"0:{chi.stream_index}",
            "-c:s", "srt",
            str(out_srt),
        ])
        if code == 0 and out_srt.is_file():
            return load_srt(out_srt)
    except Exception:  # noqa: BLE001
        pass
    return []
