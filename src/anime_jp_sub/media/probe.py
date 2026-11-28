# -*- coding: utf-8 -*-
"""媒体探测：单次 ffprobe + 可选 mkvmerge --identify 填充 MediaInfo。"""

from __future__ import annotations

import json
import re
from pathlib import Path

from ..core.models import MediaInfo, TrackInfo
from ..tools import ToolRegistry, run_cmd

JAPANESE_LANGS = ("jpn", "ja")
CHINESE_LANGS = ("chi", "zh", "chs", "cht", "zh-cn", "zh-tw", "zh-hans", "zh-hant")


def _ffprobe_error(ffprobe: str, mkv: Path) -> str:
    _, err = run_cmd([ffprobe, "-v", "error", "-show_streams", str(mkv)])
    return " ".join(err.split())[:200] or "（ffprobe 未返回错误信息）"


def probe_raw_streams(ffprobe: str, mkv: Path) -> list[dict]:
    code, out = run_cmd([ffprobe, "-v", "quiet", "-print_format", "json", "-show_streams", str(mkv)])
    if code != 0:
        raise RuntimeError(f"ffprobe 失败: {_ffprobe_error(ffprobe, mkv)}")
    return json.loads(out).get("streams", [])


def mkvmerge_identify_tracks(mkvmerge: str, mkv: Path) -> list[tuple[int, str]]:
    """mkvmerge --ui-language en --identify，返回 [(mkv_id, type), ...]。"""
    code, out = run_cmd([mkvmerge, "--ui-language", "en", "--identify", str(mkv)])
    if code != 0:
        raise RuntimeError(f"mkvmerge --identify 失败: {out[:200]}")
    tracks: list[tuple[int, str]] = []
    for line in out.splitlines():
        m = re.match(r"^Track ID (\d+): (video|audio|subtitles)", line.strip())
        if m:
            tracks.append((int(m.group(1)), m.group(2)))
    return tracks


def probe_media(tools: ToolRegistry, mkv: Path, with_mkv_ids: bool = False) -> MediaInfo:
    """探测单个媒体文件，返回结构化 MediaInfo。"""
    ffprobe = tools.require("ffprobe")
    streams = probe_raw_streams(ffprobe, mkv)
    info = MediaInfo(path=Path(mkv))

    for s in streams:
        ctype = s.get("codec_type", "")
        tags = s.get("tags") or {}
        track = TrackInfo(
            stream_index=int(s.get("index", 0)),
            codec_type=ctype,
            codec_name=str(s.get("codec_name") or ""),
            language=str(tags.get("language") or "").lower(),
            title=str(tags.get("title") or ""),
            filename=str(tags.get("filename") or ""),
            width=int(s.get("width") or 0),
            height=int(s.get("height") or 0),
        )
        if ctype == "video":
            info.videos.append(track)
        elif ctype == "audio":
            info.audios.append(track)
        elif ctype == "subtitle":
            info.subtitles.append(track)
        elif ctype == "attachment":
            info.attachments.append(track)

    if with_mkv_ids:
        mkvmerge = tools.require("mkvmerge")
        id_tracks = mkvmerge_identify_tracks(mkvmerge, mkv)
        v_ids = [tid for tid, t in id_tracks if t == "video"]
        a_ids = [tid for tid, t in id_tracks if t == "audio"]
        s_ids = [tid for tid, t in id_tracks if t == "subtitles"]
        for t, tid in zip(info.videos, v_ids):
            t.mkv_id = tid
        for t, tid in zip(info.audios, a_ids):
            t.mkv_id = tid
        for t, tid in zip(info.subtitles, s_ids):
            t.mkv_id = tid

    return info


def has_jp_subtitle(tools: ToolRegistry, mkv: Path) -> bool:
    """判定该 mkv 是否已包含日语字幕轨（幂等依据）。"""
    try:
        info = probe_media(tools, mkv, with_mkv_ids=False)
    except Exception:  # noqa: BLE001
        return False
    for sub in info.subtitles:
        if sub.language in JAPANESE_LANGS:
            return True
        if "japanese" in sub.title.lower() or "日" in sub.title:
            return True
    return False
