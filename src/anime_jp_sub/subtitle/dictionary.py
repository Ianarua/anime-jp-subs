# -*- coding: utf-8 -*-
"""番剧人名/专有名词词典：同时服务于 Whisper hotwords（听对）与注音覆盖（读对）。"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

from ..core.models import SubtitleLine
from .tokenizer import JapaneseTokenizer, is_kanji

DICT_NAME = "furigana_dict.txt"
DICT_MARK = "# ==== 候选（脚本自动生成，每次运行重写这一段）===="
DICT_USER_MARK = "# ==== 我的词典（你自己写，脚本不会动这一段）===="
DICT_HEADER = [
    "# furigana_dict.txt —— 日语听写与注音共用的人名/专有名词表",
    "# 用法：一行一条，左边写原样写法，右边写平假名读音，中间用 Tab 隔开。",
    "#   例：小玉<Tab>たま",
    "# 这里的词会同时作为 Whisper 的 hotwords（提高听写人名准确率）和注音覆盖表。",
    "# # 开头的行都是注释，不生效；改完直接重跑即可。",
]


def parse_dict_text(text: str) -> dict[str, str]:
    entries: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = re.split(r"[\t,，\s]+", line, maxsplit=2)
        if len(parts) >= 2 and parts[0] and parts[1]:
            entries[parts[0]] = parts[1].strip()
    return entries


class NameDictionary:
    """最长优先匹配的人名词典。"""

    def __init__(self, entries: dict[str, str] | None = None):
        self.entries: dict[str, str] = dict(entries or {})
        self.keys: list[str] = sorted(self.entries, key=len, reverse=True)

    @classmethod
    def load(cls, path: Path | None) -> NameDictionary:
        if path is None:
            return cls()
        p = Path(path)
        if p.is_dir():
            p = p / DICT_NAME
        if not p.is_file():
            return cls()
        return cls(parse_dict_text(p.read_text(encoding="utf-8-sig")))

    def match(self, text: str, index: int) -> tuple[str, str] | None:
        for k in self.keys:
            if text.startswith(k, index):
                return k, self.entries[k]
        return None

    def hotwords(self, limit: int = 40) -> str | None:
        """导出给 Whisper 的 hotwords 字符串（优先给长词/专有名词）。"""
        if not self.keys:
            return None
        return " ".join(self.keys[:limit])


def collect_candidates(
    lines: list[SubtitleLine],
    tokenizer: JapaneseTokenizer,
    limit: int = 40,
    min_len: int = 2,
) -> list[tuple[str, str, int]]:
    """扫描字幕，挑出含汉字的固有名詞，供用户核对读音。"""
    counts: Counter[str] = Counter()
    readings: dict[str, str] = {}
    for item in lines:
        if not item.text:
            continue
        for tok in tokenizer.tokenize(item.text):
            if len(tok.pos) < 2 or tok.pos[0] != "名詞" or tok.pos[1] != "固有名詞":
                continue
            surface = tok.surface
            if len(surface) < min_len or not any(is_kanji(c) for c in surface):
                continue
            counts[surface] += 1
            if surface not in readings:
                readings[surface] = tok.reading or "?"
    return [(s, readings.get(s, "?"), n) for s, n in counts.most_common(limit)]


def update_dict(folder: Path, candidates: list[tuple[str, str, int]]) -> tuple[Path, bool, int]:
    """新建或仅重写词典末尾的候选段，绝不改动用户自己写好的条目。"""
    p = Path(folder) / DICT_NAME
    if p.is_file():
        old = p.read_text(encoding="utf-8-sig")
        keep = old.split(DICT_MARK)[0].rstrip() + "\n"
    else:
        old = ""
        keep = "\n".join(DICT_HEADER) + "\n\n" + DICT_USER_MARK + "\n"

    done = set(parse_dict_text(keep))
    filtered = [c for c in candidates if c[0] not in done]

    body = [
        DICT_MARK,
        "# 下面是从本片字幕挑出的含汉字固有名詞（括号/第二列为词典默认读音，可能不准）。",
        "# 核对后去掉行首 # 并改对读音，就会同时用于听写热词与注音覆盖。",
    ]
    if filtered:
        for surface, reading, n in filtered:
            body.append(f"#{surface}\t{reading}\t出现 {n} 次")
    else:
        body.append("# （本次未挑到含汉字的固有名詞）")

    new_text = keep + "\n" + "\n".join(body) + "\n"
    if p.is_file() and old == new_text:
        return p, False, len(filtered)
    p.write_text(new_text, encoding="utf-8")
    return p, True, len(filtered)


def load_structured_dict(folder: Path) -> tuple[Path, bool, list[dict[str, str]], list[dict[str, object]]]:
    """结构化读取番剧词典，返回 (路径, 是否存在, 已生效词条列表, 候选专有名词列表)。"""
    p = Path(folder) / DICT_NAME
    if not p.is_file():
        return p, False, [], []

    raw = p.read_text(encoding="utf-8-sig")
    parts = raw.split(DICT_MARK, 1)
    user_part = parts[0]
    cand_part = parts[1] if len(parts) > 1 else ""

    active_map = parse_dict_text(user_part)
    entries = [{"surface": k, "reading": v} for k, v in active_map.items()]

    candidates: list[dict[str, object]] = []
    for line in cand_part.splitlines():
        s = line.strip()
        if not s.startswith("#"):
            continue
        body = s.lstrip("#").strip()
        if not body or body.startswith(("下面是从", "核对后", "（本次")):
            continue
        cols = body.split("\t")
        if len(cols) >= 2 and cols[0].strip():
            surface = cols[0].strip()
            if surface in active_map:
                continue
            reading = cols[1].strip()
            note = cols[2].strip() if len(cols) >= 3 else ""
            candidates.append({"surface": surface, "reading": "" if reading == "?" else reading, "note": note})

    return p, True, entries, candidates


def save_structured_dict(folder: Path, entries: list[dict[str, str]]) -> Path:
    """把结构化键值对写回 furigana_dict.txt，保留现有候选段并自动剔除已加入生效的词。"""
    p = Path(folder) / DICT_NAME
    cand_tail = ""
    if p.is_file():
        raw = p.read_text(encoding="utf-8-sig")
        if DICT_MARK in raw:
            cand_tail = raw.split(DICT_MARK, 1)[1]

    cleaned: list[tuple[str, str]] = []
    seen: set[str] = set()
    for item in entries:
        surface = str(item.get("surface") or "").strip()
        reading = str(item.get("reading") or "").strip()
        if surface and reading and surface not in seen:
            seen.add(surface)
            cleaned.append((surface, reading))

    lines = list(DICT_HEADER) + ["", DICT_USER_MARK]
    for surface, reading in cleaned:
        lines.append(f"{surface}\t{reading}")

    if cand_tail:
        kept_cand_lines = []
        for ln in cand_tail.splitlines():
            s = ln.strip()
            if s.startswith("#"):
                cols = s.lstrip("#").strip().split("\t")
                if len(cols) >= 2 and cols[0].strip() in seen:
                    continue
            kept_cand_lines.append(ln)
        text = "\n".join(lines).rstrip() + "\n\n" + DICT_MARK + "\n".join(kept_cand_lines).rstrip() + "\n"
    else:
        text = "\n".join(lines).rstrip() + "\n"

    p.write_text(text, encoding="utf-8")
    return p
