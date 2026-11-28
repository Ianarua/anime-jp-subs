#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""独立注音脚本入口：python scripts/furigana.py in.srt -o out.ass --video in.mkv"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from anime_jp_sub.app.furigana_cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
