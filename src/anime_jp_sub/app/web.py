# -*- coding: utf-8 -*-
"""零依赖本地 Web UI 服务（Python 标准库 http.server + SSE 实时日志流）。

仅绑定 127.0.0.1 本机回环，不引入任何第三方 Web 框架依赖。
"""

from __future__ import annotations

import json
import logging
import os
import queue
import string
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .. import __version__
from ..asr import download_model, inspect_compute_device, inspect_model, test_llm_connection
from ..core.config import infer_llm_provider, load_config, load_llm_profiles, save_llm_preference, save_model_dir
from ..subtitle.dictionary import DICT_NAME, load_structured_dict, save_structured_dict
from ..tools import TOOL_KEYS, ToolRegistry, ensure_tools
from . import runner

log = logging.getLogger(__name__)

_WEB_DIR = Path(__file__).resolve().parent.parent / "assets" / "web"


class _QueueLogHandler(logging.Handler):
    """把 anime_jp_sub 日志实时推给前端 SSE 订阅者。"""

    _persistent = True

    def __init__(self, state: WebState):
        super().__init__()
        self._state = state
        self.setFormatter(logging.Formatter("%(message)s"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record)
            self._state.publish("log", {"text": msg, "level": record.levelname.lower()})
        except Exception:  # noqa: BLE001
            pass


class WebState:
    """管理单任务串行执行、日志历史缓冲与 SSE 广播。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.running: bool = False
        self.cancelling: bool = False
        self.task_name: str = ""
        self.last_exit_code: int | None = None
        self.last_folders: list[str] = []
        self.recent_folders: list[str] = []
        self.process_seq: int = 0
        self.progress: dict[str, Any] | None = None
        self._cancel_event: threading.Event | None = None
        self.history: list[dict[str, Any]] = []
        self._subs: list[queue.Queue[dict[str, Any]]] = []

    def update_progress(self, info: dict[str, Any]) -> None:
        snap = dict(info)
        with self._lock:
            self.progress = snap
        self.publish("progress", snap)

    def request_cancel(self) -> bool:
        with self._lock:
            if not self.running or self._cancel_event is None:
                return False
            self._cancel_event.set()
            self.cancelling = True
            task = self.task_name
        self.publish("log", {"text": "[!] 收到中途取消请求，正在安全停止当前步骤...", "level": "warning"})
        self.publish("state", {"running": True, "cancelling": True, "task": task})
        return True

    def _record_folders_locked(self, folders: list[str]) -> None:
        clean = [f for f in dict.fromkeys(folders) if f]
        if not clean:
            return
        self.last_folders = clean
        merged = list(clean)
        for f in self.recent_folders:
            if f not in merged:
                merged.append(f)
        self.recent_folders = merged[:6]

    def subscribe(self) -> tuple[list[dict[str, Any]], queue.Queue[dict[str, Any]]]:
        q: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=500)
        with self._lock:
            snap = list(self.history[-300:])
            self._subs.append(q)
        return snap, q

    def unsubscribe(self, q: queue.Queue[dict[str, Any]]) -> None:
        with self._lock:
            if q in self._subs:
                self._subs.remove(q)

    def publish(self, event: str, data: dict[str, Any]) -> None:
        item = {"event": event, "data": data, "ts": time.strftime("%H:%M:%S")}
        with self._lock:
            if event == "log":
                self.history.append(item)
                if len(self.history) > 1000:
                    self.history = self.history[-600:]
            subs = list(self._subs)
        for q in subs:
            try:
                q.put_nowait(item)
            except queue.Full:
                pass

    def start_job(self, name: str, fn, folders: list[str] | None = None) -> bool:
        cancel_ev = threading.Event()
        with self._lock:
            if self.running:
                return False
            self.running = True
            self.cancelling = False
            self.task_name = name
            self.last_exit_code = None
            self.progress = None
            self._cancel_event = cancel_ev
            self.history.clear()
            if folders:
                self._record_folders_locked(folders)

        self.publish("state", {"running": True, "cancelling": False, "task": name})

        def _worker() -> None:
            logger = logging.getLogger("anime_jp_sub")
            q_handler = _QueueLogHandler(self)
            logger.addHandler(q_handler)
            rc = 1
            try:
                try:
                    rc = int(fn(cancel_ev, self.update_progress))
                except TypeError:
                    rc = int(fn())
            except Exception as exc:  # noqa: BLE001
                self.publish("log", {"text": f"[X] 任务异常：{exc}", "level": "error"})
                rc = 1
            finally:
                logger.removeHandler(q_handler)
                with self._lock:
                    self.running = False
                    self.cancelling = False
                    self._cancel_event = None
                    self.last_exit_code = rc
                    if folders:
                        self._record_folders_locked(folders)
                        self.process_seq += 1
                    payload = {
                        "running": False,
                        "cancelling": False,
                        "task": name,
                        "exit_code": rc,
                        "last_folders": list(self.last_folders),
                        "recent_folders": list(self.recent_folders),
                        "process_seq": self.process_seq,
                    }
                self.publish("state", payload)

        threading.Thread(target=_worker, daemon=True).start()
        return True


def collect_status(state: WebState) -> dict[str, Any]:
    cfg = load_config()
    tools = ToolRegistry(cfg.paths)
    tool_items = []
    for k in TOOL_KEYS:
        loc = tools.locate(k)
        tool_items.append({
            "key": k,
            "ok": loc is not None,
            "path": loc.path if loc else "",
            "source": loc.source if loc else "",
            "version": (loc.version[:64] if loc else ""),
        })

    model_info = inspect_model(cfg.model_path)
    compute_info = inspect_compute_device(cfg.asr.compute_type)
    py_pkgs = []
    for mod in ("faster_whisper", "sudachipy", "PIL"):
        try:
            __import__(mod)
            py_pkgs.append({"name": mod, "ok": True})
        except Exception:  # noqa: BLE001
            py_pkgs.append({"name": mod, "ok": False})

    return {
        "version": __version__,
        "running": state.running,
        "cancelling": state.cancelling,
        "task": state.task_name,
        "last_exit_code": state.last_exit_code,
        "last_folders": list(state.last_folders),
        "recent_folders": list(state.recent_folders),
        "process_seq": state.process_seq,
        "progress": dict(state.progress) if state.progress else None,
        "compute": compute_info,
        "tools": tool_items,
        "tools_ok": all(t["ok"] for t in tool_items),
        "model": model_info,
        "python_packages": py_pkgs,
        "llm": {
            "enabled": cfg.llm.enabled and bool(cfg.llm.api_key),
            "explicitly_disabled": cfg.llm.explicitly_disabled,
            "has_api_key": bool(cfg.llm.api_key),
            "api_key": cfg.llm.api_key,
            "base_url": cfg.llm.base_url,
            "model": cfg.llm.model,
            "provider": infer_llm_provider(cfg.llm.base_url),
            "profiles": load_llm_profiles(),
            "disable_thinking": cfg.llm.disable_thinking,
        },
    }


def _resolve_anime_folders(targets: list[Path]) -> list[str]:
    """从目标路径列表（文件 / 番剧目录 / 季度目录）提取去重后的实际番剧目录列表。"""
    folders: list[str] = []
    seen: set[str] = set()

    def _add(p: Path) -> None:
        key = str(p)
        if key not in seen:
            seen.add(key)
            folders.append(key)

    for t in targets:
        if t.is_file():
            _add(t.parent)
        elif t.is_dir():
            vids = sorted(
                (p for p in t.rglob("*") if runner.is_video_file(p)),
                key=lambda x: str(x).lower(),
            )
            if vids:
                for m in vids:
                    _add(m.parent)
            else:
                _add(t)
    return folders


def _open_folder_in_explorer(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    resolved = str(folder.resolve())
    if os.name == "nt":
        # 用 explorer.exe 子进程打开，避免工作线程中 os.startfile/ShellExecute 受 COM STA 限制静默失效
        subprocess.Popen(["explorer.exe", resolved])
    elif sys.platform == "darwin":
        subprocess.Popen(["open", resolved])
    else:
        subprocess.Popen(["xdg-open", resolved])


def _pick_folder_native(initial_dir: Path | None = None, title: str = "选择 Whisper 模型存放目录") -> Path | None:
    """在独立子进程中呼出系统原生文件夹选择弹窗（Windows 10/11 原生 Explorer 样式，HiDPI 清晰且置顶）。"""
    init_str = ""
    if initial_dir is not None:
        cur = Path(initial_dir)
        for cand in (cur, cur.parent, cur.parent.parent):
            if cand.is_dir():
                init_str = str(cand.resolve())
                break

    script = (
        "import ctypes, sys, tkinter as tk\n"
        "from tkinter import filedialog\n"
        "try:\n"
        "    ctypes.windll.shcore.SetProcessDpiAwareness(1)\n"
        "except Exception:\n"
        "    pass\n"
        "root = tk.Tk()\n"
        "root.withdraw()\n"
        "root.attributes('-topmost', True)\n"
        "root.update()\n"
        "kw = {'parent': root, 'title': sys.argv[2], 'mustexist': False}\n"
        "if sys.argv[1]:\n"
        "    kw['initialdir'] = sys.argv[1]\n"
        "path = filedialog.askdirectory(**kw)\n"
        "root.destroy()\n"
        "if path:\n"
        "    print(path)\n"
    )
    kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": 300,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    cp = subprocess.run([sys.executable, "-c", script, init_str, title], **kwargs)
    if cp.returncode != 0:
        err = (cp.stderr or cp.stdout or "").strip()
        raise RuntimeError(err or f"系统文件夹选择弹窗退出码 {cp.returncode}")
    picked = (cp.stdout or "").strip()
    return Path(picked) if picked else None


def list_fs_entries(path_str: str = "") -> dict[str, Any]:
    """列出本地磁盘盘符或指定目录下的子文件夹与 .mkv 文件（供网页内置浏览器使用）。"""
    path_str = path_str.strip()
    if not path_str:
        roots = []
        if os.name == "nt":
            for letter in string.ascii_uppercase:
                drive = Path(f"{letter}:\\")
                if drive.exists():
                    roots.append({"name": f"{letter}:\\", "path": str(drive), "kind": "dir"})
        else:
            roots.append({"name": "/", "path": "/", "kind": "dir"})
            home = Path.home()
            if home.is_dir():
                roots.append({"name": f"主目录 ({home})", "path": str(home), "kind": "dir"})
        return {"current": "", "parent": "", "has_dict": False, "entries": roots}

    cur = Path(path_str)
    if cur.is_file():
        cur = cur.parent
    if not cur.is_dir():
        raise FileNotFoundError(f"目录不存在：{cur}")

    parent = "" if cur.parent == cur else str(cur.parent)
    dirs: list[dict[str, Any]] = []
    files: list[dict[str, Any]] = []
    try:
        for child in cur.iterdir():
            try:
                if child.is_dir():
                    if child.name.startswith(".") or child.name in ("$RECYCLE.BIN", "System Volume Information"):
                        continue
                    dirs.append({"name": child.name, "path": str(child), "kind": "dir"})
                elif child.is_file() and (child.suffix.lower() in runner.VIDEO_EXTS or child.suffix.lower() == ".mka"):
                    size_mb = round(child.stat().st_size / 1_048_576, 1)
                    suf = child.suffix.lower()
                    kind = "mkv" if suf in (".mkv", ".mka") else "video"
                    files.append({
                        "name": child.name,
                        "path": str(child),
                        "kind": kind,
                        "ext": suf.lstrip(".").upper(),
                        "size_mb": size_mb,
                    })
            except OSError:
                continue
    except PermissionError as exc:
        raise PermissionError(f"无权限访问该目录：{cur}") from exc

    dirs.sort(key=lambda x: x["name"].lower())
    files.sort(key=lambda x: x["name"].lower())
    return {
        "current": str(cur),
        "parent": parent,
        "has_dict": (cur / DICT_NAME).is_file(),
        "entries": dirs + files,
    }


def make_handler(state: WebState):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, data: Any, status: int = 200) -> None:
            raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-App", "anime-jp-sub")
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0:
                return {}
            body = self.rfile.read(min(length, 2_000_000))
            return json.loads(body.decode("utf-8"))

        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path

            if path in ("/", "/index.html"):
                html_file = _WEB_DIR / "index.html"
                if not html_file.is_file():
                    self._send_json({"error": "前端文件缺失"}, status=500)
                    return
                raw = html_file.read_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(raw)
                return

            if path == "/api/ping":
                self._send_json({"app": "anime-jp-sub", "version": __version__})
                return

            if path == "/api/status":
                self._send_json(collect_status(state))
                return

            if path == "/api/fs/list":
                qs = urllib.parse.parse_qs(parsed.query)
                raw_path = (qs.get("path") or [""])[0]
                try:
                    self._send_json(list_fs_entries(raw_path))
                except FileNotFoundError as exc:
                    self._send_json({"error": str(exc)}, status=404)
                except PermissionError as exc:
                    self._send_json({"error": str(exc)}, status=403)
                return

            if path == "/api/dict":
                qs = urllib.parse.parse_qs(parsed.query)
                raw_folder = (qs.get("folder") or [""])[0].strip()
                folder_str = raw_folder.split(";")[0].strip().strip('"') if raw_folder else ""
                if not folder_str:
                    self._send_json({"error": "请先提供番剧目录"}, status=400)
                    return
                p = Path(folder_str)
                folder = p if p.is_dir() else p.parent
                dict_file, exists, entries, candidates = load_structured_dict(folder)
                self._send_json({
                    "folder": str(folder),
                    "path": str(dict_file),
                    "exists": exists,
                    "entries": entries,
                    "candidates": candidates,
                })
                return

            if path == "/api/logs/stream":
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "keep-alive")
                self.end_headers()

                snap, q = state.subscribe()
                try:
                    for item in snap:
                        self._write_sse(item["event"], item["data"])
                    self._write_sse("state", {
                        "running": state.running,
                        "task": state.task_name,
                        "exit_code": state.last_exit_code,
                    })
                    while True:
                        try:
                            item = q.get(timeout=15)
                            self._write_sse(item["event"], item["data"])
                        except queue.Empty:
                            self.wfile.write(b": ping\n\n")
                            self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                finally:
                    state.unsubscribe(q)
                return

            self._send_json({"error": "Not Found"}, status=404)

        def _write_sse(self, event: str, data: dict[str, Any]) -> None:
            payload = f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
            self.wfile.write(payload.encode("utf-8"))
            self.wfile.flush()

        def do_POST(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            try:
                body = self._read_json()
            except Exception as exc:  # noqa: BLE001
                self._send_json({"error": f"JSON 解析失败：{exc}"}, status=400)
                return

            if path == "/api/scan":
                raw_targets = body.get("targets")
                if isinstance(raw_targets, list) and raw_targets:
                    target_strs = [str(x).strip().strip('"') for x in raw_targets if str(x).strip()]
                else:
                    single = str(body.get("target") or "").strip().strip('"')
                    target_strs = [s.strip().strip('"') for s in single.split(";") if s.strip()] if single else []

                if not target_strs:
                    self._send_json({"error": "请填写或选择至少一个番剧文件夹 / MKV 文件"}, status=400)
                    return

                targets: list[Path] = []
                for ts in target_strs:
                    p = Path(ts)
                    if not p.exists():
                        self._send_json({"error": f"找不到路径：{p}"}, status=404)
                        return
                    targets.append(p)

                first = targets[0]
                cfg = load_config(first if first.is_dir() else first.parent)
                tools = ToolRegistry(cfg.paths)
                if tools.locate("ffprobe") is None:
                    self._send_json({"error": "缺少 ffprobe，请先点击「自动下载缺失工具」"}, status=400)
                    return
                cands, todo, skipped = runner.collect_mkvs_many(tools, targets)
                todo_set = set(todo)
                items = []
                for p in cands:
                    try:
                        size_mb = round(p.stat().st_size / 1_048_576, 1)
                    except OSError:
                        size_mb = 0.0
                    items.append({
                        "name": p.name,
                        "path": str(p),
                        "folder": str(p.parent),
                        "ext": p.suffix.lower(),
                        "size_mb": size_mb,
                        "status": "todo" if p in todo_set else "done",
                    })
                folders = _resolve_anime_folders(targets)
                folder = Path(folders[0]) if folders else (first if first.is_dir() else first.parent)
                non_mkv_todo = sum(1 for p in todo if p.suffix.lower() != ".mkv")
                self._send_json({
                    "targets": [str(t) for t in targets],
                    "folder": str(folder),
                    "folders": folders,
                    "total": len(cands),
                    "todo": len(todo),
                    "non_mkv_todo": non_mkv_todo,
                    "skipped": skipped,
                    "has_dict": (folder / DICT_NAME).is_file(),
                    "items": items,
                })
                return

            if path == "/api/process":
                raw_targets = body.get("targets")
                if isinstance(raw_targets, list) and raw_targets:
                    target_strs = [str(x).strip().strip('"') for x in raw_targets if str(x).strip()]
                else:
                    single = str(body.get("target") or "").strip().strip('"')
                    target_strs = [s.strip().strip('"') for s in single.split(";") if s.strip()] if single else []

                if not target_strs:
                    self._send_json({"error": "请填写或选择要处理的路径"}, status=400)
                    return
                targets: list[Path] = []
                for ts in target_strs:
                    p = Path(ts)
                    if not p.exists():
                        self._send_json({"error": f"找不到路径：{p}"}, status=404)
                        return
                    targets.append(p)

                use_furigana = bool(body.get("use_furigana", True))
                keep_srt = bool(body.get("keep_srt", False))
                use_llm = bool(body.get("use_llm", False))

                def _job(cancel_ev: threading.Event, on_progress) -> int:
                    return runner.process_many(
                        targets=targets,
                        keep_srt=keep_srt,
                        use_furigana=use_furigana,
                        use_llm=use_llm,
                        auto_download_tools=False,
                        cancel_event=cancel_ev,
                        on_progress=on_progress,
                    )

                job_folders = _resolve_anime_folders(targets)
                job_label = f"处理 {targets[0].name}" if len(targets) == 1 else f"处理 {len(targets)} 个目标"
                if not state.start_job(job_label, _job, folders=job_folders):
                    self._send_json({"error": "已有任务正在运行，请等待当前任务完成"}, status=409)
                    return
                self._send_json({"started": True, "folders": job_folders})
                return

            if path == "/api/cancel":
                if not state.request_cancel():
                    self._send_json({"error": "当前没有运行中的任务"}, status=409)
                    return
                self._send_json({"ok": True, "cancelling": True})
                return

            if path == "/api/tools/download":
                def _dl_job() -> int:
                    cfg = load_config()
                    tools = ToolRegistry(cfg.paths)
                    ok = ensure_tools(tools, auto_download=True)
                    return 0 if ok else 1

                if not state.start_job("下载外部工具", _dl_job):
                    self._send_json({"error": "已有任务正在运行"}, status=409)
                    return
                self._send_json({"started": True})
                return

            if path == "/api/model/open-dir":
                cfg = load_config()
                try:
                    _open_folder_in_explorer(cfg.model_path)
                    self._send_json({"ok": True, "path": str(cfg.model_path)})
                except Exception as exc:  # noqa: BLE001
                    self._send_json({"error": f"打开目录失败：{exc}"}, status=500)
                return

            if path == "/api/model/select-dir":
                if state.running:
                    self._send_json({"error": "当前有任务正在运行，请等待结束后再更改模型目录"}, status=409)
                    return
                cfg = load_config()
                raw_path = str(body.get("path") or "").strip().strip('"')
                if raw_path:
                    chosen: Path | None = Path(raw_path)
                else:
                    try:
                        chosen = _pick_folder_native(cfg.model_path, title="选择 Whisper 模型目录（models 或 large-v3）")
                    except Exception as exc:  # noqa: BLE001
                        self._send_json({"error": f"呼出系统目录选择弹窗失败：{exc}"}, status=500)
                        return
                if chosen is None:
                    self._send_json({"ok": True, "cancelled": True})
                    return
                saved = save_model_dir(chosen, model_name=cfg.asr.model_name)
                if saved is None:
                    self._send_json({"error": "当前不是源码目录运行方式，无法写入 config.ini"}, status=400)
                    return
                new_cfg = load_config()
                env_override = bool(os.environ.get("ANIME_JP_SUB_MODEL_DIR"))
                self._send_json({
                    "ok": True,
                    "cancelled": False,
                    "path": str(new_cfg.model_path),
                    "saved_path": str(saved),
                    "env_override": env_override,
                    "model": inspect_model(new_cfg.model_path),
                })
                return

            if path == "/api/model/download":
                source = str(body.get("source") or "mirror").strip().lower()
                if source not in ("mirror", "hf"):
                    source = "mirror"
                cfg = load_config()
                if inspect_model(cfg.model_path)["ok"]:
                    self._send_json({"started": False, "already_ready": True})
                    return

                def _dl_model_job(cancel_ev: threading.Event, on_progress) -> int:
                    ok, _msg = download_model(
                        cfg.model_path,
                        source=source,
                        cancel_event=cancel_ev,
                        on_progress=on_progress,
                    )
                    if ok:
                        return 0
                    return 130 if cancel_ev.is_set() else 1

                if not state.start_job("下载 Whisper 模型", _dl_model_job):
                    self._send_json({"error": "已有任务正在运行，请等待当前任务完成"}, status=409)
                    return
                self._send_json({"started": True, "source": source})
                return

            if path == "/api/settings/llm/test":
                base_url = str(body.get("base_url") or "https://api.deepseek.com").strip()
                model = str(body.get("model") or "deepseek-flash").strip()
                api_key = str(body.get("api_key") or "").strip()
                result = test_llm_connection(base_url=base_url, model=model, api_key=api_key)
                self._send_json(result, status=200 if result.get("ok") else 400)
                return

            if path == "/api/settings/llm":
                enabled = bool(body.get("enabled", False))
                final_key = str(body.get("api_key") or "").strip()
                base_url = str(body.get("base_url") or "https://api.deepseek.com").strip()
                model = str(body.get("model") or "deepseek-flash").strip()
                provider = str(body.get("provider") or "").strip().lower()
                is_local = any(h in base_url.lower() for h in ("127.0.0.1", "localhost"))

                if enabled and not final_key and not is_local:
                    self._send_json({"error": "启用 LLM 校对前请填写 API Key"}, status=400)
                    return
                saved = save_llm_preference(
                    enabled=enabled,
                    api_key=final_key or ("ollama" if (enabled and is_local) else ""),
                    base_url=base_url or "https://api.deepseek.com",
                    model=model or "deepseek-flash",
                    provider=provider,
                )
                self._send_json({
                    "ok": True,
                    "saved_path": str(saved) if saved else "",
                    "status": collect_status(state)["llm"],
                })
                return

            if path == "/api/dict":
                folder_str = str(body.get("folder") or "").strip()
                entries = body.get("entries")
                if not folder_str:
                    self._send_json({"error": "缺少番剧目录"}, status=400)
                    return
                p = Path(folder_str)
                folder = p if p.is_dir() else p.parent
                if not folder.is_dir():
                    self._send_json({"error": f"目录不存在：{folder}"}, status=404)
                    return
                if not isinstance(entries, list):
                    self._send_json({"error": "词条格式应为列表"}, status=400)
                    return
                dict_file = save_structured_dict(folder, entries)
                _, exists, saved_entries, candidates = load_structured_dict(folder)
                self._send_json({
                    "ok": True,
                    "path": str(dict_file),
                    "exists": exists,
                    "entries": saved_entries,
                    "candidates": candidates,
                })
                return

            self._send_json({"error": "Not Found"}, status=404)

    return Handler


def _is_own_server(host: str, port: int) -> bool:
    """快速探测指定端口是否已运行本项目的 Web UI，避免重复双击启动器报错。"""
    url = f"http://{host}:{port}/api/ping"
    try:
        with urllib.request.urlopen(url, timeout=0.6) as resp:
            if resp.headers.get("X-App") == "anime-jp-sub":
                return True
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
            return isinstance(data, dict) and data.get("app") == "anime-jp-sub"
    except Exception:  # noqa: BLE001
        return False


class _ExclusiveHTTPServer(ThreadingHTTPServer):
    """Windows 下关闭 SO_REUSEADDR，避免多实例静默抢占同一端口。"""

    allow_reuse_address = os.name != "nt"


def create_server(host: str = "127.0.0.1", port: int = 8765) -> tuple[ThreadingHTTPServer, WebState]:
    state = WebState()
    server = _ExclusiveHTTPServer((host, port), make_handler(state))
    return server, state


def serve(host: str = "127.0.0.1", port: int = 8765, open_browser: bool = True) -> int:
    if port > 0 and _is_own_server(host, port):
        url = f"http://{host}:{port}"
        print(f"anime-jp-sub Web UI 已在运行：{url}")
        if open_browser:
            webbrowser.open(url)
        return 0

    server: ThreadingHTTPServer | None = None
    try:
        server, _state = create_server(host=host, port=port)
    except OSError:
        if port > 0:
            for alt in range(port + 1, port + 21):
                if _is_own_server(host, alt):
                    url = f"http://{host}:{alt}"
                    print(f"anime-jp-sub Web UI 已在运行：{url}")
                    if open_browser:
                        webbrowser.open(url)
                    return 0
                try:
                    server, _state = create_server(host=host, port=alt)
                    break
                except OSError:
                    continue
        if server is None:
            raise

    actual_port = server.server_address[1]
    url = f"http://{host}:{actual_port}"
    print(f"anime-jp-sub Web UI 已启动：{url}（按 Ctrl+C 停止）")
    if open_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止 Web UI。")
    finally:
        server.server_close()
    return 0
