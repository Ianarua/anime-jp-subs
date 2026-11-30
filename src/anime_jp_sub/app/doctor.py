# -*- coding: utf-8 -*-
"""环境自检命令（外部工具 / 模型目录 / Python 依赖）。"""

from __future__ import annotations

import logging
import sys

from ..asr import inspect_compute_device, inspect_model
from ..core.config import load_config
from ..core.logging_setup import configure_logging
from ..tools import TOOL_KEYS, ToolRegistry, ensure_tools

log = logging.getLogger(__name__)


def check_python_deps(need_furigana: bool = True) -> str | None:
    mods = ["faster_whisper", "sudachipy"]
    if need_furigana:
        mods.append("PIL")
    missing = []
    for mod in mods:
        try:
            __import__(mod)
        except Exception as exc:  # noqa: BLE001
            missing.append(f"{mod} ({exc})")
    if missing:
        return "缺少 Python 依赖：" + "、".join(missing) + "（请运行 pip install -r requirements.txt）"
    return None


def run_doctor(download_tools: bool = False) -> int:
    configure_logging(log_file=None)
    cfg = load_config()
    tools = ToolRegistry(cfg.paths)
    log.info("环境检查：")
    ok = True

    if download_tools:
        ensure_tools(tools, auto_download=True)
    elif tools.missing() and sys.stdin.isatty():
        ensure_tools(tools, auto_download=False)

    for key in TOOL_KEYS:
        loc = tools.locate(key)
        if loc is None:
            ok = False
            log.info("  × %-12s 没找到（放进 PATH / 写进 config.ini / 或加 --download-tools）", key)
        else:
            log.info("  √ %-12s %s\n      来源 %s｜%s", key, loc.path, loc.source, loc.version[:60])

    log.info("  自动下载目录: %s（不影响系统，删掉即还原）", cfg.paths.tools_dir)

    compute = inspect_compute_device(cfg.asr.compute_type)
    if compute["status"] == "ready":
        log.info("  √ 计算设备    %s", compute["label"])
    elif compute["status"] == "warn":
        log.info("  ! 计算设备    %s", compute["label"])
        log.info("      %s", compute["hint"])
    else:
        log.info("  - 计算设备    %s（%s）", compute["label"], compute["hint"])

    model_info = inspect_model(cfg.model_path)
    if model_info["ok"]:
        log.info("  √ 模型        就位（%s，%d/%d 文件）", cfg.model_path, model_info["present_count"], model_info["total_count"])
    else:
        ok = False
        log.info("  × 模型        未就位（%d/%d，目录：%s）：", model_info["present_count"], model_info["total_count"], cfg.model_path)
        for item in model_info["files"]:
            mark = "√" if item["ok"] else "×"
            log.info("      %s %-26s %s", mark, item["name"], item["size_text"])
        log.info("      仓库：%s  镜像：%s", model_info["repo"], model_info["mirror_url"])

    for mod in ("faster_whisper", "sudachipy", "PIL"):
        try:
            __import__(mod)
            log.info("  √ python 包 %s", mod)
        except Exception as exc:  # noqa: BLE001
            ok = False
            log.info("  × python 包 %s: %s", mod, exc)

    if cfg.llm.enabled and cfg.llm.api_key:
        log.info("  √ LLM 校对    已启用（%s @ %s）", cfg.llm.model, cfg.llm.base_url)
    elif cfg.llm.explicitly_disabled:
        log.info("  - LLM 校对    已关闭（纯本地模式）")
    else:
        log.info("  - LLM 校对    未配置 API Key（可选，不配置则走纯本地模式）")

    return 0 if ok else 1
