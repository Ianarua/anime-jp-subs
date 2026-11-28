# -*- coding: utf-8 -*-
"""可选的 LLM 字幕校对层（OpenAI 兼容接口，默认适配 DeepSeek）。

核心设计：
  1. 增量输出（edits-only）：只让模型返回「确实需要修改」的 id 与文本，输出 token 减少 ~80%，
     速度更快、更省费、且未修改的条目 100% 保持原样与原时间戳；
  2. 并发分批（默认 4 并发），单批失败自动降级保留原文，绝不中断整集流水线；
  3. 结合上下文、番剧词典、以及可选的原片中文字幕参考，专修同音错字、听错外来语和人名。
"""

from __future__ import annotations

import json
import logging
import re
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import replace

from ..core.config import LlmConfig
from ..core.models import SubtitleLine

log = logging.getLogger(__name__)

_SYSTEM_PROMPT = """你是专业的日语动画字幕校对员。
你会收到一批 Whisper 听写的日语动画台词（每条有 id 和 text），以及可选的前后文、专有名词表、和对应时间段的中文字幕参考。

任务规则（严格遵守）：
1. 只修正明显的语音识别错误、同音异字、听错的片假名外来语、以及角色人名（例如把「自社になる」结合上下文修为「ミュージシャンになる」）。
2. 若提供了中文字幕参考，仅借其理解剧情语义与人名，输出必须保持自然地道的日语原声台词，不要把中文直译覆盖原本听对的日语。
3. 严禁增删、合并或拆分条目，绝对不要编造新 id。
4. 为节省输出，**只返回需要修改的条目**；原本正确的条目不要输出。若全部正确返回 {"edits": []}。
5. 只输出纯 JSON，不要解释或代码块，格式：
{"edits": [{"id": 1, "text": "修正后的日语台词"}]}
"""


def _extract_json(raw: str) -> dict:
    raw = raw.strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw)
    return json.loads(raw)


def _call_chat_api(cfg: LlmConfig, user_prompt: str) -> tuple[dict, dict]:
    url = f"{cfg.base_url}/chat/completions"
    payload: dict = {
        "model": cfg.model,
        "temperature": cfg.temperature,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
    }
    if cfg.disable_thinking:
        payload["thinking"] = {"type": "disabled"}
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {cfg.api_key}",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=cfg.timeout_s) as resp:
        body = json.loads(resp.read().decode("utf-8", "replace"))
    content = body["choices"][0]["message"]["content"]
    return _extract_json(content), body.get("usage") or {}


def _build_batch_prompt(
    batch: list[tuple[int, SubtitleLine]],
    prev_ctx: list[SubtitleLine],
    next_ctx: list[SubtitleLine],
    glossary: dict[str, str] | None,
    cn_refs: list[SubtitleLine] | None,
) -> str:
    parts: list[str] = []

    if glossary:
        terms = "、".join(f"{k}({v})" for k, v in list(glossary.items())[:50])
        parts.append(f"【专有名词表】\n{terms}")

    if prev_ctx:
        parts.append("【前文参考（只读）】\n" + "\n".join(x.text for x in prev_ctx))

    if cn_refs and batch:
        t0 = batch[0][1].start - 2.0
        t1 = batch[-1][1].end + 2.0
        matched_cn = [c.text for c in cn_refs if c.end >= t0 and c.start <= t1]
        if matched_cn:
            parts.append("【对应时间段中文字幕参考（仅用于纠错语义与人名）】\n" + "\n".join(matched_cn[:60]))

    items_json = [{"id": idx, "text": ln.text} for idx, ln in batch]
    parts.append("【待校对台词（只返回需要修改的 edits）】\n" + json.dumps(items_json, ensure_ascii=False))

    if next_ctx:
        parts.append("【后文参考（只读）】\n" + "\n".join(x.text for x in next_ctx))

    return "\n\n".join(parts)


def polish_subtitles(
    lines: list[SubtitleLine],
    cfg: LlmConfig,
    glossary: dict[str, str] | None = None,
    cn_refs: list[SubtitleLine] | None = None,
    max_workers: int = 4,
) -> tuple[list[SubtitleLine], int]:
    """用 LLM 并发分批校对字幕文本，返回 (校对后列表, 实际改动的条数)。"""
    if not cfg.enabled or not cfg.api_key or not lines:
        return lines, 0

    out = [replace(x) for x in lines]
    batch_size = max(10, cfg.batch_size)
    total_batches = (len(out) + batch_size - 1) // batch_size

    jobs: list[tuple[int, int, int, str]] = []
    for bi in range(total_batches):
        lo = bi * batch_size
        hi = min(len(out), lo + batch_size)
        batch = [(i, out[i]) for i in range(lo, hi)]
        prev_ctx = out[max(0, lo - 3) : lo]
        next_ctx = out[hi : min(len(out), hi + 3)]
        prompt = _build_batch_prompt(batch, prev_ctx, next_ctx, glossary, cn_refs)
        jobs.append((bi, lo, hi, prompt))

    log.info("  [LLM校对] 使用 %s 并发 %d 批校对 %d 条字幕...", cfg.model, total_batches, len(out))
    changed = 0
    total_prompt_tok = 0
    total_comp_tok = 0
    total_reason_tok = 0

    def _run_job(job: tuple[int, int, int, str]):
        bi, lo, hi, prompt = job
        res, usage = _call_chat_api(cfg, prompt)
        edits = res.get("edits") if "edits" in res else (res.get("items") or [])
        return bi, lo, hi, edits, usage

    workers = min(max_workers, max(1, total_batches))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = {pool.submit(_run_job, job): job[0] for job in jobs}
        for fut in as_completed(futs):
            bi = futs[fut]
            try:
                _, lo, hi, edits, usage = fut.result()
                total_prompt_tok += int(usage.get("prompt_tokens") or 0)
                total_comp_tok += int(usage.get("completion_tokens") or 0)
                details = usage.get("completion_tokens_details") or {}
                total_reason_tok += int(details.get("reasoning_tokens") or 0)
                batch_changed = 0
                for item in edits or []:
                    idx = item.get("id")
                    new_text = (item.get("text") or "").strip()
                    if isinstance(idx, int) and lo <= idx < hi and new_text and new_text != out[idx].text:
                        out[idx].text = new_text
                        changed += 1
                        batch_changed += 1
                log.info("  [LLM校对] 第 %d/%d 批完成（修正 %d 条）", bi + 1, total_batches, batch_changed)
            except Exception as exc:  # noqa: BLE001
                log.warning("  [LLM校对] 第 %d/%d 批失败（%s），该批保留原文", bi + 1, total_batches, exc)

    log.info(
        "  [LLM校对] 全部完成，共修正 %d/%d 条字幕（tokens: in=%d, out=%d%s）",
        changed,
        len(out),
        total_prompt_tok,
        total_comp_tok,
        f", reasoning={total_reason_tok}" if total_reason_tok else "",
    )
    return out, changed
