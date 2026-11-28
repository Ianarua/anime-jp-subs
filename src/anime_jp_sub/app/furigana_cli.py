# -*- coding: utf-8 -*-
"""独立注音命令行入口（兼容根目录 furigana.py：python furigana.py in.srt -o out.ass）。"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from ..core.config import FuriganaConfig, load_config
from ..core.logging_setup import configure_logging
from ..media import probe_media
from ..subtitle import (
    JapaneseTokenizer,
    NameDictionary,
    build_ass,
    default_font_file,
    load_font_metrics,
    load_srt,
)
from ..tools import ToolRegistry


def main(argv: list[str] | None = None) -> int:
    configure_logging(log_file=None)
    ap = argparse.ArgumentParser(description="给日语 SRT 加平假名注音，输出 ASS")
    ap.add_argument("srt", help="输入 SRT 路径")
    ap.add_argument("-o", "--out", required=True, help="输出 ASS 路径")
    ap.add_argument("--video", default=None, help="片源 mkv：按其真实分辨率生成 PlayRes")
    ap.add_argument("--size", default="1920x1080", help="不给 --video 时的 PlayRes（默认 1920x1080）")
    ap.add_argument("--dict", dest="dict_path", default=None, help="人名词典路径")
    ap.add_argument("--main-px", type=int, default=None, help="强制指定主字幕字号（像素）")
    ap.add_argument("--bottom-px", type=int, default=None, help="强制指定主字幕底边距（像素）")
    args = ap.parse_args(argv)

    cfg = load_config()
    if args.video:
        tools = ToolRegistry(cfg.paths)
        w, h = probe_media(tools, Path(args.video)).resolution
    else:
        w, h = (int(x) for x in args.size.lower().split("x"))

    font = load_font_metrics(cfg.paths.font_path or default_font_file())
    tokenizer = JapaneseTokenizer()
    dictionary = NameDictionary.load(Path(args.dict_path)) if args.dict_path else NameDictionary()
    furi_cfg = FuriganaConfig(main_px=args.main_px, bottom_px=args.bottom_px)

    entries = load_srt(Path(args.srt))
    ass_text, ms, rs = build_ass(entries, w, h, font, tokenizer, dictionary, furi_cfg)
    Path(args.out).write_text(ass_text, encoding="utf-8")
    print(f"[furigana] {len(entries)} 条 -> {args.out}")
    print(
        f"[furigana] 字体 {font.family} / 主字幕 {ms}px / 注音 {rs}px / "
        f"PlayRes {w}x{h} / 行高比 {1 / font.scale:.3f}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
