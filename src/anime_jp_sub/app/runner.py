# -*- coding: utf-8 -*-
"""批处理流水线编排：资源复用、异常安全临时目录、单次内封、独立自检与运行汇总。"""

from __future__ import annotations

import ctypes
import logging
import os
import shutil
import sys
import tempfile
import time
from ctypes import wintypes
from pathlib import Path
from typing import Any, Callable

from ..asr import WhisperTranscriber, check_model, polish_subtitles, segment_transcript
from ..core.config import AppConfig, LlmConfig, load_config, save_llm_preference
from .doctor import check_python_deps
from ..core.logging_setup import close_logging, configure_logging, resolve_log_file
from ..media import (
    extract_cn_subtitles,
    extract_wav,
    has_jp_subtitle,
    mux_subtitle,
    pick_audio,
    probe_media,
    verify_muxed,
)
from ..core.models import EpisodeResult, JobCancelledError, SubtitleLine
from ..subtitle import (
    DICT_NAME,
    JapaneseTokenizer,
    NameDictionary,
    auto_seed_dictionary,
    build_ass,
    collect_candidates,
    default_font_file,
    is_system_font,
    load_font_metrics,
    update_dict,
    write_srt,
)
from ..tools import ToolRegistry, ensure_tools

log = logging.getLogger(__name__)

VIDEO_EXTS: tuple[str, ...] = (".mkv", ".mp4", ".mov", ".m4v", ".ts", ".webm", ".avi", ".flv")


def is_video_file(p: Path) -> bool:
    return p.is_file() and p.suffix.lower() in VIDEO_EXTS and ".jp." not in p.name and ".jpc." not in p.name


def _send_to_recycle_bin(path: Path) -> bool:
    """在 Windows 下将文件安全移入回收站（纯标准库 ctypes，绝不永久删除）。"""
    if os.name != "nt":
        return False
    try:
        class _SHFILEOPSTRUCTW(ctypes.Structure):
            _fields_ = [
                ("hwnd", wintypes.HWND),
                ("wFunc", wintypes.UINT),
                ("pFrom", wintypes.LPCWSTR),
                ("pTo", wintypes.LPCWSTR),
                ("fFlags", ctypes.c_ushort),
                ("fAnyOperationsAborted", wintypes.BOOL),
                ("hNameMappings", ctypes.c_void_p),
                ("lpszProgressTitle", wintypes.LPCWSTR),
            ]

        op = _SHFILEOPSTRUCTW()
        op.wFunc = 3  # FO_DELETE
        op.pFrom = str(path.resolve()) + "\0\0"
        op.fFlags = 0x0040 | 0x0010 | 0x0004  # FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT
        res = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
        return res == 0 and not op.fAnyOperationsAborted and not path.exists()
    except Exception:  # noqa: BLE001
        return False


def collect_mkvs(tools: ToolRegistry, target: Path) -> tuple[list[Path], list[Path], int]:
    """扫描单个目标目录或单集视频，返回 (全部视频, 待处理列表, 已有日语轨跳过数)。"""
    return collect_mkvs_many(tools, [target])


def collect_mkvs_many(tools: ToolRegistry, targets: list[Path]) -> tuple[list[Path], list[Path], int]:
    """扫描一个或多个目标（目录/单集混选均可，支持 mkv 及常见视频格式），去重后返回 (全部, 待处理, 跳过数)。"""
    seen: set[Path] = set()
    candidates: list[Path] = []
    for raw in targets:
        t = Path(raw)
        if t.is_file():
            found = [t] if (t.suffix.lower() in VIDEO_EXTS or t.suffix.lower() == ".mka") else []
        elif t.is_dir():
            found = sorted((p for p in t.rglob("*") if is_video_file(p)), key=lambda x: str(x).lower())
        else:
            found = []
        for p in found:
            key = p.resolve()
            if key not in seen:
                seen.add(key)
                candidates.append(p)

    todo: list[Path] = []
    skipped = 0
    for vid in candidates:
        if vid.suffix.lower() != ".mkv":
            sibling_mkv = vid.with_suffix(".mkv")
            if sibling_mkv.is_file() and has_jp_subtitle(tools, sibling_mkv):
                skipped += 1
                continue
        if has_jp_subtitle(tools, vid):
            skipped += 1
        else:
            todo.append(vid)
    return candidates, todo, skipped


