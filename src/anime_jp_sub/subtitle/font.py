# -*- coding: utf-8 -*-
"""字体度量：真实字宽、字体族名，以及 libass 行高缩放比补偿。"""

from __future__ import annotations

import logging
import struct
from pathlib import Path

log = logging.getLogger(__name__)

DEFAULT_FONT_NAME = "BIZ UDGothic"
DEFAULT_FONT_REL = Path("assets") / "fonts" / "MPLUS1Code-VF.ttf"

_SYSTEM_FONT_CANDIDATES = (
    Path(r"C:\Windows\Fonts\BIZ-UDGothicB.ttc"),
    Path(r"C:\Windows\Fonts\BIZ-UDGothicR.ttc"),
    Path(r"C:\Windows\Fonts\msgothic.ttc"),
)


def default_font_file() -> Path:
    """优先使用系统自带的静态等宽日文字体（行高比 1.0，PotPlayer 与 libass 100% 一致）；
    若系统缺失则退回随项目分发的字体。"""
    for cand in _SYSTEM_FONT_CANDIDATES:
        if cand.is_file():
            return cand
    return Path(__file__).resolve().parent.parent / DEFAULT_FONT_REL


def is_system_font(path: Path | None) -> bool:
    """系统字体目录内的字体不内附进 MKV（本机自带且体积大）。"""
    if path is None:
        return True
    try:
        return "windows\\fonts" in str(path.resolve()).lower()
    except Exception:  # noqa: BLE001
        return False


def read_font_scale(path: Path, index: int = 0) -> float:
    """从 TTF/TTC 读取 unitsPerEm / (winAscent + winDescent)，用于补偿 libass 字号缩放。"""
    data = path.read_bytes()
    off = struct.unpack(">I", data[12 + 4 * index : 16 + 4 * index])[0] if data[:4] == b"ttcf" else 0
    num_tables = struct.unpack(">H", data[off + 4 : off + 6])[0]
    tables: dict[bytes, int] = {}
    for i in range(num_tables):
        p = off + 12 + 16 * i
        tag, _cs, o, _l = struct.unpack(">4sIII", data[p : p + 16])
        tables[tag] = o
    upem = struct.unpack(">H", data[tables[b"head"] + 18 : tables[b"head"] + 20])[0]
    oo = tables[b"OS/2"]
    win_asc, win_desc = struct.unpack(">HH", data[oo + 74 : oo + 78])
    denom = float(win_asc + win_desc)
    return upem / denom if denom > 0 else 1.0


class FontMetrics:
    """字体的真实字符宽度（em）、族名和 libass 渲染缩放补偿。"""

    def __init__(self, path: Path | None = None):
        self.path = path
        self.family = DEFAULT_FONT_NAME
        self.scale = 1.0
        self._pil = None
        self._cache: dict[str, float] = {}

        if path is not None and path.is_file():
            from PIL import ImageFont

            self.scale = read_font_scale(path)
            self._pil = ImageFont.truetype(str(path), 1000)
            fam = self._pil.getname()[0]
            if fam:
                self.family = fam

    def char_em(self, ch: str) -> float:
        w = self._cache.get(ch)
        if w is not None:
            return w
        if self._pil is not None:
            w = float(self._pil.getlength(ch)) / 1000.0
        else:
            o = ord(ch)
            w = 0.5 if (0x20 <= o < 0x7F) else 1.0
        self._cache[ch] = w
        return w

    def text_em(self, text: str) -> float:
        return sum(self.char_em(c) for c in text)

    def ass_size(self, target_px: float) -> float:
        """想在画面上渲染出 target_px 像素高度时，ASS 样式中应填写的 Fontsize。"""
        return target_px / self.scale


def load_font_metrics(font_path: Path | None = None) -> FontMetrics:
    target = font_path if font_path is not None else default_font_file()
    try:
        if target.is_file():
            return FontMetrics(target)
        log.warning("找不到字体文件 %s，退回 1em/0.5em 估算", target)
    except Exception as exc:  # noqa: BLE001
        log.warning("读取字体 %s 失败（%s），退回 1em/0.5em 估算", target, exc)
    return FontMetrics(None)
