# -*- coding: utf-8 -*-
"""外部程序（ffmpeg / MKVToolNix）按需官方源自动下载（只写项目 tools/，不碰系统）。"""

from __future__ import annotations

import hashlib
import logging
import platform
import re
import shutil
import sys
import time
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath

from .locator import TOOL_KEYS, ToolRegistry

log = logging.getLogger(__name__)

FFMPEG_ZIP_URL = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
MKVTOOLNIX_INDEX = "https://mkvtoolnix.download/windows/releases/"
_UA = {"User-Agent": f"anime-jp-sub (windows; python {platform.python_version()})"}
_MKV_CLI = ("mkvmerge.exe", "mkvpropedit.exe", "mkvextract.exe", "mkvinfo.exe")

_BUNDLES = {
    "ffmpeg": ("ffmpeg", "ffprobe"),
    "mkvtoolnix": ("mkvmerge", "mkvpropedit"),
}
_BUNDLE_DESC = {
    "ffmpeg": "ffmpeg + ffprobe（约 110MB）",
    "mkvtoolnix": "mkvmerge + mkvpropedit（约 88MB）",
}


def _http_read(url: str, timeout: int = 60) -> bytes:
    with urllib.request.urlopen(urllib.request.Request(url, headers=_UA), timeout=timeout) as r:
        return r.read()


def _check_sha256(path: Path, sha256_url: str) -> tuple[bool, str]:
    try:
        txt = _http_read(sha256_url, timeout=60).decode("utf-8", "replace")
    except Exception as exc:  # noqa: BLE001
        return True, f"（拿不到官方 sha256，跳过校验：{exc}）"
    m = re.search(r"\b([0-9a-fA-F]{64})\b", txt)
    if not m:
        return True, "（官方 sha256 格式不认识，跳过校验）"
    want = m.group(1).lower()
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    got = h.hexdigest()
    if got != want:
        return False, f"sha256 校验失败：期望 {want[:16]}…，实际 {got[:16]}…"
    return True, "sha256 校验通过"


def download_file(url: str, dest: Path, sha256_url: str | None = None, label: str = "") -> tuple[bool, str]:
    """支持断点续传与 sha256 校验的文件下载。"""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    done = part.stat().st_size if part.exists() else 0
    headers = dict(_UA)
    if done:
        headers["Range"] = f"bytes={done}-"
        log.info("  %s发现未下完的临时文件（%.1fMB），继续下载...", label, done / 1048576)
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=60) as r, part.open("ab" if done else "wb") as f:
            if done and getattr(r, "status", 200) != 206:
                f.seek(0)
                f.truncate()
                done = 0
            total = int(r.headers.get("Content-Length") or 0) + done
            t0 = last = time.monotonic()
            while True:
                chunk = r.read(262144)
                if not chunk:
                    break
                f.write(chunk)
                done += len(chunk)
                now = time.monotonic()
                if now - last >= 0.5:
                    last = now
                    pct = f"{done * 100 / total:5.1f}%" if total else "  ?  "
                    mb = f"{done / 1048576:.1f}MB" + (f"/{total / 1048576:.1f}MB" if total else "")
                    sp = done / max(now - t0, 0.001) / 1048576
                    print(f"\r  {label}{pct} {mb}  {sp:.1f}MB/s", end="", flush=True)
        print()
    except Exception as exc:  # noqa: BLE001
        print()
        return False, f"下载失败：{exc}（已下 {done / 1048576:.1f}MB，重跑可续传）"

    if sha256_url:
        ok, msg = _check_sha256(part, sha256_url)
        log.info("  %s%s", label, msg)
        if not ok:
            part.unlink(missing_ok=True)
            return False, msg
    part.replace(dest)
    return True, "ok"


def _zip_one_dir(zip_path: Path, marker: str, dest_dir: Path, only: set[str] | None = None) -> int:
    dest_dir.mkdir(parents=True, exist_ok=True)
    count = 0
    with zipfile.ZipFile(zip_path) as z:
        infos = [i for i in z.infolist() if not i.is_dir()]
        hit = next((i for i in infos if PurePosixPath(i.filename).name.lower() == marker.lower()), None)
        if hit is None:
            return 0
        folder = PurePosixPath(hit.filename).parent
        for i in infos:
            p = PurePosixPath(i.filename)
            if p.parent != folder:
                continue
            if only is not None and p.name.lower() not in only:
                continue
            with z.open(i) as src, (dest_dir / p.name).open("wb") as out:
                shutil.copyfileobj(src, out)
            count += 1
    return count


