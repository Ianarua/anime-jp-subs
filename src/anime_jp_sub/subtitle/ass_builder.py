# -*- coding: utf-8 -*-
"""平假名注音对齐（修复送假名贪心吞字）与 ASS 精确单行排版。"""

from __future__ import annotations

from ..core.config import FuriganaConfig
from ..core.models import RubySpan, SubtitleLine
from .dictionary import NameDictionary
from .font import FontMetrics
from .srt import fmt_ass_ts
from .tokenizer import (
    JapaneseTokenizer,
    MorphemeInfo,
    is_kana,
    is_kanji,
    is_katakana,
    to_hiragana,
)

ITER_MARKS = "々ゝゞヽヾ〻"
_RENDAKU = str.maketrans(
    "かきくけこさしすせそたちつてとはひふへほ",
    "がぎぐげござじずぜぞだぢづでどばびぶべぼ",
)


def _rendaku(reading: str) -> str:
    if not reading:
        return reading
    return to_hiragana(reading[:1]).translate(_RENDAKU) + reading[1:]


def ruby_parts(surface: str, reading: str) -> list[RubySpan]:
    """把平假名读音按送假名锚点分配到汉字块。
    相比旧版直接 reading.find(ch, j)（会把「言い出す」いいだす 的第一个 い 匹配到下标 0 导致丢注音），
    这里要求前面若存在未闭合的汉字块，锚点至少跳过 1 个假名字符（j + 1），避免汉字读音被吞成空。
    """
    parts: list[RubySpan] = []
    j = 0
    block_start: int | None = None
    for i, ch in enumerate(surface):
        if is_kana(ch):
            target = to_hiragana(ch)
            search_from = j + 1 if block_start is not None else j
            k = reading.find(target, search_from)
            if k >= 0:
                if block_start is not None and k > j:
                    parts.append(RubySpan(block_start, i - block_start, reading[j:k]))
                j = k + 1
                block_start = None
                continue
        if block_start is None:
            block_start = i
    if block_start is not None and j < len(reading):
        parts.append(RubySpan(block_start, len(surface) - block_start, reading[j:]))
    return [p for p in parts if p.reading and p.length > 0]


def _merge_iteration_marks(tokens: list[MorphemeInfo]) -> list[MorphemeInfo]:
    merged: list[MorphemeInfo] = []
    for tok in tokens:
        if merged and tok.surface and all(c in ITER_MARKS for c in tok.surface):
            prev = merged[-1]
            if prev.reading and all(is_kana(c) for c in prev.reading):
                merged[-1] = MorphemeInfo(
                    surface=prev.surface + tok.surface,
                    reading=prev.reading + _rendaku(prev.reading) * len(tok.surface),
                    pos=prev.pos,
                )
                continue
        merged.append(tok)
    return merged


def _katakana_spans(surface: str, base_offset: int) -> list[RubySpan]:
    """提取词内连续片假名片段并转平假名（解决「ゴミ箱」「消しゴム」等混写词漏注片假名）。"""
    spans: list[RubySpan] = []
    i = 0
    n = len(surface)
    while i < n:
        if not is_katakana(surface[i]):
            i += 1
            continue
        j = i + 1
        while j < n and is_katakana(surface[j]):
            j += 1
        spans.append(RubySpan(base_offset + i, j - i, to_hiragana(surface[i:j])))
        i = j
    return spans


def _spans_for_segment(seg: str, tokenizer: JapaneseTokenizer) -> list[RubySpan]:
    out: list[RubySpan] = []
    pos = 0
    toks = _merge_iteration_marks(tokenizer.tokenize(seg))
    for tok in toks:
        start = seg.find(tok.surface, pos)
        if start < 0:
            start = pos
        pos = start + len(tok.surface)

        has_kana_reading = bool(tok.reading) and all(is_kana(c) or c == "ー" for c in tok.reading)
        if any(is_kanji(c) for c in tok.surface) and has_kana_reading:
            tok_spans = [RubySpan(start + sp.start, sp.length, sp.reading) for sp in ruby_parts(tok.surface, tok.reading)]
            if any(is_katakana(c) for c in tok.surface):
                tok_spans.extend(_katakana_spans(tok.surface, start))
                tok_spans.sort(key=lambda sp: sp.start)
            out.extend(tok_spans)
        elif tok.surface and all(is_katakana(c) for c in tok.surface):
            out.append(RubySpan(start, len(tok.surface), to_hiragana(tok.surface)))
    return out


def spans_for_text(
    text: str,
    tokenizer: JapaneseTokenizer,
    dictionary: NameDictionary,
) -> list[RubySpan]:
    """顺序扫描文本：优先人名词典最长匹配，其余片段交由 SudachiPy 注音。"""
    spans: list[RubySpan] = []
    i = 0
    n = len(text)
    while i < n:
        hit = dictionary.match(text, i)
        if hit is not None:
            key, ruby = hit
            spans.append(RubySpan(i, len(key), ruby))
            i += len(key)
            continue
        nxt = n
        for k in range(i + 1, n):
            if dictionary.match(text, k) is not None:
                nxt = k
                break
        for sp in _spans_for_segment(text[i:nxt], tokenizer):
            spans.append(RubySpan(i + sp.start, sp.length, sp.reading))
        i = nxt
    return spans


