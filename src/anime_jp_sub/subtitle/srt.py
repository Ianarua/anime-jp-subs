# -*- coding: utf-8 -*-
"""规范的 SRT / ASS 时间戳格式化与 SRT 读写（不误吞纯数字台词，正确补零解析毫秒）。"""

from __future__ import annotations

import re
from pathlib import Path

from ..core.models import SubtitleLine

_SRT_TS_RE = re.compile(
    r"^\s*(\d+):(\d{2}):(\d{2})[,.](\d{1,3})\s*-->\s*(\d+):(\d{2}):(\d{2})[,.](\d{1,3})"
)


def _ms(raw: str) -> float:
    return int(raw.ljust(3, "0")[:3]) / 1000.0


def fmt_srt_ts(sec: float) -> str:
    """秒 -> SRT 时间戳 HH:MM:SS,mmm"""
    total_ms = max(0, int(round(sec * 1000)))
    h, rem = divmod(total_ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def fmt_ass_ts(sec: float) -> str:
    """秒 -> ASS 时间戳 H:MM:SS.cc"""
    total_cs = max(0, int(round(sec * 100)))
    h, rem = divmod(total_cs, 360_000)
    m, rem = divmod(rem, 6_000)
    s, cs = divmod(rem, 100)
    return f"{h:d}:{m:02d}:{s:02d}.{cs:02d}"


def load_srt(path: Path) -> list[SubtitleLine]:
    """按空行分块读取 SRT，避免把纯数字台词（如 3 / 2 / 1 / 100）误当序号吞掉。"""
    text = Path(path).read_text(encoding="utf-8-sig")
    blocks = re.split(r"\r?\n\s*\r?\n", text.strip())
    out: list[SubtitleLine] = []
    for block in blocks:
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        ts_idx = None
        m = None
        for idx, ln in enumerate(lines):
            m = _SRT_TS_RE.match(ln)
            if m:
                ts_idx = idx
                break
        if ts_idx is None or m is None:
            continue
        g = m.groups()
        start = int(g[0]) * 3600 + int(g[1]) * 60 + int(g[2]) + _ms(g[3])
        end = int(g[4]) * 3600 + int(g[5]) * 60 + int(g[6]) + _ms(g[7])
        body = " ".join(lines[ts_idx + 1 :]).strip()
        if body:
            out.append(SubtitleLine(start=start, end=end, text=body))
    return out


def write_srt(lines: list[SubtitleLine], path: Path) -> Path:
    chunks: list[str] = []
    seq = 1
    for item in lines:
        txt = item.text.strip()
        if not txt:
            continue
        chunks.append(f"{seq}\n{fmt_srt_ts(item.start)} --> {fmt_srt_ts(item.end)}\n{txt}\n")
        seq += 1
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(chunks), encoding="utf-8")
    return path