def _latest_mkvtoolnix_version() -> str:
    html = _http_read(MKVTOOLNIX_INDEX, timeout=60).decode("utf-8", "replace")
    names = re.findall(r'<span class="name">([^<]+)/</span>', html)
    vers = [n for n in names if re.fullmatch(r"\d+(\.\d+)*", n)]
    if not vers:
        raise RuntimeError("未能从 MKVToolNix 官方目录页解析版本号")
    return max(vers, key=lambda s: [int(x) for x in s.split(".")])


def install_ffmpeg(tools_root: Path) -> tuple[bool, str]:
    dl = tools_root / "_download"
    zip_path = dl / "ffmpeg-release-essentials.zip"
    log.info("  下载 ffmpeg（官方 gyan.dev，约 110MB）...")
    ok, msg = download_file(FFMPEG_ZIP_URL, zip_path, FFMPEG_ZIP_URL + ".sha256", label="ffmpeg ")
    if not ok:
        return False, msg
    bin_dir = tools_root / "ffmpeg" / "bin"
    try:
        n = _zip_one_dir(zip_path, "ffmpeg.exe", bin_dir)
    except Exception as exc:  # noqa: BLE001
        return False, f"解压失败：{exc}"
    if not n:
        return False, "压缩包里没找到 ffmpeg.exe"
    zip_path.unlink(missing_ok=True)
    log.info("  解出 %d 个文件到 %s", n, bin_dir)
    return True, "ok"


def install_mkvtoolnix(tools_root: Path) -> tuple[bool, str]:
    dl = tools_root / "_download"
    try:
        ver = _latest_mkvtoolnix_version()
        bits = "32" if platform.machine().lower() in ("x86", "i386", "i686") else "64"
        url = f"{MKVTOOLNIX_INDEX}{ver}/mkvtoolnix-{bits}-bit-{ver}.zip"
        zip_path = dl / f"mkvtoolnix-{ver}.zip"
        log.info("  下载 MKVToolNix %s（官方，约 88MB）...", ver)
        ok, msg = download_file(url, zip_path, url + ".sha256", label="mkvtoolnix ")
    except Exception as exc:  # noqa: BLE001
        return False, f"获取最新版失败：{exc}"
    if not ok:
        return False, msg
    dest = tools_root / "mkvtoolnix"
    try:
        n = _zip_one_dir(zip_path, "mkvmerge.exe", dest, only={x.lower() for x in _MKV_CLI})
    except Exception as exc:  # noqa: BLE001
        return False, f"解压失败：{exc}"
    if not n:
        return False, "压缩包里没找到 mkvmerge.exe"
    zip_path.unlink(missing_ok=True)
    log.info("  解出 %d 个文件到 %s", n, dest)
    return True, "ok"


_INSTALLERS = {
    "ffmpeg": install_ffmpeg,
    "mkvtoolnix": install_mkvtoolnix,
}


def ensure_tools(
    registry: ToolRegistry,
    keys: tuple[str, ...] = TOOL_KEYS,
    auto_download: bool = False,
) -> bool:
    """确认外部工具就位；缺的时候按交互策略决定是否下载到项目 tools/。"""
    need = registry.missing(keys)
    if not need:
        return True

    bundles = [b for b in ("ffmpeg", "mkvtoolnix") if any(k in need for k in _BUNDLES[b])]
    log.warning("\n缺少外部程序：%s", "、".join(need))
    for b in bundles:
        log.info("  （可自动下到项目 tools/：%s，不装进系统）", _BUNDLE_DESC[b])

    if auto_download:
        log.info("  开始自动下载（--download-tools）...")
    elif sys.stdin.isatty():
        try:
            ans = input("  现在自动下载吗？[y/N] ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            ans = ""
        if not ans.startswith("y"):
            log.info("  已跳过。也可自行安装后放进 PATH 或写进 config.ini。")
            return False
    else:
        log.info("  非交互运行，不自动下载。请加 --download-tools 或自行安装。")
        return False

    for b in bundles:
        ok, msg = _INSTALLERS[b](registry.paths.tools_dir)
        if not ok:
            log.error("  [X] %s 安装失败：%s", b, msg)
            return False

    registry.clear_cache(tuple(need))
    still = registry.missing(keys)
    if still:
        log.error("  [X] 安装后仍找不到：%s", "、".join(still))
        return False
    log.info("  外部程序就位 √")
    return True