def _escape_ass(text: str) -> str:
    return text.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}")


def compute_font_sizes(height: int, cfg: FuriganaConfig) -> tuple[int, int]:
    if cfg.main_px:
        main = max(20, int(cfg.main_px))
    else:
        main = max(20, int(round(height * cfg.main_height_ratio)))
    ruby = max(12, int(round(main * cfg.ruby_ratio)))
    return main, ruby


def _fit_ruby_size(
    ruby: str,
    span_px: float,
    main_size: int,
    ruby_size: int,
    font: FontMetrics,
    cfg: FuriganaConfig,
) -> int:
    if span_px <= 0:
        return ruby_size
    w_em = font.text_em(ruby)
    if w_em <= 0 or w_em * ruby_size <= span_px:
        return ruby_size
    return max(int(main_size * cfg.ruby_min_ratio), int(span_px / w_em))


def build_ass(
    entries: list[SubtitleLine],
    width: int,
    height: int,
    font: FontMetrics,
    tokenizer: JapaneseTokenizer,
    dictionary: NameDictionary | None = None,
    cfg: FuriganaConfig | None = None,
) -> tuple[str, int, int]:
    """生成带平假名注音的 ASS 文本，返回 (ass_text, 主字号px, 注音字号px)。
    信任上游已经按真实字宽完成单行断句，仅在极端超宽行出现时统一按比例微缩全集字号兜底。
    """
    cfg = cfg or FuriganaConfig()
    dictionary = dictionary or NameDictionary()

    prepared = [(item, spans_for_text(item.text, tokenizer, dictionary)) for item in entries if item.text.strip()]

    main_size, ruby_size = compute_font_sizes(height, cfg)
    margin_x = int(round(width * cfg.margin_x_ratio))
    avail = max(100, width - 2 * margin_x)
    widest = max((font.text_em(item.text) for item, _ in prepared), default=0.0)
    if widest and widest * main_size > avail:
        main_size = max(24, int(avail / widest))
        ruby_size = max(12, int(main_size * cfg.ruby_ratio))

    bottom = cfg.bottom_px if cfg.bottom_px else int(round(height * cfg.bottom_ratio))
    main_top = height - bottom - main_size
    ruby_top = main_top - int(ruby_size * 1.25)

    ass_main = font.ass_size(main_size)
    ass_ruby = font.ass_size(ruby_size)

    lines = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {width}",
        f"PlayResY: {height}",
        "WrapStyle: 2",
        "ScaledBorderAndShadow: yes",
        "YCbCr Matrix: TV.601",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
        "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, "
        "ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, "
        "MarginL, MarginR, MarginV, Encoding",
        f"Style: JP,{font.family},{ass_main:.1f},&H00FFFFFF,&H000000FF,&H00000000,&H7F000000,"
        f"{'-1' if cfg.main_bold else '0'},0,0,0,100,100,0,0,1,{cfg.main_outline},0,7,0,0,0,1",
        f"Style: RB,{font.family},{ass_ruby:.1f},&H00FFFFFF,&H000000FF,&H00000000,&H7F000000,"
        f"{'-1' if cfg.ruby_bold else '0'},0,0,0,100,100,0,0,1,{cfg.ruby_outline},0,7,0,0,0,1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]

    for item, spans in prepared:
        text = item.text
        st_str = fmt_ass_ts(item.start)
        en_str = fmt_ass_ts(item.end)
        w_em = font.text_em(text)
        x0 = (width - w_em * main_size) / 2.0
        lines.append(
            f"Dialogue: 0,{st_str},{en_str},JP,,0,0,0,,"
            f"{{\\an7\\pos({x0:.1f},{main_top:.1f})}}{_escape_ass(text)}"
        )

        xs: list[float] = []
        off = 0.0
        for ch in text:
            xs.append(off * main_size + x0)
            off += font.char_em(ch)

        for sp in spans:
            if sp.start >= len(xs):
                continue
            span_x = xs[sp.start]
            span_w = font.text_em(text[sp.start : sp.start + sp.length]) * main_size
            rs = _fit_ruby_size(sp.reading, span_w, main_size, ruby_size, font, cfg)
            ruby_w = font.text_em(sp.reading) * rs
            rx = min(max(span_x + (span_w - ruby_w) / 2.0, 6.0), width - ruby_w - 6.0)
            fs = "" if rs == ruby_size else f"\\fs{font.ass_size(rs):.1f}"
            lines.append(
                f"Dialogue: 0,{st_str},{en_str},RB,,0,0,0,,"
                f"{{\\an7\\pos({rx:.1f},{ruby_top:.1f}){fs}}}{_escape_ass(sp.reading)}"
            )

    return "\n".join(lines) + "\n", main_size, ruby_size
