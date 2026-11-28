#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""直接运行脚本入口（供 run_jp_sub.bat 与免安装运行调用）。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from anime_jp_sub.app.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
