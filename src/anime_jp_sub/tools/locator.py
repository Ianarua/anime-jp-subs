# -*- coding: utf-8 -*-
"""外部命令行工具探测与子进程封装（无全局隐式状态，支持显式注入）。"""

from __future__ import annotations

import logging
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from ..core.config import PathsConfig

log = logging.getLogger(__name__)

TOOL_KEYS = ("ffmpeg", "ffprobe", "mkvmerge", "mkvpropedit")

_EXE_NAMES: dict[str, tuple[str, ...]] = {
    "ffmpeg": ("ffmpeg.exe", "ffmpeg"),
    "ffprobe": ("ffprobe.exe", "ffprobe"),
    "mkvmerge": ("mkvmerge.exe", "mkvmerge"),
    "mkvpropedit": ("mkvpropedit.exe", "mkvpropedit"),
}

_VERSION_ARGS: dict[str, tuple[str, ...]] = {
    "ffmpeg": ("-version",),
    "ffprobe": ("-version",),
    "mkvmerge": ("--version",),
    "mkvpropedit": ("--version",),
}

_TOOL_RELPATHS: dict[str, tuple[str, ...]] = {
    "ffmpeg": ("ffmpeg", "bin", "ffmpeg.exe"),
    "ffprobe": ("ffmpeg", "bin", "ffprobe.exe"),
    "mkvmerge": ("mkvtoolnix", "mkvmerge.exe"),
    "mkvpropedit": ("mkvtoolnix", "mkvpropedit.exe"),
}

_ENV_HINTS: dict[str, str] = {
    "ffmpeg": "ANIME_JP_SUB_FFMPEG",
    "ffprobe": "ANIME_JP_SUB_FFPROBE",
    "mkvmerge": "ANIME_JP_SUB_MKVMERGE",
    "mkvpropedit": "ANIME_JP_SUB_MKVPROPEDIT",
}


def run_cmd(cmd: list[str], timeout: int = 600, capture: bool = True) -> tuple[int, str]:
    """执行子进程（列表传参，不拼 shell 字符串）。返回 (returncode, stdout+stderr)。"""
    if not capture:
        cp = subprocess.run(cmd, timeout=timeout)
        return cp.returncode, ""
    cp = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    return cp.returncode, (cp.stdout or "") + (cp.stderr or "")


@dataclass(slots=True)
class ToolLocation:
    path: str
    source: str
    version: str = ""


class ToolRegistry:
    """按 环境变量/config.ini -> 系统 PATH -> 项目 tools/ 顺序定位外部可执行文件。"""

    def __init__(self, paths: PathsConfig):
        self.paths = paths
        self._cache: dict[str, ToolLocation] = {}
        self._verified: dict[str, tuple[bool, str]] = {}

    def clear_cache(self, keys: tuple[str, ...] | None = None) -> None:
        if keys is None:
            self._cache.clear()
            return
        for k in keys:
            self._cache.pop(k, None)

    def _probe_version(self, path: str, key: str) -> tuple[bool, str]:
        if path in self._verified:
            return self._verified[path]
        try:
            code, out = run_cmd([path, *_VERSION_ARGS.get(key, ("--version",))], timeout=30)
            first = next((line.strip() for line in out.splitlines() if line.strip()), "")
            res = (code == 0 and bool(first), first)
        except Exception:  # noqa: BLE001
            res = (False, "")
        self._verified[path] = res
        return res

    def locate(self, key: str) -> ToolLocation | None:
        if key in self._cache:
            return self._cache[key]

        configured = getattr(self.paths, key, "")
        if configured:
            p = Path(configured)
            if p.is_file():
                ok, ver = self._probe_version(str(p), key)
                if ok:
                    loc = ToolLocation(str(p), f"环境变量/config.ini（{_ENV_HINTS[key]}）", ver)
                    self._cache[key] = loc
                    return loc
            log.warning("配置的 %s 不可用（路径不存在或无法执行）：%s", key, configured)

        for exe in _EXE_NAMES[key]:
            found = shutil.which(exe)
            if found:
                ok, ver = self._probe_version(found, key)
                if ok:
                    loc = ToolLocation(found, "系统 PATH", ver)
                    self._cache[key] = loc
                    return loc

        bundled = self.paths.tools_dir.joinpath(*_TOOL_RELPATHS[key])
        if bundled.is_file():
            ok, ver = self._probe_version(str(bundled), key)
            if ok:
                loc = ToolLocation(str(bundled), "项目 tools/（自动下载）", ver)
                self._cache[key] = loc
                return loc

        return None

    def require(self, key: str) -> str:
        loc = self.locate(key)
        if loc is not None:
            return loc.path
        raise RuntimeError(
            f"找不到 {key}。请安装后放进 PATH、设置 {_ENV_HINTS[key]}、"
            f"或在 config.ini 的 [paths] 中配置，也可以加 --download-tools 自动下载到 tools/。"
        )

    def missing(self, keys: tuple[str, ...] = TOOL_KEYS) -> list[str]:
        return [k for k in keys if self.locate(k) is None]
