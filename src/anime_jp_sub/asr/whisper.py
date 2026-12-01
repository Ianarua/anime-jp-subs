# -*- coding: utf-8 -*-
"""faster-whisper 封装：模型预检（不自动下载）、整批复用实例、热词注入与 CUDA 自动回退。"""

from __future__ import annotations

import ctypes
import dataclasses
import json
import logging
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

from ..core.config import AsrConfig
from ..core.models import JobCancelledError, TranscriptSegment, Word

log = logging.getLogger(__name__)

_MODEL_REPO = "Systran/faster-whisper-large-v3"
_HF_TREE_URL = f"https://huggingface.co/{_MODEL_REPO}/tree/main"
_MIRROR_TREE_URL = f"https://hf-mirror.com/{_MODEL_REPO}/tree/main"
_REQUIRED_FILES = ("model.bin", "config.json", "tokenizer.json", "preprocessor_config.json")
_VOCAB_FILES = ("vocabulary.json", "vocabulary.txt")
_WINDOWS_CUBLAS_DLLS = ("cublas64_12.dll", "cublasLt64_12.dll")


def _fmt_size(size_bytes: int) -> str:
    if size_bytes <= 0:
        return "0 B"
    val = float(size_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if val < 1024.0 or unit == "GB":
            return f"{val:.0f} {unit}" if unit == "B" else f"{val:.1f} {unit}" if unit != "GB" else f"{val:.2f} {unit}"
        val /= 1024.0
    return f"{size_bytes} B"


def inspect_model(model_path: Path) -> dict[str, Any]:
    """逐项核对 Whisper large-v3 必需的 5 个文件，绝不自动下载。"""
    model_path = Path(model_path)
    dir_exists = model_path.is_dir()
    files: list[dict[str, Any]] = []
    missing: list[str] = []

    def _entry(name: str, expected: str, dl_name: str, fp: Path | None) -> dict[str, Any]:
        size = 0
        ok = False
        if fp is not None and fp.is_file():
            try:
                size = fp.stat().st_size
                ok = size > 0
            except OSError:
                size = 0
                ok = False
        return {
            "name": name,
            "expected": expected,
            "ok": ok,
            "size_bytes": size,
            "size_text": _fmt_size(size) if ok else "缺失",
            "download_url_hf": f"https://huggingface.co/{_MODEL_REPO}/resolve/main/{dl_name}",
            "download_url_mirror": f"https://hf-mirror.com/{_MODEL_REPO}/resolve/main/{dl_name}",
        }

    for name in _REQUIRED_FILES:
        fp = (model_path / name) if dir_exists else None
        item = _entry(name, name, name, fp)
        files.append(item)
        if not item["ok"]:
            missing.append(name)

    matched_vocab: Path | None = None
    if dir_exists:
        for v in _VOCAB_FILES:
            cand = model_path / v
            if cand.is_file():
                try:
                    if cand.stat().st_size > 0:
                        matched_vocab = cand
                        break
                except OSError:
                    continue
    vocab_name = matched_vocab.name if matched_vocab else "vocabulary.json"
    vocab_item = _entry(vocab_name, "vocabulary.json", "vocabulary.json", matched_vocab)
    files.append(vocab_item)
    if not vocab_item["ok"]:
        missing.append("vocabulary.json")

    error = ""
    if missing:
        error = (
            f"缺少 Whisper 模型文件（{', '.join(missing)}）\n"
            f"请手动从 HuggingFace（或国内镜像 https://hf-mirror.com）下载 CTranslate2 格式模型：\n"
            f"  仓库：{_MODEL_REPO}\n"
            f"  放到：{model_path}\n"
            f"  必需 5 个文件：model.bin / config.json / tokenizer.json / preprocessor_config.json / vocabulary.json"
        )

    present_count = sum(1 for f in files if f["ok"])
    return {
        "ok": len(missing) == 0,
        "path": str(model_path),
        "dir_exists": dir_exists,
        "repo": _MODEL_REPO,
        "hf_url": _HF_TREE_URL,
        "mirror_url": _MIRROR_TREE_URL,
        "files": files,
        "missing": missing,
        "present_count": present_count,
        "total_count": len(files),
        "error": error,
    }


def check_model(model_path: Path) -> str | None:
    """检查模型目录是否齐全；齐全返回 None，缺失返回给用户看的下载说明（绝不自动下载）。"""
    err = inspect_model(model_path)["error"]
    return err or None


_HF_PROGRESS_PREFIX = "__HF_PROGRESS__"
_HF_ERROR_PREFIX = "__HF_ERROR__"


def _run_hf_download_worker(repo_id: str, filename: str, local_dir: str, endpoint: str) -> int:
    """在独立子进程内调用 huggingface_hub.hf_hub_download，实时输出 JSON 进度供主进程读取与秒停。"""
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    os.environ["HF_HUB_DISABLE_PROGRESS_BARS"] = "0"
    out_stream = sys.stdout

    try:
        from huggingface_hub import hf_hub_download
        from tqdm import tqdm as _Tqdm
    except Exception as exc:  # noqa: BLE001
        out_stream.write(_HF_ERROR_PREFIX + json.dumps({"error": f"缺少依赖：{exc}"}, ensure_ascii=False) + "\n")
        out_stream.flush()
        return 1

    class _EmitTqdm(_Tqdm):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            kwargs["disable"] = False
            self._t0 = time.monotonic()
            self._last_emit = 0.0
            self._start_n = int(kwargs.get("initial") or 0)
            super().__init__(*args, **kwargs)

        def display(self, msg: str | None = None, pos: int | None = None) -> None:
            return

        def _emit(self, force: bool = False) -> None:
            total = int(self.total or 0)
            done = int(self.n or 0)
            if total <= 0 and done <= 0:
                return
            now = time.monotonic()
            if not force and (now - self._last_emit) < 0.35 and (total <= 0 or done < total):
                return
            self._last_emit = now
            sp = max(done - self._start_n, 0) / max(now - self._t0, 0.001) / 1048576.0
            payload = {"done": done, "total": total, "speed": round(sp, 2)}
            out_stream.write(_HF_PROGRESS_PREFIX + json.dumps(payload) + "\n")
            out_stream.flush()

        def update(self, n: float | None = 1) -> bool | None:
            res = super().update(n)
            self._emit(force=False)
            return res

        def close(self) -> None:
            self._emit(force=True)
            super().close()

    try:
        hf_hub_download(
            repo_id=repo_id,
            filename=filename,
            local_dir=Path(local_dir),
            endpoint=endpoint,
            tqdm_class=_EmitTqdm,
        )
        return 0
    except Exception as exc:  # noqa: BLE001
        out_stream.write(_HF_ERROR_PREFIX + json.dumps({"error": str(exc)}, ensure_ascii=False) + "\n")
        out_stream.flush()
        return 1


def _download_hf_file_subprocess(
    repo_id: str,
    filename: str,
    model_path: Path,
    endpoint: str,
    cancel_event: threading.Event | None = None,
    on_file_progress: Callable[[int, int, float], None] | None = None,
) -> tuple[bool, str]:
    """用子进程执行 huggingface_hub 下载（保留 hf-xet 多线程加速与内容校验，同时支持随时秒停）。"""
    env = dict(os.environ)
    src_root = str(Path(__file__).resolve().parents[2])
    cur_pp = env.get("PYTHONPATH", "")
    if src_root not in cur_pp.split(os.pathsep):
        env["PYTHONPATH"] = f"{src_root}{os.pathsep}{cur_pp}" if cur_pp else src_root
    env["PYTHONUTF8"] = "1"

    cmd = [
        sys.executable,
        "-u",
        "-m",
        "anime_jp_sub.asr.whisper",
        "--download-worker",
        repo_id,
        filename,
        str(model_path),
        endpoint,
    ]
    kwargs: dict[str, Any] = {
        "stdout": subprocess.PIPE,
        "stderr": subprocess.STDOUT,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "env": env,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    proc = subprocess.Popen(cmd, **kwargs)
    last_error = ""
    raw_tail: list[str] = []

    def _reader() -> None:
        nonlocal last_error
        assert proc.stdout is not None
        for line in proc.stdout:
            s = line.strip()
            if not s:
                continue
            if s.startswith(_HF_PROGRESS_PREFIX):
                try:
                    data = json.loads(s[len(_HF_PROGRESS_PREFIX) :])
                    if on_file_progress is not None:
                        on_file_progress(
                            int(data.get("done", 0)),
                            int(data.get("total", 0)),
                            float(data.get("speed", 0.0)),
                        )
                except Exception:  # noqa: BLE001
                    pass
            elif s.startswith(_HF_ERROR_PREFIX):
                try:
                    last_error = str(json.loads(s[len(_HF_ERROR_PREFIX) :]).get("error") or "")
                except Exception:  # noqa: BLE001
                    last_error = s[len(_HF_ERROR_PREFIX) :]
            else:
                raw_tail.append(s)
                if len(raw_tail) > 8:
                    raw_tail.pop(0)

    t = threading.Thread(target=_reader, daemon=True)
    t.start()

    cancelled = False
    while proc.poll() is None:
        if cancel_event is not None and cancel_event.is_set():
            cancelled = True
            try:
                proc.terminate()
                proc.wait(timeout=2.0)
            except Exception:  # noqa: BLE001
                try:
                    proc.kill()
                    proc.wait(timeout=2.0)
                except Exception:  # noqa: BLE001
                    pass
            break
        if cancel_event is not None:
            cancel_event.wait(0.15)
        else:
            time.sleep(0.15)

    t.join(timeout=3.0)
    if cancelled or (cancel_event is not None and cancel_event.is_set()):
        return False, "已暂停下载（已缓存分块已保留，下次点击可继续）"

    rc = proc.returncode
    dest = model_path / filename
    if rc == 0 and dest.is_file() and dest.stat().st_size > 0:
        return True, "ok"

    err_msg = last_error or (raw_tail[-1] if raw_tail else f"下载进程异常退出（退出码 {rc}）")
    return False, err_msg


def download_model(
    model_path: Path,
    source: str = "mirror",
    cancel_event: threading.Event | None = None,
    on_progress: Callable[[dict[str, Any]], None] | None = None,
) -> tuple[bool, str]:
    """按需用 huggingface_hub 下载缺失的 Whisper large-v3 文件（仅在用户主动触发时调用）。

    source: "mirror"（国内 hf-mirror.com）或 "hf"（官方 huggingface.co）。
    """
    model_path = Path(model_path)
    info = inspect_model(model_path)
    if info["ok"]:
        return True, "Whisper 模型文件已齐全"

    use_hf = str(source or "").strip().lower() == "hf"
    endpoint = "https://huggingface.co" if use_hf else "https://hf-mirror.com"
    src_label = "HuggingFace 官方源" if use_hf else "国内镜像 hf-mirror.com"

    # 先下 4 个小配置文件，最后下 ~3GB 的 model.bin，便于即时反馈进度
    missing_entries = [f for f in info["files"] if not f["ok"]]
    missing_entries.sort(key=lambda f: (1 if f["name"] == "model.bin" else 0, f["name"]))
    total_files = len(missing_entries)

    # 给小文件与 model.bin 分配合理进度权重（model.bin 占 96%，其余小文件均分）
    has_bin = any(f["name"] == "model.bin" for f in missing_entries)
    small_cnt = sum(1 for f in missing_entries if f["name"] != "model.bin")
    weights: list[float] = []
    for f in missing_entries:
        if has_bin and small_cnt > 0:
            weights.append(96.0 if f["name"] == "model.bin" else 4.0 / small_cnt)
        else:
            weights.append(100.0 / max(total_files, 1))

    model_path.mkdir(parents=True, exist_ok=True)
    log.info("开始通过 huggingface_hub 从 %s 下载缺失的 %d 个 Whisper 模型文件 -> %s", src_label, total_files, model_path)

    def _emit(payload: dict[str, Any]) -> None:
        if on_progress is not None:
            try:
                on_progress(payload)
            except Exception:  # noqa: BLE001
                pass

    base_pct = 0.0
    for idx, entry in enumerate(missing_entries, 1):
        if cancel_event is not None and cancel_event.is_set():
            _emit({
                "kind": "model_download",
                "stage": "cancelled",
                "file_index": idx,
                "file_total": total_files,
                "file_name": entry["name"],
                "done_bytes": 0,
                "total_bytes": 0,
                "speed_mbps": 0.0,
                "overall_pct": int(round(base_pct)),
                "source": "hf" if use_hf else "mirror",
            })
            return False, "已暂停下载（已缓存分块已保留，下次点击可继续）"

        fname = entry["name"]
        dest = model_path / fname
        w = weights[idx - 1]
        log.info("  [%d/%d] 正在下载 %s ...", idx, total_files, fname)
        _emit({
            "kind": "model_download",
            "stage": "downloading",
            "file_index": idx,
            "file_total": total_files,
            "file_name": fname,
            "done_bytes": 0,
            "total_bytes": 0,
            "speed_mbps": 0.0,
            "overall_pct": int(round(base_pct)),
            "source": "hf" if use_hf else "mirror",
        })

        def _file_cb(done_b: int, total_b: int, speed_mbps: float) -> None:
            frac = (done_b / total_b) if total_b > 0 else 0.0
            frac = max(0.0, min(1.0, frac))
            overall = min(99, int(round(base_pct + w * frac)))
            _emit({
                "kind": "model_download",
                "stage": "downloading",
                "file_index": idx,
                "file_total": total_files,
                "file_name": fname,
                "done_bytes": done_b,
                "total_bytes": total_b,
                "speed_mbps": round(speed_mbps, 2),
                "overall_pct": overall,
                "source": "hf" if use_hf else "mirror",
            })

        ok, msg = _download_hf_file_subprocess(
            repo_id=_MODEL_REPO,
            filename=fname,
            model_path=model_path,
            endpoint=endpoint,
            cancel_event=cancel_event,
            on_file_progress=_file_cb,
        )
        if not ok:
            cancelled = cancel_event is not None and cancel_event.is_set()
            _emit({
                "kind": "model_download",
                "stage": "cancelled" if cancelled else "error",
                "file_index": idx,
                "file_total": total_files,
                "file_name": fname,
                "done_bytes": 0,
                "total_bytes": 0,
                "speed_mbps": 0.0,
                "overall_pct": int(round(base_pct)),
                "error": msg,
                "source": "hf" if use_hf else "mirror",
            })
            log.warning("  [!] %s %s", fname, msg)
            return False, msg

        base_pct += w
        log.info("  [OK] %s 下载完成（%s）", fname, _fmt_size(dest.stat().st_size if dest.exists() else 0))

    final_info = inspect_model(model_path)
    if not final_info["ok"]:
        miss = ", ".join(final_info["missing"])
        return False, f"下载结束后仍缺少文件：{miss}"

    _emit({
        "kind": "model_download",
        "stage": "done",
        "file_index": total_files,
        "file_total": total_files,
        "file_name": "",
        "done_bytes": 0,
        "total_bytes": 0,
        "speed_mbps": 0.0,
        "overall_pct": 100,
        "source": "hf" if use_hf else "mirror",
    })
    log.info("Whisper large-v3 全部 5 个模型文件已就绪！")
    return True, "ok"


def _query_nvidia_gpu() -> tuple[str, int | None] | None:
    """通过 nvidia-smi 获取首块 NVIDIA 显卡名称和显存（MB），无 N 卡或命令不可用时返回 None。"""
    kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": 2,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        cp = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
            **kwargs,
        )
        if cp.returncode != 0:
            return None
        first = (cp.stdout or "").strip().splitlines()
        if not first:
            return None
        parts = [p.strip() for p in first[0].split(",")]
        name = parts[0] if parts else ""
        if not name:
            return None
        vram_mb: int | None = None
        if len(parts) >= 2:
            try:
                vram_mb = int(float(parts[1]))
            except ValueError:
                vram_mb = None
        return name, vram_mb
    except Exception:  # noqa: BLE001
        return None


def _check_cublas_runtime() -> tuple[bool, list[str], str]:
    """检查 Windows 下 ctranslate2 所需的 cuBLAS 12 运行库是否齐全。"""
    ct2_dir = ""
    try:
        import ctranslate2

        ct2_dir = str(Path(ctranslate2.__file__).resolve().parent)
    except Exception:  # noqa: BLE001
        return False, list(_WINDOWS_CUBLAS_DLLS), ""

    if os.name != "nt":
        return True, [], ct2_dir

    extra_dirs: list[Path] = [Path(ct2_dir)]
    try:
        import nvidia.cublas as nv_cublas  # type: ignore[import-not-found]

        for p in getattr(nv_cublas, "__path__", []):
            extra_dirs.append(Path(p) / "bin")
    except Exception:  # noqa: BLE001
        pass

    missing: list[str] = []
    for dll in _WINDOWS_CUBLAS_DLLS:
        if any((d / dll).is_file() for d in extra_dirs):
            continue
        try:
            ctypes.WinDLL(dll)
        except OSError:
            missing.append(dll)
    return len(missing) == 0, missing, ct2_dir


def inspect_compute_device(compute_type: str = "int8") -> dict[str, Any]:
    """探测当前实际会使用的推理设备（GPU CUDA / cuBLAS 缺失回退 / 纯 CPU）。"""
    gpu_info = _query_nvidia_gpu()
    gpu_name = gpu_info[0] if gpu_info else ""
    vram_mb = gpu_info[1] if gpu_info else None
    vram_text = f"{vram_mb / 1024:.1f} GB" if vram_mb else ""
    gpu_desc = f"{gpu_name} ({vram_text})" if (gpu_name and vram_text) else gpu_name

    cuda_count = 0
    try:
        import ctranslate2

        cuda_count = int(ctranslate2.get_cuda_device_count())
    except Exception:  # noqa: BLE001
        cuda_count = 0

    if cuda_count > 0:
        cublas_ok, missing_dlls, ct2_dir = _check_cublas_runtime()
        if cublas_ok:
            label = f"GPU (CUDA / {compute_type}) · {gpu_desc}" if gpu_desc else f"GPU (CUDA / {compute_type})"
            return {
                "device": "cuda",
                "status": "ready",
                "label": label,
                "gpu_name": gpu_name,
                "vram_mb": vram_mb,
                "cuda_count": cuda_count,
                "cublas_ok": True,
                "missing_dlls": [],
                "ct2_dir": ct2_dir,
                "hint": "",
            }
        missing_str = " / ".join(missing_dlls)
        who = gpu_desc or "NVIDIA GPU"
        hint = (
            f"检测到 {who}，但缺少 {missing_str}，推理时会自动回退 CPU。"
            f"可运行 pip install nvidia-cublas-cu12 或将上述 DLL 放入 {ct2_dir} 后重启。"
        )
        return {
            "device": "cpu",
            "status": "warn",
            "label": f"CPU 回退（缺少 {missing_str}）",
            "gpu_name": gpu_name,
            "vram_mb": vram_mb,
            "cuda_count": cuda_count,
            "cublas_ok": False,
            "missing_dlls": missing_dlls,
            "ct2_dir": ct2_dir,
            "hint": hint,
        }

    if gpu_name:
        return {
            "device": "cpu",
            "status": "warn",
            "label": f"CPU（检测到 {gpu_desc}，但 CUDA 不可用）",
            "gpu_name": gpu_name,
            "vram_mb": vram_mb,
            "cuda_count": 0,
            "cublas_ok": False,
            "missing_dlls": [],
            "ct2_dir": "",
            "hint": "检测到 NVIDIA 显卡但 ctranslate2 无法启用 CUDA，建议更新显卡驱动或检查 CUDA 环境。",
        }

    return {
        "device": "cpu",
        "status": "cpu",
        "label": "CPU (int8)",
        "gpu_name": "",
        "vram_mb": None,
        "cuda_count": 0,
        "cublas_ok": False,
        "missing_dlls": [],
        "ct2_dir": "",
        "hint": "未检测到 NVIDIA GPU，将使用 CPU 推理（速度较慢，约 10~20 分钟/集）。",
    }


def _pick_device(compute_type: str) -> tuple[str, str]:
    try:
        import ctranslate2

        if ctranslate2.get_cuda_device_count() > 0:
            return "cuda", compute_type
    except Exception:  # noqa: BLE001
        pass
    return "cpu", "int8"


def _is_cuda_runtime_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return any(k in msg for k in ("cublas", "cudnn", "cudart", "cuda"))


class WhisperTranscriber:
    """整批复用同一个已加载的 WhisperModel，避免每集重复加载 3GB 权重。"""

    def __init__(self, model_path: Path, cfg: AsrConfig):
        self.model_path = Path(model_path)
        self.cfg = cfg
        self._model = None
        self._device = ""
        self._compute_type = ""

    def _ensure_loaded(self, force_cpu: bool = False) -> None:
        if self._model is not None and not force_cpu:
            return
        from faster_whisper import WhisperModel

        device, ctype = ("cpu", "int8") if force_cpu else _pick_device(self.cfg.compute_type)
        if device == "cpu" and not force_cpu:
            log.warning("  [转写] 未检测到可用 CUDA，回退 CPU（速度会慢很多）")
        log.info("  [转写] 加载模型 %s（%s / %s）...", self.model_path.name, device, ctype)
        self._model = WhisperModel(str(self.model_path), device=device, compute_type=ctype)
        self._device = device
        self._compute_type = ctype

    def _run_once(
        self,
        wav_path: Path,
        hotwords: str | None = None,
        cancel_event: Any = None,
        on_progress: Callable[[float], None] | None = None,
    ) -> tuple[list[TranscriptSegment], float]:
        from faster_whisper.vad import VadOptions

        if cancel_event is not None and cancel_event.is_set():
            raise JobCancelledError("任务已取消")

        vad_params = dataclasses.asdict(
            VadOptions(
                threshold=self.cfg.vad_threshold,
                min_speech_duration_ms=self.cfg.vad_min_speech_ms,
                max_speech_duration_s=self.cfg.vad_max_speech_s,
                min_silence_duration_ms=self.cfg.vad_min_silence_ms,
                speech_pad_ms=self.cfg.vad_speech_pad_ms,
            )
        )
        kwargs: dict = {
            "language": self.cfg.language,
            "beam_size": self.cfg.beam_size,
            "vad_filter": self.cfg.vad_filter,
            "vad_parameters": vad_params,
            "word_timestamps": True,
            "condition_on_previous_text": False,
        }
        if hotwords and self.cfg.use_dict_hotwords:
            kwargs["hotwords"] = hotwords

        segments, info = self._model.transcribe(str(wav_path), **kwargs)
        total_dur = float(info.duration or 0.0)
        result: list[TranscriptSegment] = []
        t0 = time.monotonic()
        last_log = 0.0
        last_cb = 0.0
        log.info("  [转写] 开始，音频总长 %.1f 分钟...", total_dur / 60.0)
        if on_progress is not None:
            on_progress(0.0)

        for seg in segments:
            if cancel_event is not None and cancel_event.is_set():
                raise JobCancelledError("任务已取消")
            words = [
                Word(start=float(w.start), end=float(w.end), text=w.word)
                for w in (seg.words or [])
                if w.word
            ]
            result.append(
                TranscriptSegment(
                    start=float(seg.start),
                    end=float(seg.end),
                    text=(seg.text or "").strip(),
                    words=words,
                )
            )
            now = time.monotonic()
            pct = min(100.0, (float(seg.end) / total_dur * 100.0)) if total_dur else 0.0
            if on_progress is not None and now - last_cb >= 0.4:
                on_progress(pct)
                last_cb = now
            if now - last_log >= 5.0:
                log.info(
                    "  [转写] 已识别 %.1f/%.1f 分钟 (%.0f%%) 耗时 %.0fs，共 %d 段",
                    float(seg.end) / 60.0,
                    total_dur / 60.0,
                    pct,
                    now - t0,
                    len(result),
                )
                last_log = now

        if on_progress is not None:
            on_progress(100.0)
        log.info("  [转写] 完成，共 %d 段，用时 %.0fs", len(result), time.monotonic() - t0)
        return result, total_dur

    def transcribe(
        self,
        wav_path: Path,
        hotwords: str | None = None,
        cancel_event: Any = None,
        on_progress: Callable[[float], None] | None = None,
    ) -> tuple[list[TranscriptSegment], float]:
        if cancel_event is not None and cancel_event.is_set():
            raise JobCancelledError("任务已取消")
        self._ensure_loaded(force_cpu=False)
        try:
            return self._run_once(wav_path, hotwords=hotwords, cancel_event=cancel_event, on_progress=on_progress)
        except JobCancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            if self._device == "cuda" and _is_cuda_runtime_error(exc):
                log.warning(
                    "  [!] CUDA 运行失败（%s），自动回退 CPU 重跑。"
                    "若需启用 GPU，请检查 cublas64_12.dll / cublasLt64_12.dll。",
                    exc,
                )
                self._model = None
                self._ensure_loaded(force_cpu=True)
                return self._run_once(wav_path, hotwords=hotwords, cancel_event=cancel_event, on_progress=on_progress)
            raise


if __name__ == "__main__":
    if len(sys.argv) == 6 and sys.argv[1] == "--download-worker":
        raise SystemExit(_run_hf_download_worker(sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5]))
