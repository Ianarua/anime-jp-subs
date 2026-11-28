# -*- coding: utf-8 -*-
"""基于 SudachiPy 的统一日语形态学分析器（断句与注音共享同一实例）。"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

KATA2HIRA = {c: c - 0x60 for c in range(0x30A1, 0x30F7)}
KATA2HIRA.update({0x30F4: 0x3094, 0x30F5: 0x3095, 0x30F6: 0x3096, 0x30FC: 0x30FC})

_KANJI_RE = re.compile(r"[\u3400-\u4DBF\u4E00-\u9FFF\uF900-\uFAFF\u3005\u3006]")
_KATA_RE = re.compile(r"[\u30A1-\u30FA\u30FC\uFF66-\uFF9D]")
_HIRA_RE = re.compile(r"[\u3041-\u3096]")

NO_LINE_START_POS = ("助詞", "助動詞", "接尾辞")


def is_kanji(ch: str) -> bool:
    return bool(_KANJI_RE.match(ch))


def is_katakana(ch: str) -> bool:
    return bool(_KATA_RE.match(ch))


def is_hiragana(ch: str) -> bool:
    return bool(_HIRA_RE.match(ch))


def is_kana(ch: str) -> bool:
    return is_hiragana(ch) or is_katakana(ch)


def to_hiragana(text: str) -> str:
    """片假名（含半角）转平假名；平假名与汉字原样保留。"""
    return unicodedata.normalize("NFKC", text).translate(KATA2HIRA)


@dataclass(slots=True)
class MorphemeInfo:
    surface: str
    reading: str           # 平假名读音（无读音时为空串）
    pos: tuple[str, ...]   # Sudachi 6元组品詞


class JapaneseTokenizer:
    """封装 SudachiPy Tokenizer（SplitMode.C，对复合词和现代动漫词汇更友好）。"""

    def __init__(self):
        from sudachipy import Dictionary, SplitMode

        self._tokenizer = Dictionary().tokenizer()
        self._mode = SplitMode.C

    def tokenize(self, text: str) -> list[MorphemeInfo]:
        out: list[MorphemeInfo] = []
        for m in self._tokenizer.tokenize(text, self._mode):
            reading_kata = m.reading_form() or ""
            reading_hira = to_hiragana(reading_kata) if reading_kata else ""
            out.append(
                MorphemeInfo(
                    surface=m.surface(),
                    reading=reading_hira,
                    pos=tuple(m.part_of_speech()),
                )
            )
        return out

    def legal_cut_positions(self, text: str) -> set[int]:
        """返回文本中合法的断行字符偏移集合（不劈词、不把助詞/助動詞/接尾辞丢到下一行开头）。"""
        ms = self.tokenize(text)
        legal: set[int] = set()
        pos = 0
        for i, m in enumerate(ms):
            pos += len(m.surface)
            if i + 1 < len(ms):
                nxt_pos = ms[i + 1].pos[0] if ms[i + 1].pos else ""
                if nxt_pos not in NO_LINE_START_POS:
                    legal.add(pos)
        return legal
