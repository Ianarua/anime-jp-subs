# -*- coding: utf-8 -*-
"""外部程序（ffmpeg / MKVToolNix）按需官方源自动下载（只写项目 tools/，不碰系统）。"""

from __future__ import annotations

import hashlib
import logging
import platform
import re
import shutil
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath
from typing import Callable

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


_CONTENT_RANGE_RE = re.compile(r"^bytes\s+(\d+)-(\d+)/(\d+|\*)$", re.IGNORECASE)


def _parse_content_range(header_val: str | None) -> tuple[int, int, int | None] | None:
    if not header_val:
        return None
    m = _CONTENT_RANGE_RE.match(header_val.strip())
    if not m:
        return None
    start = int(m.group(1))
    end = int(m.group(2))
    total = None if m.group(3) == "*" else int(m.group(3))
    return start, end, total


def download_file(
    url: str,
    dest: Path,
    sha256_url: str | None = None,
    label: str = "",
    cancel_event: threading.Event | None = None,
    on_progress: Callable[[int, int, float], None] | None = None,
    max_retries: int = 3,
    retry_delay: float = 2.0,
) -> tuple[bool, str]:
    """支持断点续传、断流自动续传重试、完整性校验、取消中断、实时进度回调与 sha256 校验的文件下载。"""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")

    def _open_resp(req_headers: dict[str, str]):
        # Python 3.10 的 urllib 默认不自动跟随 HTTP 307/308（hf-mirror / HuggingFace 常用 308 跳转），手动跟进
        cur_url = url
        for _ in range(10):
            try:
                return urllib.request.urlopen(urllib.request.Request(cur_url, headers=req_headers), timeout=30)
            except urllib.error.HTTPError as he:
                if he.code in (307, 308):
                    loc = he.headers.get("Location") if he.headers else None
                    he.close()
                    if loc:
                        cur_url = urllib.parse.urljoin(cur_url, loc)
                        continue
                raise
        raise RuntimeError("重定向次数过多（307/308）")

    done = part.stat().st_size if part.exists() else 0
    if done:
        log.info("  %s发现未下完的临时文件（%.1fMB），继续下载...", label, done / 1048576)

    attempts = max(1, int(max_retries) + 1)
    last_err = ""
    completed = False

    for attempt in range(attempts):
        if cancel_event is not None and cancel_event.is_set():
            return False, f"已取消（已保存 {done / 1048576:.1f}MB，下次可断点续传）"

        done = part.stat().st_size if part.exists() else 0
        headers = dict(_UA)
        if done:
            headers["Range"] = f"bytes={done}-"

        try:
            try:
                resp = _open_resp(headers)
            except urllib.error.HTTPError as he:
                # 416 Range Not Satisfiable（例如 .part 异常偏大或服务端文件变更）：清空从头重下
                if he.code == 416 and done:
                    he.close()
                    part.unlink(missing_ok=True)
                    done = 0
                    headers.pop("Range", None)
                    resp = _open_resp(headers)
                else:
                    raise

            with resp as r:
                status = getattr(r, "status", 200)
                if done:
                    if status == 206:
                        cr = _parse_content_range(r.headers.get("Content-Range"))
                        if cr is not None and cr[0] != done:
                            # 服务端返回的续传起点与本地 .part 不一致，防止拼出损坏文件
                            raise RuntimeError(f"续传偏移不一致（期望 {done}，服务端返回 {cr[0]}），已放弃拼接")
                    else:
                        # 服务端不支持 Range 而返回 200 全量：从 0 覆写
                        done = 0

                clen = int(r.headers.get("Content-Length") or 0)
                cr_hdr = _parse_content_range(r.headers.get("Content-Range")) if status == 206 else None
                if cr_hdr is not None and cr_hdr[2] is not None:
                    total = cr_hdr[2]
                else:
                    total = (clen + done) if clen else 0

                mode = "r+b" if (done and part.exists()) else "wb"
                with part.open(mode) as f:
                    if mode == "r+b":
                        f.seek(done)
                        f.truncate(done)
                    start_done = done
                    t0 = last = time.monotonic()
                    if on_progress is not None:
                        on_progress(done, total, 0.0)
                    while True:
                        if cancel_event is not None and cancel_event.is_set():
                            if on_progress is None:
                                print()
                            return False, f"已取消（已保存 {done / 1048576:.1f}MB，下次可断点续传）"
                        chunk = r.read(262144)
                        if not chunk:
                            break
                        f.write(chunk)
                        done += len(chunk)
                        now = time.monotonic()
                        if now - last >= 0.4:
                            last = now
                            sp = max(done - start_done, 0) / max(now - t0, 0.001) / 1048576
                            if on_progress is not None:
                                on_progress(done, total, sp)
                            else:
                                pct = f"{done * 100 / total:5.1f}%" if total else "  ?  "
                                mb = f"{done / 1048576:.1f}MB" + (f"/{total / 1048576:.1f}MB" if total else "")
                                print(f"\r  {label}{pct} {mb}  {sp:.1f}MB/s", end="", flush=True)

            # 严防 TCP 静默提前 EOF 导致残缺文件被当成已完成落盘
            if done == 0:
                raise RuntimeError("服务端返回空内容（0 字节）")
            if total > 0 and done < total:
                raise RuntimeError(f"连接提前断开（已下 {done / 1048576:.1f}/{total / 1048576:.1f}MB）")
            if total > 0 and done > total:
                # 本地文件超出服务端声明大小：删掉异常 .part 防止下次继续损坏
                part.unlink(missing_ok=True)
                raise RuntimeError(f"文件大小异常（已下 {done} > 期望 {total}）")

            if on_progress is not None:
                sp_end = max(done - start_done, 0) / max(time.monotonic() - t0, 0.001) / 1048576
                on_progress(done, total or done, sp_end)
            else:
                print()
            completed = True
            break
        except Exception as exc:  # noqa: BLE001
            last_err = str(exc)
            # 客户端 HTTP 4xx（非 408/429）重试无意义，直接失败
            if isinstance(exc, urllib.error.HTTPError) and 400 <= exc.code < 500 and exc.code not in (408, 429):
                if on_progress is None:
                    print()
                return False, f"下载失败：{exc}（已下 {done / 1048576:.1f}MB，重跑可续传）"
            if attempt + 1 < attempts and not (cancel_event is not None and cancel_event.is_set()):
                log.warning("  %s下载中断（%s），%.0f 秒后自动续传重试（%d/%d）...", label, exc, retry_delay, attempt + 1, attempts - 1)
                if retry_delay > 0:
                    if cancel_event is not None:
                        if cancel_event.wait(retry_delay):
                            return False, f"已取消（已保存 {done / 1048576:.1f}MB，下次可断点续传）"
                    else:
                        time.sleep(retry_delay)
                continue
            if on_progress is None:
                print()
            return False, f"下载失败：{last_err}（已下 {done / 1048576:.1f}MB，重跑可续传）"

    if not completed:
        return False, f"下载失败：{last_err}（已下 {done / 1048576:.1f}MB，重跑可续传）"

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
