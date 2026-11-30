# -*- coding: utf-8 -*-
"""标准 logging 初始化与控制台编码保护（不再劫持 sys.stdout）。"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

from .config import PathsConfig, project_root


def setup_console() -> None:
    """在中文 Windows GBK 控制台下防止生僻符号触发 UnicodeEncodeError。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except Exception:  # noqa: BLE001
            pass


def remember_project_path() -> None:
    """把项目位置记到 %LOCALAPPDATA%\\anime-jp-sub\\home.txt，供复制出去的 .bat 找回项目。"""
    try:
        root = project_root()
        local = os.environ.get("LOCALAPPDATA")
        if root is None or not local:
            return
        d = Path(local) / "anime-jp-sub"
        d.mkdir(parents=True, exist_ok=True)
        f = d / "home.txt"
        want = str(root)
        if f.is_file() and f.read_text(encoding="utf-8", errors="replace").strip() == want:
            return
        f.write_text(want + "\n", encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


def resolve_log_file(target: Path, paths: PathsConfig) -> Path | None:
    if os.environ.get("ANIME_JP_SUB_NO_LOG"):
        return None
    if paths.log_dir is not None:
        return paths.log_dir / "anime_jp_sub.log"
    base = target if target.is_dir() else target.parent
    return base / "anime_jp_sub.log"


def configure_logging(log_file: Path | None = None, level: int = logging.INFO) -> list[logging.Handler]:
    """配置 anime_jp_sub 命名空间日志器（输出到控制台 + 可选追加写入日志文件）。"""
    setup_console()
    logger = logging.getLogger("anime_jp_sub")
    logger.setLevel(level)
    logger.propagate = False

    # 清理旧 handler（保留标记了 _persistent 的订阅器，如 Web SSE 日志流）
    for h in list(logger.handlers):
        if getattr(h, "_persistent", False):
            continue
        logger.removeHandler(h)
        try:
            h.close()
        except Exception:  # noqa: BLE001
            pass

    handlers: list[logging.Handler] = []
    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(console)
    handlers.append(console)

    if log_file is not None:
        try:
            log_file.parent.mkdir(parents=True, exist_ok=True)
            fh = logging.FileHandler(log_file, mode="a", encoding="utf-8")
            fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%Y-%m-%d %H:%M:%S"))
            logger.addHandler(fh)
            handlers.append(fh)
        except Exception as exc:  # noqa: BLE001
            logger.warning("打不开日志文件 %s：%s（仅在控制台输出）", log_file, exc)

    return handlers


def close_logging(handlers: list[logging.Handler]) -> None:
    """释放日志 handler（尤其关闭 FileHandler，避免 Windows 上锁住日志文件）。"""
    logger = logging.getLogger("anime_jp_sub")
    for h in handlers:
        logger.removeHandler(h)
        try:
            h.close()
        except Exception:  # noqa: BLE001
            pass