def scan(target: Path) -> int:
    configure_logging(log_file=None)
    cfg = load_config(target if target.is_dir() else target.parent)
    tools = ToolRegistry(cfg.paths)
    if not ensure_tools(tools, ("ffprobe",)):
        return 1
    cands, todo, skipped = collect_mkvs(tools, target)
    log.info("目标: %s", target)
    log.info("  共 %d 集 mkv：待处理 %d 集，已有日语轨跳过 %d 集", len(cands), len(todo), skipped)
    for mkv in todo:
        log.info("    待处理  %s", mkv.name)
    if not todo:
        log.info("  没有需要处理的（都已经有日语轨或目录为空）")
    return 0


def _qa_summary(lines: list[SubtitleLine], total_dur: float) -> tuple[int, float, int]:
    covered = sum(x.duration for x in lines)
    cram = sum(1 for x in lines if x.duration > 0 and len(x.text) / x.duration > 10.0)
    return len(lines), covered, cram


def _resolve_llm_interactive(cfg: LlmConfig, use_llm: bool) -> LlmConfig:
    """交互式确认 LLM 校对模式：未配 API Key 时给用户清晰选择，非交互自动走纯本地。"""
    if not use_llm:
        cfg.enabled = False
        return cfg
    if cfg.enabled and cfg.api_key:
        return cfg
    if cfg.explicitly_disabled:
        return cfg

    if not sys.stdin.isatty():
        log.info("  [提示] 未配置 LLM API Key，自动使用纯本地模式（可加 --no-llm 或在 config.ini 中配置 [llm]）")
        cfg.enabled = False
        return cfg

    print(
        "\n[提示] 未检测到 LLM API Key（接入 DeepSeek 等接口一集仅约 1~2 分钱，可显著修正同音错字与人名）。\n"
        "  [1] 直接使用纯本地模式继续（默认，不联网不花钱）\n"
        "  [2] 现在输入 DeepSeek API Key 启用校对\n"
        "  [3] 以后都用纯本地模式（写入 config.ini 不再询问）"
    )
    try:
        choice = input("请选择 [1/2/3]（直接回车选 1）: ").strip()
    except (EOFError, KeyboardInterrupt):
        choice = "1"

    if choice == "2":
        try:
            key = input("请输入 API Key（直接回车则放弃并走纯本地）: ").strip()
        except (EOFError, KeyboardInterrupt):
            key = ""
        if key:
            cfg.api_key = key
            cfg.enabled = True
            try:
                save_ans = input("保存到本地 config.ini 方便下次自动使用吗？[Y/n] ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                save_ans = "n"
            if not save_ans.startswith("n"):
                saved = save_llm_preference(True, api_key=key, base_url=cfg.base_url, model=cfg.model)
                if saved:
                    log.info("  已保存到 %s（该文件在 .gitignore 中，不会被 git 提交）", saved)
            return cfg
    elif choice == "3":
        saved = save_llm_preference(False)
        if saved:
            log.info("  已记录偏好到 %s，以后默认纯本地运行。", saved)

    cfg.enabled = False
    log.info("  本次使用纯本地模式继续。")
    return cfg


def _check_cancel(cancel_event: Any) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise JobCancelledError("任务已取消")


def _process_one(
    mkv: Path,
    base_cfg: AppConfig,
    tools: ToolRegistry,
    transcriber: WhisperTranscriber,
    tokenizer: JapaneseTokenizer,
    keep_srt: bool,
    use_furigana: bool,
    llm_cfg: LlmConfig,
    cancel_event: Any = None,
    stage_cb: Callable[[str, str, int], None] | None = None,
) -> tuple[EpisodeResult, list[SubtitleLine]]:
    def _emit(stage: str, label: str, pct: int) -> None:
        if stage_cb is not None:
            stage_cb(stage, label, pct)

    _check_cancel(cancel_event)
    t_ep = time.monotonic()
    folder = mkv.parent
    ep_cfg = load_config(folder)

    # 1. 单次探测媒体轨道（含 mkvmerge track ID，供后续内封直接复用）
    _emit("audio", "抽音频", 4)
    media = probe_media(tools, mkv, with_mkv_ids=True)
    audio = pick_audio(media)
    if audio is None:
        return EpisodeResult(mkv.name, ok=False, error="无可用音频轨"), []

    # 2. 加载番剧人名词典（同时作为 Whisper hotwords 与注音覆盖）
    dict_path = folder / DICT_NAME
    dictionary = NameDictionary.load(dict_path if dict_path.is_file() else None)
    hotwords = dictionary.hotwords()

    # 3. 字体度量（按分辨率和真实字宽供断句与排版共用）
    font_path = ep_cfg.paths.font_path or default_font_file()
    font = load_font_metrics(font_path)

    # 所有中间文件（wav / 字幕 / 临时 mkv）统一收进同盘临时目录，异常时自动清理零残留
    with tempfile.TemporaryDirectory(dir=folder, prefix=".tmp_anime_jp_sub_") as tmp:
        _check_cancel(cancel_event)
        tmp_dir = Path(tmp)
        wav_path = tmp_dir / "audio.wav"
        extract_wav(tools, mkv, audio, wav_path)
        log.info("  音频抽取完成 -> wav")

        _check_cancel(cancel_event)
        _emit("transcribe", "Whisper 听写", 12)
        segments, total_dur = transcriber.transcribe(
            wav_path,
            hotwords=hotwords,
            cancel_event=cancel_event,
            on_progress=lambda p: _emit("transcribe", "Whisper 听写", int(12 + p * 0.62)),
        )
        _check_cancel(cancel_event)
        lines = segment_transcript(
            segments=segments,
            tokenizer=tokenizer,
            font=font,
            video_size=media.resolution,
            seg_cfg=ep_cfg.segment,
            furi_cfg=ep_cfg.furigana,
        )
        n_lines, covered, cram = _qa_summary(lines, total_dur)
        log.info(
            "  听写+断句完成：总长 %.1fs，日语 %d 条，覆盖 %.0fs/%.0fs，语速>10字/s %d 条",
            total_dur, n_lines, covered, total_dur, cram,
        )

        # 3.5 可选 LLM 校对（仅配了 API Key 且启用时运行，严格锁定时间轴）
        if llm_cfg.enabled and llm_cfg.api_key:
            _check_cancel(cancel_event)
            _emit("llm", "LLM 校对", 76)
            cn_refs = extract_cn_subtitles(tools, media, tmp_dir / "cn_ref.srt")
            lines, _ = polish_subtitles(
                lines=lines,
                cfg=llm_cfg,
                glossary=dictionary.entries,
                cn_refs=cn_refs or None,
            )

        _check_cancel(cancel_event)
        _emit("mux", "注音内封", 86)
        # 4. 生成字幕文件（ASS 注音或纯 SRT）
        if use_furigana:
            vw, vh = media.resolution
            ass_text, ms, rs = build_ass(
                entries=lines,
                width=vw,
                height=vh,
                font=font,
                tokenizer=tokenizer,
                dictionary=dictionary,
                cfg=ep_cfg.furigana,
            )
            sub_path = tmp_dir / "sub.ass"
            sub_path.write_text(ass_text, encoding="utf-8")
            log.info(
                "  注音 ASS：%s 主字 %dpx / 注音 %dpx / PlayRes %dx%d%s",
                font.family, ms, rs, vw, vh,
                f" / 词典 {dict_path.name}" if dict_path.is_file() else "",
            )
            attach_font = font_path if (font_path.is_file() and not is_system_font(font_path)) else None
        else:
            sub_path = write_srt(lines, tmp_dir / "sub.srt")
            attach_font = None

        if keep_srt:
            saved = mkv.with_name(f"{mkv.stem}.jp{sub_path.suffix}")
            shutil.copy2(sub_path, saved)
            log.info("  已保留字幕文件: %s", saved.name)

        # 5. 单次无损内封 + 独立 ffprobe 自检
        _check_cancel(cancel_event)
        out_mkv = tmp_dir / f"{mkv.stem}.jp.mkv"
        _, added_atts = mux_subtitle(tools, media, sub_path, out_mkv, attach_font=attach_font)
        _emit("verify", "自检替换", 95)
        problems = verify_muxed(tools, media, out_mkv, extra_attachments=added_atts)
        if problems:
            raise RuntimeError("内封后自检未通过: " + "; ".join(problems))

        # 6. 自检通过后原子替换（非 mkv 视频无损转为同名 .mkv，原文件安全移入回收站）
        _check_cancel(cancel_event)
        is_remux = mkv.suffix.lower() != ".mkv"
        final_mkv = mkv.with_suffix(".mkv") if is_remux else mkv
        os.replace(out_mkv, final_mkv)
        _emit("verify", "自检替换", 100)
        if is_remux:
            recycled = _send_to_recycle_bin(mkv)
            tail = f"原 {mkv.name} 已移入回收站" if recycled else f"原 {mkv.name} 已保留"
            log.info("  无损转封装完成 -> %s √ [自检] jpn + Japanese 已确认（%s）", final_mkv.name, tail)
        else:
            log.info("  替换完成 √ [自检] jpn + Japanese 已确认，音视频无损 stream copy")

    return EpisodeResult(mkv.name, ok=True, elapsed_s=time.monotonic() - t_ep, line_count=n_lines), lines


def process(
    target: Path,
    keep_srt: bool = False,
    use_furigana: bool = True,
    use_llm: bool = True,
    auto_download_tools: bool = False,
    cancel_event: Any = None,
    on_progress: Callable[[dict[str, Any]], None] | None = None,
) -> int:
    return process_many(
        targets=[Path(target)],
        keep_srt=keep_srt,
        use_furigana=use_furigana,
        use_llm=use_llm,
        auto_download_tools=auto_download_tools,
        cancel_event=cancel_event,
        on_progress=on_progress,
    )


def process_many(
    targets: list[Path],
    keep_srt: bool = False,
    use_furigana: bool = True,
    use_llm: bool = True,
    auto_download_tools: bool = False,
    cancel_event: Any = None,
    on_progress: Callable[[dict[str, Any]], None] | None = None,
) -> int:
    t_run = time.monotonic()
    norm_targets = [Path(t) for t in targets]
    first = norm_targets[0]
    base_cfg = load_config(first if first.is_dir() else first.parent)
    log_file = resolve_log_file(first, base_cfg.paths)
    handlers = configure_logging(log_file=log_file)
    try:
        return _process_impl(
            norm_targets,
            base_cfg,
            t_run,
            keep_srt,
            use_furigana,
            use_llm,
            auto_download_tools,
            cancel_event=cancel_event,
            on_progress=on_progress,
        )
    finally:
        close_logging(handlers)


def _process_impl(
    targets: list[Path],
    base_cfg: AppConfig,
    t_run: float,
    keep_srt: bool,
    use_furigana: bool,
    use_llm: bool,
    auto_download_tools: bool,
    cancel_event: Any = None,
    on_progress: Callable[[dict[str, Any]], None] | None = None,
) -> int:
    label = str(targets[0]) if len(targets) == 1 else f"{len(targets)} 个目标"
    log.info("\n%s\n运行开始 %s  目标: %s", "=" * 60, time.strftime("%Y-%m-%d %H:%M:%S"), label)

    tools = ToolRegistry(base_cfg.paths)
    if not ensure_tools(tools, ("ffprobe",), auto_download=auto_download_tools):
        return 1

    if len(targets) == 1:
        candidates, to_process, skipped_done = collect_mkvs(tools, targets[0])
    else:
        candidates, to_process, skipped_done = collect_mkvs_many(tools, targets)
    log.info("[scan] total=%d  new_to_process=%d  already_done(skip)=%d",
             len(candidates), len(to_process), skipped_done)

    if to_process:
        dep_err = check_python_deps(need_furigana=use_furigana)
        if dep_err:
            log.error("\n[X] 无法开始处理：%s", dep_err)
            return 1
        if not ensure_tools(tools, ("ffmpeg", "mkvmerge", "mkvpropedit"), auto_download=auto_download_tools):
            return 1
        model_err = check_model(base_cfg.model_path)
        if model_err:
            log.error("\n[X] 无法开始处理：%s", model_err)
            return 1

    # 整批复用同一个 WhisperTranscriber 和 JapaneseTokenizer
    llm_cfg = _resolve_llm_interactive(base_cfg.llm, use_llm) if to_process else base_cfg.llm
    llm_active = bool(llm_cfg.enabled and llm_cfg.api_key)
    transcriber = WhisperTranscriber(base_cfg.model_path, base_cfg.asr)
    tokenizer = JapaneseTokenizer() if to_process else None

    cand_pool: dict[Path, list[SubtitleLine]] = {}
    seeded_folders: set[Path] = set()
    results: list[EpisodeResult] = []
    cancelled = False
    ep_total = len(to_process)

    def _emit_progress(ep_index: int, ep_name: str, stage: str, stage_label: str, ep_pct: int) -> None:
        if on_progress is None:
            return
        if ep_total <= 0:
            overall = 100 if stage == "done" else 0
        else:
            overall = min(100, max(0, int(((ep_index - 1) * 100 + ep_pct) / ep_total)))
        on_progress({
            "ep_index": ep_index,
            "ep_total": ep_total,
            "ep_name": ep_name,
            "stage": stage,
            "stage_label": stage_label,
            "ep_pct": max(0, min(100, int(ep_pct))),
            "overall_pct": overall,
            "use_llm": llm_active,
        })

    for ep_idx, mkv in enumerate(to_process, 1):
        if cancel_event is not None and cancel_event.is_set():
            cancelled = True
            log.warning("\n[!] 任务已由用户中途取消，跳过剩余 %d 集。", ep_total - ep_idx + 1)
            _emit_progress(ep_idx, mkv.name, "cancelled", "已取消", 0)
            break

        if mkv.parent not in seeded_folders:
            seeded_folders.add(mkv.parent)
            auto_seed_dictionary(mkv.parent, tokenizer=tokenizer, sample_mkv=mkv)

        log.info("\n=== 处理 (%d/%d): %s ===", ep_idx, ep_total, mkv.name)
        try:
            res, ep_lines = _process_one(
                mkv=mkv,
                base_cfg=base_cfg,
                tools=tools,
                transcriber=transcriber,
                tokenizer=tokenizer,
                keep_srt=keep_srt,
                use_furigana=use_furigana,
                llm_cfg=llm_cfg,
                cancel_event=cancel_event,
                stage_cb=lambda st, lb, pct, _i=ep_idx, _n=mkv.name: _emit_progress(_i, _n, st, lb, pct),
            )
            results.append(res)
            if res.ok and use_furigana and ep_lines:
                cand_pool.setdefault(mkv.parent, []).extend(ep_lines)
        except JobCancelledError:
            cancelled = True
            log.warning("  [!] 当前集已安全中止（原视频未被改动）。")
            _emit_progress(ep_idx, mkv.name, "cancelled", "已取消", 0)
            break
        except Exception as exc:  # noqa: BLE001
            summary = " ".join(str(exc).split())[:200]
            log.error("  [X] 失败: %s", summary)
            results.append(EpisodeResult(mkv.name, ok=False, error=summary))

    # 收尾：按番剧目录更新人名候选词典
    if use_furigana and tokenizer is not None:
        for folder, segs in cand_pool.items():
            try:
                cands = collect_candidates(segs, tokenizer)
                p, changed, n = update_dict(folder, cands)
                log.info("[词典] %s  候选 %d 条%s", p, n, "（已更新）" if changed else "（无变化）")
            except Exception as exc:  # noqa: BLE001
                log.warning("[词典] %s 更新失败: %s", folder, exc)

    done = [r for r in results if r.ok]
    failed = [r for r in results if not r.ok]
    total_min = (time.monotonic() - t_run) / 60.0

    if not cancelled:
        last_name = to_process[-1].name if to_process else ""
        _emit_progress(max(1, ep_total), last_name, "done", "全部完成", 100)

    log.info("\n%s", "=" * 60)
    log.info(" 本次运行汇总%s", "（已中途取消）" if cancelled else "")
    log.info("   扫描到        : %d 集 mkv", len(candidates))
    log.info("   已有日语轨跳过: %d 集", skipped_done)
    if done:
        avg_min = sum(r.elapsed_s for r in done) / len(done) / 60.0
        sum_min = sum(r.elapsed_s for r in done) / 60.0
        log.info("   新处理成功    : %d 集（共 %.1f 分钟，平均 %.1f 分钟/集）", len(done), sum_min, avg_min)
    else:
        log.info("   新处理成功    : 0 集")
    log.info("   失败          : %d 集", len(failed))
    for r in failed:
        log.info("     × %s\n       %s", r.name, r.error)
    log.info("   总用时        : %.1f 分钟", total_min)
    log.info("%s\n%s", "=" * 60, "已中途取消" if cancelled else "全部完成")
    if cancelled:
        return 130
    return 1 if failed else 0
