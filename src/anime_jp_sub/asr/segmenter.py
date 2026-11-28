# -*- coding: utf-8 -*-
"""极简日语断句器（V4）：尊重 Whisper 语义段 + SudachiPy 合法词边界 + 首词 DTW 拉偏修正。

彻底摒弃旧版 800 行 VAD 暴力重铺与 Janome 碎片语法魔数规则，只保留 4 条清晰原则：
  1. 句末标点（。！？!?…）在合法词界上切分；
  2. 真实长停顿（>= pause_cut_s）切分；若停顿因 Whisper DTW 偏移落在词内部，则左移到最近词首；
  3. 超过单行像素宽度上限（画面 80%）时，在 SudachiPy 合法词界里选离中点最近、停顿最大的切点；
  4. 修正首词 DTW 拉偏：若句首 token 被拉到前面静音里（与第二词间隔 > first_token_gap_s），
     将其起点拉回到第二词前，恢复精准开口时间。
"""

from __future__ import annotations

from ..core.config import FuriganaConfig, SegmentConfig
from ..core.models import SubtitleLine, TranscriptSegment, Word
from ..subtitle.ass_builder import compute_font_sizes
from ..subtitle.font import FontMetrics
from ..subtitle.tokenizer import JapaneseTokenizer

_END_PUNCT = set("。！？!?…")
_COMMA_PUNCT = set("、,")


def segment_transcript(
    segments: list[TranscriptSegment],
    tokenizer: JapaneseTokenizer,
    font: FontMetrics,
    video_size: tuple[int, int] = (1920, 1080),
    seg_cfg: SegmentConfig | None = None,
    furi_cfg: FuriganaConfig | None = None,
) -> list[SubtitleLine]:
    seg_cfg = seg_cfg or SegmentConfig()
    furi_cfg = furi_cfg or FuriganaConfig()

    width, height = video_size
    main_px, _ = compute_font_sizes(height, furi_cfg)
    max_width_px = max(100.0, width * seg_cfg.line_width_ratio)
    max_chars_cap = furi_cfg.max_chars

    def fits_one_line(text: str) -> bool:
        if max_chars_cap and len(text) > max_chars_cap:
            return False
        return font.text_em(text) * main_px <= max_width_px

    def split_words(ws: list[Word]) -> list[list[Word]]:
        raw_text = "".join(w.text for w in ws)
        stripped = raw_text.strip()
        if not stripped or len(ws) <= 1:
            return [ws] if stripped else []

        legal = tokenizer.legal_cut_positions(raw_text)
        bounds: list[tuple[int, int, float, str]] = []
        acc = 0
        for i, w in enumerate(ws):
            acc += len(w.text)
            if i < len(ws) - 1:
                gap = ws[i + 1].start - w.end
                prev_ch = w.text.strip()[-1:] if w.text.strip() else ""
                bounds.append((i + 1, acc, gap, prev_ch))

        # 1. 句末标点（位于合法词界）
        for w_idx, c_pos, _gap, prev_ch in bounds:
            if prev_ch in _END_PUNCT and c_pos in legal:
                return split_words(ws[:w_idx]) + split_words(ws[w_idx:])

        # 2. 真实长停顿（若因 DTW 偏移落在词内部，则左移到最近合法词首，绝不劈词）
        for w_idx, c_pos, gap, _prev_ch in bounds:
            if gap >= seg_cfg.pause_cut_s:
                if c_pos in legal:
                    return split_words(ws[:w_idx]) + split_words(ws[w_idx:])
                left = [b[0] for b in bounds if b[0] < w_idx and b[1] in legal and (c_pos - b[1]) <= 4]
                if left:
                    cut = left[-1]
                    return split_words(ws[:cut]) + split_words(ws[cut:])

        # 3. 单行放得下就保持整句
        if fits_one_line(stripped):
            return [ws]

        # 4. 超宽：优先在合法词界里找离中点最近、带逗号或停顿的切点
        mid = len(raw_text) / 2.0
        best_cut: int | None = None
        best_score = float("inf")
        for w_idx, c_pos, gap, prev_ch in bounds:
            is_legal = c_pos in legal
            is_comma = prev_ch in _COMMA_PUNCT
            score = (
                abs(c_pos - mid)
                - (25.0 if is_legal else 0.0)
                - (8.0 if is_comma else 0.0)
                - min(max(gap, 0.0), 0.5) * 15.0
            )
            if score < best_score:
                best_score = score
                best_cut = w_idx

        if best_cut is None or best_cut <= 0 or best_cut >= len(ws):
            return [ws]
        return split_words(ws[:best_cut]) + split_words(ws[best_cut:])

    lines: list[SubtitleLine] = []
    for seg in segments:
        if not seg.words:
            if seg.text.strip():
                st = max(0.0, seg.start - seg_cfg.lead_in_s)
                en = max(st + seg_cfg.min_show_s, seg.end)
                lines.append(SubtitleLine(start=st, end=en, text=seg.text.strip()))
            continue

        for sub in split_words(seg.words):
            txt = "".join(w.text for w in sub).strip()
            if not txt:
                continue
            st = sub[0].start
            # 修正 Whisper DTW 首词被吸附到前一句尾部静音的偏移
            if len(sub) >= 2 and (sub[1].start - sub[0].start) > seg_cfg.first_token_gap_s:
                est = min(0.35, max(0.12, len(sub[0].text.strip()) * 0.12))
                st = max(st, sub[1].start - est)
            st = max(0.0, st - seg_cfg.lead_in_s)
            en = max(st + seg_cfg.min_show_s, sub[-1].end)
            lines.append(SubtitleLine(start=st, end=en, text=txt))

    lines.sort(key=lambda x: x.start)
    for i in range(len(lines) - 1):
        limit_end = lines[i + 1].start - seg_cfg.min_gap_s
        if lines[i].end > limit_end:
            lines[i].end = max(lines[i].start + 0.25, limit_end)
    return lines
