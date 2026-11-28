# -*- coding: utf-8 -*-
"""单次 mkvmerge 无损内封 + mkvpropedit 精确打标 + 独立 ffprobe 复核。"""

from __future__ import annotations

import logging
from pathlib import Path

from ..core.models import MediaInfo
from ..tools import ToolRegistry, run_cmd
from .probe import CHINESE_LANGS, JAPANESE_LANGS, mkvmerge_identify_tracks, probe_media

log = logging.getLogger(__name__)


def _first_chi_sub_id(media: MediaInfo) -> int | None:
    for sub in media.subtitles:
        if sub.language in CHINESE_LANGS and sub.mkv_id is not None:
            return sub.mkv_id
    return None


def _media_signature(media: MediaInfo) -> tuple[list[tuple[str, str]], list[str]]:
    """音视频 codec 签名 + 附件文件名列表（不比对附件 codec_name，避免 mkvmerge 重封装误报）。"""
    av = [(t.codec_type, t.codec_name) for t in (*media.videos, *media.audios)]
    atts = sorted(a.filename for a in media.attachments)
    return av, atts


def mux_subtitle(
    tools: ToolRegistry,
    media: MediaInfo,
    sub_path: Path,
    out_mkv: Path,
    attach_font: Path | None = None,
) -> tuple[Path, int]:
    """一次 mkvmerge 完成：stream copy 音视频 + 仅保留第一条中文轨 + 新增日语轨排最前 + 内附字体；
    随后用 mkvpropedit 精确打标签（避免 mkvmerge 轨道级选项漂移）。
    返回 (输出 mkv 路径, 新增附件数)。
    """
    mkvmerge = tools.require("mkvmerge")
    mkvpropedit = tools.require("mkvpropedit")

    non_sub_ids = [t.mkv_id for t in (*media.videos, *media.audios) if t.mkv_id is not None]
    chi_id = _first_chi_sub_id(media)

    cmd: list[str] = [mkvmerge, "-o", str(out_mkv)]

    # 内附字体（已有同名附件则跳过）
    added_atts = 0
    if attach_font is not None and attach_font.is_file():
        fname = attach_font.name
        already = any(a.filename == fname for a in media.attachments)
        if not already:
            cmd += ["--attach-file", str(attach_font)]
            added_atts = 1
            log.info("  内附字体: %s", fname)
        else:
            log.info("  字体已在文件中，跳过内附: %s", fname)

    # 输入 0（原 mkv）：单次过滤，只保留第一条中文轨，删掉其余语言字幕
    if chi_id is not None:
        cmd += ["-s", str(chi_id)]
    else:
        cmd += ["--no-subtitles"]
    cmd.append(str(media.path))

    # 输入 1（新日语字幕）
    cmd.append(str(sub_path))

    # --track-order：把新日语轨(1:0) 排在所有字幕轨最前
    order_parts = [f"0:{tid}" for tid in non_sub_ids] + ["1:0"]
    if chi_id is not None:
        order_parts.append(f"0:{chi_id}")
    cmd += ["--track-order", ",".join(order_parts)]

    code, out = run_cmd(cmd)
    if code != 0:
        raise RuntimeError(f"mkvmerge 内封失败: {out[:300]}")

    # 精确定位内封后的字幕轨 ID，使用 mkvpropedit 打标
    new_tracks = mkvmerge_identify_tracks(mkvmerge, out_mkv)
    new_sub_ids = [tid for tid, t in new_tracks if t == "subtitles"]
    if not new_sub_ids:
        raise RuntimeError("内封后未检测到字幕轨")

    # 第一条字幕轨必为新日语轨（track:NN 为 1-based = mkv_id + 1）
    jp_track = new_sub_ids[0] + 1
    code, out = run_cmd([
        mkvpropedit, str(out_mkv),
        "--edit", f"track:{jp_track}",
        "--set", "language=jpn",
        "--set", "name=Japanese",
        "--set", "flag-default=yes",
    ])
    if code != 0:
        raise RuntimeError(f"mkvpropedit 给日语轨打标签失败: {out[:200]}")

    # 第二条（若保留了中文轨）显式取消默认轨，确保播放器优先选中日语
    if len(new_sub_ids) >= 2:
        chi_track = new_sub_ids[1] + 1
        run_cmd([
            mkvpropedit, str(out_mkv),
            "--edit", f"track:{chi_track}",
            "--set", "flag-default=no",
        ])

    return out_mkv, added_atts


def verify_muxed(
    tools: ToolRegistry,
    orig_media: MediaInfo,
    new_mkv: Path,
    extra_attachments: int = 0,
) -> list[str]:
    """独立 ffprobe 复核内封产物，返回问题列表（空列表 = 通过）。"""
    problems: list[str] = []
    new_media = probe_media(tools, new_mkv, with_mkv_ids=False)

    if not new_media.subtitles:
        problems.append("内封后没有字幕轨")
    else:
        first = new_media.subtitles[0]
        if first.language not in JAPANESE_LANGS:
            problems.append(f"第一条字幕轨不是日语 (language={first.language or 'und'})")
        if first.title != "Japanese":
            problems.append(f"第一条字幕轨名不是 Japanese (title={first.title or '空'})")
        if len(new_media.subtitles) > 2:
            problems.append(f"字幕轨剩余 {len(new_media.subtitles)} 条，应最多保留 日语+中文")

    old_av, old_atts = _media_signature(orig_media)
    new_av, new_atts = _media_signature(new_media)
    if old_av != new_av:
        problems.append(f"音视频轨发生变化: {old_av} -> {new_av}")
    if len(new_atts) != len(old_atts) + extra_attachments:
        problems.append(
            f"附件数量不符: 原 {len(old_atts)} + 新增 {extra_attachments}，"
            f"实际 {len(new_atts)}"
        )
    return problems
