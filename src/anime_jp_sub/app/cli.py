# -*- coding: utf-8 -*-
"""命令行入口。

子命令：
  process   处理：没有日语字幕轨的集数做 听写 → 断句 → 注音 → 无损内封（默认）
  scan      只扫描报告，不改任何文件
  doctor    环境自检（外部程序 / python 包 / 模型目录）
  version   打印版本
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .. import __version__
from .doctor import run_doctor
from ..core.logging_setup import remember_project_path, setup_console

SUBCOMMANDS = ("process", "scan", "web", "doctor", "version")


def _add_target(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "target",
        nargs="?",
        default=None,
        help="季度文件夹 / 番剧文件夹 / 单个 mkv；缺省用当前目录",
    )


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="anime-jp-sub",
        description="给日语动画 mkv 自动生成带平假名注音的日语字幕并无损内封",
    )
    ap.add_argument("--version", action="version", version=f"anime-jp-sub {__version__}")
    sub = ap.add_subparsers(dest="command")

    p = sub.add_parser("process", help="处理没有日语字幕的集数（默认）")
    _add_target(p)
    p.add_argument("--keep-srt", action="store_true", help="保留生成的字幕文件供调试")
    p.add_argument("--no-furigana", dest="furigana", action="store_false", help="不生成平假名注音，退回纯 SRT")
    p.add_argument("--no-llm", dest="use_llm", action="store_false", help="本次强制使用纯本地模式，不调用 LLM 校对")
    p.add_argument("--all", action="store_true", help="（兼容保留，无额外效果）全量扫描已是默认行为")
    p.add_argument("--download-tools", dest="download_tools", action="store_true", help="缺外部工具时自动下载到 tools/")
    p.set_defaults(furigana=True, use_llm=True)

    s = sub.add_parser("scan", help="只扫描并报告，不改动文件")
    _add_target(s)

    w = sub.add_parser("web", help="启动本地浏览器图形界面（仅本机 127.0.0.1 访问）")
    w.add_argument("--port", type=int, default=8765, help="监听端口（默认 8765）")
    w.add_argument("--no-open", action="store_true", help="启动后不自动打开浏览器")

    d = sub.add_parser("doctor", help="环境自检")
    d.add_argument("--download-tools", dest="download_tools", action="store_true", help="自动下载缺失的外部工具到 tools/")

    sub.add_parser("version", help="打印版本")
    return ap


def main(argv: list[str] | None = None) -> int:
    setup_console()
    remember_project_path()

    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv and raw_argv[0] not in SUBCOMMANDS and not raw_argv[0].startswith("-"):
        raw_argv = ["process", *raw_argv]
    elif not raw_argv:
        raw_argv = ["process"]
    elif raw_argv[0].startswith("--") and raw_argv[0] not in ("--version", "-h", "--help"):
        raw_argv = ["process", *raw_argv]

    args = build_parser().parse_args(raw_argv)
    cmd = args.command or "process"

    if cmd == "version":
        print(f"anime-jp-sub {__version__}")
        return 0
    if cmd == "doctor":
        return run_doctor(download_tools=getattr(args, "download_tools", False))
    if cmd == "web":
        from . import web
        return web.serve(port=args.port, open_browser=not args.no_open)

    from . import runner

    target = Path(args.target) if args.target else Path.cwd()
    if not target.exists():
        print(f"找不到目标：{target}")
        return 2
    if cmd == "scan":
        return runner.scan(target)
    return runner.process(
        target,
        keep_srt=args.keep_srt,
        use_furigana=args.furigana,
        use_llm=args.use_llm,
        auto_download_tools=args.download_tools,
    )


if __name__ == "__main__":
    sys.exit(main())
