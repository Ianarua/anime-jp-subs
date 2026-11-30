# -*- coding: utf-8 -*-
"""字幕读写、字体度量、SudachiPy 分词、人名词典与平假名注音 ASS 排版。"""

from .ass_builder import build_ass, ruby_parts
from .bangumi import auto_seed_dictionary
from .dictionary import DICT_NAME, NameDictionary, collect_candidates, update_dict
from .font import FontMetrics, default_font_file, is_system_font, load_font_metrics
from .srt import fmt_ass_ts, fmt_srt_ts, load_srt, write_srt
from .tokenizer import JapaneseTokenizer, to_hiragana

__all__ = [
    "DICT_NAME",
    "FontMetrics",
    "JapaneseTokenizer",
    "NameDictionary",
    "auto_seed_dictionary",
    "build_ass",
    "collect_candidates",
    "default_font_file",
    "fmt_ass_ts",
    "fmt_srt_ts",
    "is_system_font",
    "load_font_metrics",
    "load_srt",
    "ruby_parts",
    "to_hiragana",
    "update_dict",
    "write_srt",
]
