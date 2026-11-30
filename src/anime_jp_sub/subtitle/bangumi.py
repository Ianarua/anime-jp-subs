# -*- coding: utf-8 -*-
"""基于 Bangumi 开放 API 的本地静默角色名预填充（0 Token，离线/失败时自动静默跳过）。"""

from __future__ import annotations

import json
import logging
import os
import re
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from .dictionary import DICT_NAME, save_structured_dict
from .tokenizer import JapaneseTokenizer, to_hiragana

log = logging.getLogger(__name__)

_UA = "anime-jp-sub/0.3.0 (https://github.com/Ianarua/anime-jp-subs)"
_BGM_API = "https://api.bgm.tv/v0"
_MAX_RETRIES = 3

# 单次进程级熔断标记：连续 3 次重试失败或触发 403/429 后本次不再继续请求 Bangumi
_circuit_open = False

_GENERIC_FOLDER_RE = re.compile(
    r"^(?:"
    r"\d{4}[.\-_]?\d{1,2}(?:月|番|q[1-4])?|"
    r"s\d{1,2}(?:e\d{1,3})?|season\s*\d+|"
    r"ep?\s*\d{1,3}|第?\d{1,3}[话話集]|"
    r"anime|downloads?|desktop|videos?|movies?|temp|tmp\w*|test\w*|"
    r"new\s*folder|新建文件夹|下载|桌面|视频|新番|番剧|动画|动漫"
    r")$",
    re.IGNORECASE,
)

_EPISODE_TAIL_RE = re.compile(
    r"(?:\s*[-_]\s*|\s+)(?:S\d{1,2}E\d{1,3}|EP?\d{1,3}|第?\d{1,3}[话話集]|\d{1,3}(?:v\d)?)(?:\s|$).*",
    re.IGNORECASE,
)

_TECH_TAG_RE = re.compile(
    r"\b(?:S\d{1,2}E\d{1,3}|S\d{1,2}|Season\s*\d+|EP?\d{1,3}|"
    r"1080p|720p|2160p|4K|WEB-?DL|WEBRip|BDRip|BD|TVRip|CR|B-Global|"
    r"HEVC|AVC|H\.?264|H\.?265|x264|x265|10bit|8bit|AAC|FLAC|OPUS|"
    r"SC_TC|CHS|CHT|BIG5|GB|JP|JPN|RAW|RAWS)\b",
    re.IGNORECASE,
)

_KANJI_RE = re.compile(r"[\u4E00-\u9FFF\u3400-\u4DBF々]")
_ALL_KANJI_RE = re.compile(r"^[\u4E00-\u9FFF\u3400-\u4DBF々]+$")
_KATAKANA_RE = re.compile(r"[\u30A1-\u30F6ー]+")
_HIRAGANA_RE = re.compile(r"^[\u3041-\u3096ー]+$")

# 标准 Hepburn / 训令式罗马字 → 平假名映射表（最长匹配）
_ROMAJI_MAP: dict[str, str] = {
    "kya": "きゃ", "kyu": "きゅ", "kyo": "きょ",
    "sha": "しゃ", "shu": "しゅ", "sho": "しょ", "sya": "しゃ", "syu": "しゅ", "syo": "しょ",
    "cha": "ちゃ", "chu": "ちゅ", "cho": "ちょ", "tya": "ちゃ", "tyu": "ちゅ", "tyo": "ちょ",
    "nya": "にゃ", "nyu": "にゅ", "nyo": "にょ",
    "hya": "ひゃ", "hyu": "ひゅ", "hyo": "ひょ",
    "mya": "みゃ", "myu": "みゅ", "myo": "みょ",
    "rya": "りゃ", "ryu": "りゅ", "ryo": "りょ",
    "gya": "ぎゃ", "gyu": "ぎゅ", "gyo": "ぎょ",
    "ja": "じゃ", "ju": "じゅ", "jo": "じょ", "jya": "じゃ", "jyu": "じゅ", "jyo": "じょ",
    "zya": "じゃ", "zyu": "じゅ", "zyo": "じょ",
    "bya": "びゃ", "byu": "びゅ", "byo": "びょ",
    "pya": "ぴゃ", "pyu": "ぴゅ", "pyo": "ぴょ",
    "shi": "し", "chi": "ち", "tsu": "つ", "fu": "ふ",
    "fa": "ふぁ", "fi": "ふぃ", "fe": "ふぇ", "fo": "ふぉ",
    "ti": "ち", "tu": "つ", "si": "し", "zi": "じ", "di": "ぢ", "du": "づ",
    "ka": "か", "ki": "き", "ku": "く", "ke": "け", "ko": "こ",
    "sa": "さ", "su": "す", "se": "せ", "so": "そ",
    "ta": "た", "te": "て", "to": "と",
    "na": "な", "ni": "に", "nu": "ぬ", "ne": "ね", "no": "の",
    "ha": "は", "hi": "ひ", "hu": "ふ", "he": "へ", "ho": "ほ",
    "ma": "ま", "mi": "み", "mu": "む", "me": "め", "mo": "も",
    "ya": "や", "yu": "ゆ", "yo": "よ",
    "ra": "ら", "ri": "り", "ru": "る", "re": "れ", "ro": "ろ",
    "wa": "わ", "wo": "を",
    "ga": "が", "gi": "ぎ", "gu": "ぐ", "ge": "げ", "go": "ご",
    "za": "ざ", "ji": "じ", "zu": "ず", "ze": "ぜ", "zo": "ぞ",
    "da": "だ", "de": "で", "do": "ど",
    "ba": "ば", "bi": "び", "bu": "ぶ", "be": "べ", "bo": "ぼ",
    "pa": "ぱ", "pi": "ぴ", "pu": "ぷ", "pe": "ぺ", "po": "ぽ",
    "va": "ゔぁ", "vi": "ゔぃ", "vu": "ゔ", "ve": "ゔぇ", "vo": "ゔぉ",
    "a": "あ", "i": "い", "u": "う", "e": "え", "o": "お",
}

_MACRON_MAP = str.maketrans({
    "ā": "aa", "ī": "ii", "ū": "uu", "ē": "ei", "ō": "ou",
    "â": "aa", "î": "ii", "û": "uu", "ê": "ei", "ô": "ou",
})


class _BangumiBlockedError(RuntimeError):
    """遇到 403/429 风控限流或连续 3 次网络失败时抛出以触发熔断。"""


def reset_circuit_breaker() -> None:
    global _circuit_open
    _circuit_open = False


def romaji_to_hiragana(text: str) -> str:
    """将罗马字人名转换为平假名（保留词间空格供姓名拆分）。"""
    s = (text or "").strip().lower().translate(_MACRON_MAP)
    if not s:
        return ""
    tokens = re.split(r"[\s・·\-]+", s)
    out_tokens: list[str] = []
    for tok in tokens:
        tok = re.sub(r"[^a-z']", "", tok)
        if not tok:
            continue
        i = 0
        n = len(tok)
        buf: list[str] = []
        while i < n:
            ch = tok[i]
            if ch == "'":
                i += 1
                continue
            if i + 2 < n and tok[i : i + 3] == "tch":
                buf.append("っ")
                i += 1
                continue
            if i + 1 < n and ch == tok[i + 1] and ch not in "aeioun":
                buf.append("っ")
                i += 1
                continue
            if ch == "n":
                if i + 1 == n:
                    buf.append("ん")
                    i += 1
                    continue
                nxt = tok[i + 1]
                if nxt == "'":
                    buf.append("ん")
                    i += 2
                    continue
                if nxt == "n" and (i + 2 == n or tok[i + 2] not in "aeiouy"):
                    buf.append("ん")
                    i += 1
                    continue
                if nxt not in "aeiouy":
                    buf.append("ん")
                    i += 1
                    continue
            if ch == "m" and i + 1 < n and tok[i + 1] in "bpm":
                buf.append("ん")
                i += 1
                continue

            matched = False
            for ln in (3, 2, 1):
                sub = tok[i : i + ln]
                if sub in _ROMAJI_MAP:
                    buf.append(_ROMAJI_MAP[sub])
                    i += ln
                    matched = True
                    break
            if not matched:
                return ""
        out_tokens.append("".join(buf))
    return " ".join(out_tokens)


def clean_anime_title(raw_name: str, is_filename: bool = False) -> str:
    """从文件夹名或 .mkv 文件名提取干净的番剧标题；若为通用/纯集数名则返回空串。"""
    raw = (raw_name or "").strip()
    if is_filename:
        raw = re.sub(r"\.(?:mkv|mp4|mka|avi|ts)$", "", raw, flags=re.IGNORECASE)
    if not raw or _GENERIC_FOLDER_RE.match(raw):
        return ""
    s = re.sub(r"\[[^\]]*\]|【[^】]*】|\([^)]*\)|（[^）]*）", " ", raw)
    # 剥离「剧场版 / 劇場版 / 映画 / OVA」等前缀与书名号，避免干扰 Bangumi 搜索权重
    s = re.sub(r"^(?:剧场版|劇場版|电影版|映画|OVA|OAD|SP)\s*", "", s.strip(), flags=re.IGNORECASE)
    s = re.sub(r"[「」『』《》]", " ", s)
    if is_filename:
        s = _EPISODE_TAIL_RE.sub("", s)
    s = _TECH_TAG_RE.sub(" ", s)
    s = re.sub(r"第?\d{1,3}[话話集]", " ", s)
    s = re.sub(r"[_\-]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) < 2 or _GENERIC_FOLDER_RE.match(s) or re.fullmatch(r"[\d.\s]+", s):
        return ""
    return s


def _norm_cmp(s: str) -> str:
    return re.sub(r"[\s\-_・·:：!！?？。、,.「」『』()（）\[\]【】]", "", (s or "").lower())


def extract_title_candidates(folder: Path, sample_mkv: Path | None = None) -> list[str]:
    """提取番剧名称候选：优先 .mkv 原始长文件名，其次番剧文件夹名（供交叉印证）。"""
    out: list[str] = []
    seen: set[str] = set()

    def _add(t: str) -> None:
        key = _norm_cmp(t)
        if t and key and key not in seen:
            seen.add(key)
            out.append(t)

    mkv = sample_mkv
    if mkv is None and folder.is_dir():
        try:
            mkv = next((p for p in sorted(folder.glob("*.mkv")) if ".jp." not in p.name), None)
        except OSError:
            mkv = None
    if mkv is not None:
        _add(clean_anime_title(mkv.name, is_filename=True))
    _add(clean_anime_title(folder.name, is_filename=False))
    return out


def _is_latin_query(q: str) -> bool:
    letters = re.findall(r"[a-zA-Z]", q)
    return len(letters) >= 4 and len(letters) >= len(re.sub(r"\s+", "", q)) * 0.6


def _match_score(q_norm: str, candidate_names: list[str]) -> int:
    """返回匹配等级：2=精确相等，1=可靠子串命中，0=不匹配。短简称（<=2字）仅允许精确相等。"""
    if not q_norm:
        return 0
    best = 0
    for n in candidate_names:
        if not n:
            continue
        if n == q_norm:
            return 2
        if len(q_norm) <= 2:
            continue
        if q_norm in n or n in q_norm:
            shorter = min(len(q_norm), len(n))
            longer = max(len(q_norm), len(n))
            if shorter / longer >= 0.45 or shorter >= 8:
                best = max(best, 1)
    return best


def _title_matches(q_norm: str, candidate_names: list[str]) -> bool:
    return _match_score(q_norm, candidate_names) > 0


def _extract_subject_aliases(subject_detail: dict[str, Any] | None) -> list[str]:
    if not isinstance(subject_detail, dict):
        return []
    out: list[str] = []
    for k in ("name", "name_cn"):
        v = str(subject_detail.get(k) or "").strip()
        if v:
            out.append(v)
    for item in subject_detail.get("infobox") or []:
        key = str(item.get("key") or "").strip()
        if key not in ("别名", "英文名", "中文名", "日文名", "罗马字"):
            continue
        val = item.get("value")
        if isinstance(val, str) and val.strip():
            out.append(val.strip())
        elif isinstance(val, list):
            for sub in val:
                if isinstance(sub, dict) and str(sub.get("v") or "").strip():
                    out.append(str(sub["v"]).strip())
    return out


def _bgm_request(path: str, payload: dict[str, Any] | None = None, timeout_s: float = 8.0) -> Any:
    """带温和退避（最多重试 3 次）与 403/429 即停保护的 Bangumi 请求封装。"""
    global _circuit_open
    if _circuit_open:
        raise _BangumiBlockedError("Bangumi 请求已熔断")

    url = f"{_BGM_API}{path}"
    headers = {"User-Agent": _UA}
    data = None
    method = "GET"
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
        method = "POST"

    last_exc: Exception | None = None
    for attempt in range(_MAX_RETRIES):
        try:
            req = urllib.request.Request(url, data=data, headers=headers, method=method)
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                return json.loads(resp.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as exc:
            # 遇到 403/429 立即停手不重试，避免触发风控
            if exc.code in (403, 429):
                _circuit_open = True
                raise _BangumiBlockedError(f"HTTP {exc.code}") from exc
            if 400 <= exc.code < 500:
                raise
            last_exc = exc
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
        if attempt < _MAX_RETRIES - 1:
            time.sleep(0.5 * (2 ** attempt))

    _circuit_open = True
    raise _BangumiBlockedError(f"重试 {_MAX_RETRIES} 次后仍无法连接：{last_exc}") from last_exc


def _extract_infobox_reading(infobox: list[dict[str, Any]] | None) -> str:
    kana = ""
    romaji = ""
    for item in infobox or []:
        key = str(item.get("key") or "").strip()
        val = item.get("value")
        if isinstance(val, list):
            for sub in val:
                if not isinstance(sub, dict):
                    continue
                k = str(sub.get("k") or "").strip()
                v = str(sub.get("v") or "").strip()
                if not v:
                    continue
                if "假名" in k and not kana:
                    kana = v
                elif ("罗马" in k or "romaji" in k.lower()) and not romaji:
                    romaji = v
        elif isinstance(val, str):
            v = val.strip()
            if "假名" in key and v and not kana:
                kana = v
            elif ("罗马" in key or "romaji" in key.lower()) and v and not romaji:
                romaji = v

    if kana:
        cleaned = re.sub(r"[・·/／、,]+", " ", to_hiragana(kana))
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        if cleaned and all(_HIRAGANA_RE.match(p) for p in cleaned.split(" ")):
            return cleaned
    if romaji:
        converted = romaji_to_hiragana(romaji)
        if converted and all(_HIRAGANA_RE.match(p) for p in converted.split(" ")):
            return converted
    return ""


def _split_kanji_fullname(
    name: str,
    r_parts: list[str],
    tokenizer: JapaneseTokenizer | None = None,
) -> list[str] | None:
    """将无空格的全汉字姓名（如 此花雛子 / 天王寺美麗）按 2 段读音拆成 [姓, 名]。"""
    if len(r_parts) != 2 or not _ALL_KANJI_RE.match(name) or len(name) < 4:
        return None
    # 1. 优先用 SudachiPy 找与第 1 段读音吻合的前缀切点（可准确切出 天王寺+美麗 / 二階堂+春希）
    if tokenizer is not None:
        try:
            toks = tokenizer.tokenize(name)
            acc_surf = ""
            acc_read = ""
            for t in toks[:-1]:
                acc_surf += t.surface
                acc_read += to_hiragana(t.reading)
                rem = name[len(acc_surf) :]
                if acc_read == r_parts[0] and len(acc_surf) >= 2 and len(rem) >= 2:
                    return [acc_surf, rem]
        except Exception:  # noqa: BLE001
            pass
    # 2. 4 字全汉字名（日漫最常见的 2+2 姓名，如 此花雛子 / 霧島姫子 / 友成伊月）
    if len(name) == 4:
        return [name[:2], name[2:]]
    return None


def _split_character_entries(
    name: str,
    reading: str,
    tokenizer: JapaneseTokenizer | None = None,
) -> list[tuple[str, str]]:
    """把角色全名与读音拆成动画台词里真实会喊的短称呼（姓 / 名 / 片假名段）及全名。"""
    clean_name = re.sub(r"\s+", " ", (name or "").strip())
    if not clean_name:
        return []
    if not _KANJI_RE.search(clean_name) and not _KATAKANA_RE.search(clean_name):
        return []

    out: list[tuple[str, str]] = []
    n_parts = [p for p in re.split(r"[\s・·]+", clean_name) if p]
    compact_name = "".join(n_parts)

    if not reading:
        # 没有纯假名/罗马字时，纯片假名多段名（如 ラック・ロックフランゼン）仍可按中点拆出各段！
        for np_ in n_parts:
            if _KATAKANA_RE.fullmatch(np_) and len(np_) >= 2:
                out.append((np_, to_hiragana(np_)))
            elif _KANJI_RE.search(np_) and tokenizer is not None:
                fb = to_hiragana("".join(t.reading for t in tokenizer.tokenize(np_)))
                if fb and _HIRAGANA_RE.match(fb):
                    out.append((np_, fb))
        if len(n_parts) > 1 and _KANJI_RE.search(compact_name) and tokenizer is not None:
            fb = to_hiragana("".join(t.reading for t in tokenizer.tokenize(compact_name)))
            if fb and _HIRAGANA_RE.match(fb):
                out.append((compact_name, fb))
        return out

    r_parts = [p for p in reading.split(" ") if p]
    compact_reading = "".join(r_parts)

    # 1. 无空格原名 + 2 段读音：尝试按「汉字+假名边界」或「全汉字姓名」拆分
    if len(n_parts) == 1 and len(r_parts) == 2:
        m = re.match(r"^([\u4E00-\u9FFF\u3400-\u4DBF々]+)([\u30A1-\u30F6ー\u3041-\u3096]+)$", n_parts[0])
        if m:
            n_parts = [m.group(1), m.group(2)]
        else:
            split_k = _split_kanji_fullname(n_parts[0], r_parts, tokenizer=tokenizer)
            if split_k:
                n_parts = split_k

    # 2. 段落数对齐时逐段输出；片假名段即使段落数不等也能独立转平假名
    if len(n_parts) == len(r_parts) and len(n_parts) >= 2:
        for np_, rp_ in zip(n_parts, r_parts):
            if len(np_) >= 2:
                out.append((np_, rp_))
    elif len(n_parts) >= 2:
        for np_ in n_parts:
            if _KATAKANA_RE.fullmatch(np_) and len(np_) >= 2:
                out.append((np_, to_hiragana(np_)))

    # 3. 含汉字全名或单词名本身也保留
    if _KANJI_RE.search(compact_name) or len(n_parts) == 1:
        out.append((compact_name, compact_reading))

    return out


def _resolve_subject_id(candidates: list[str], timeout_s: float = 8.0) -> int | None:
    """结合多候选标题（.mkv 文件名 + 文件夹名）确定唯一可信的 Bangumi 番剧 ID。"""
    search_results: list[tuple[str, list[dict[str, Any]]]] = []
    for title in candidates:
        sr = _bgm_request(
            "/search/subjects?limit=5",
            payload={"keyword": title, "filter": {"type": [2]}},
            timeout_s=timeout_s,
        )
        items = sr.get("data") if isinstance(sr, dict) else []
        if items:
            search_results.append((title, items))

    if not search_results:
        return None

    # 1. 双源交叉印证：文件名与文件夹名搜出的 Top 3 指向同一个 ID -> 极高置信度直接命中
    if len(search_results) >= 2:
        top_sets = [{int(it["id"]) for it in items[:3] if it.get("id")} for _, items in search_results]
        common = top_sets[0].intersection(*top_sets[1:])
        if len(common) == 1:
            return next(iter(common))
        if len(common) > 1:
            for it in search_results[0][1][:3]:
                sid = int(it["id"])
                if sid in common:
                    return sid

    # 2. 单边精确优先 + 歧义放弃：避免 A/B 近名冲突时硬凑 B 的角色
    for title, items in search_results:
        q_norm = _norm_cmp(title)
        exact_ids: list[int] = []
        fuzzy_ids: list[int] = []
        for it in items:
            sid = it.get("id")
            if not sid:
                continue
            names = [_norm_cmp(it.get("name_cn") or ""), _norm_cmp(it.get("name") or "")]
            sc = _match_score(q_norm, names)
            if sc == 2:
                exact_ids.append(int(sid))
            elif sc == 1:
                fuzzy_ids.append(int(sid))

        if len(exact_ids) == 1:
            return exact_ids[0]
        if len(exact_ids) > 1:
            continue  # 同名歧义，不盲猜

        if len(fuzzy_ids) == 1:
            return fuzzy_ids[0]

        # 英文 / 罗马音名查前 2 条详情别名
        if not fuzzy_ids and _is_latin_query(title):
            alias_exact: list[int] = []
            alias_fuzzy: list[int] = []
            for it in items[:2]:
                sid = it.get("id")
                if not sid:
                    continue
                try:
                    detail = _bgm_request(f"/subjects/{sid}", timeout_s=timeout_s)
                    aliases = [_norm_cmp(a) for a in _extract_subject_aliases(detail)]
                    sc = _match_score(q_norm, aliases)
                    if sc == 2:
                        alias_exact.append(int(sid))
                    elif sc == 1:
                        alias_fuzzy.append(int(sid))
                except _BangumiBlockedError:
                    raise
                except Exception:  # noqa: BLE001
                    continue
            if len(alias_exact) == 1:
                return alias_exact[0]
            if not alias_exact and len(alias_fuzzy) == 1:
                return alias_fuzzy[0]

    return None


def _fetch_characters_for_subject(
    subject_id: int,
    tokenizer: JapaneseTokenizer | None = None,
    max_chars: int = 15,
    timeout_s: float = 8.0,
) -> list[tuple[str, str]]:
    chars = _bgm_request(f"/subjects/{subject_id}/characters", timeout_s=timeout_s)
    if not isinstance(chars, list) or not chars:
        return []

    priority = {"主角": 0, "配角": 1}
    chars.sort(key=lambda c: priority.get(str(c.get("relation") or ""), 2))
    selected = chars[:max_chars]

    def _fetch_detail(c: dict[str, Any]) -> tuple[str, str]:
        cid = c.get("id")
        cname = str(c.get("name") or "").strip()
        if not cid or not cname:
            return "", ""
        try:
            time.sleep(0.1)
            detail = _bgm_request(f"/characters/{cid}", timeout_s=timeout_s)
            reading = _extract_infobox_reading(detail.get("infobox") if isinstance(detail, dict) else None)
            return cname, reading
        except Exception:  # noqa: BLE001
            return cname, ""

    pairs: list[tuple[str, str]] = []
    seen: set[str] = set()
    # 限制 2 并发 + 轻度错峰，对 Bangumi 接口友好不触发限流
    with ThreadPoolExecutor(max_workers=2) as pool:
        futs = [pool.submit(_fetch_detail, c) for c in selected]
        for fut in as_completed(futs):
            cname, reading = fut.result()
            if not cname:
                continue
            for surf, rd in _split_character_entries(cname, reading, tokenizer=tokenizer):
                if len(surf) >= 2 and rd and surf not in seen:
                    seen.add(surf)
                    pairs.append((surf, rd))
    return pairs


def fetch_anime_characters(
    title: str,
    tokenizer: JapaneseTokenizer | None = None,
    max_chars: int = 15,
    timeout_s: float = 8.0,
) -> list[tuple[str, str]]:
    """按单个番剧名称从 Bangumi 抓取主要角色名与平假名读音（0 LLM Token）。"""
    q = clean_anime_title(title)
    if not q:
        return []
    sid = _resolve_subject_id([q], timeout_s=timeout_s)
    if sid is None:
        return []
    return _fetch_characters_for_subject(sid, tokenizer=tokenizer, max_chars=max_chars, timeout_s=timeout_s)


def auto_seed_dictionary(
    folder: Path,
    tokenizer: JapaneseTokenizer | None = None,
    sample_mkv: Path | None = None,
) -> Path | None:
    """新番剧目录首次处理前静默从 Bangumi 预填人名词典（已有词典或联网失败则静默跳过）。"""
    folder = Path(folder)
    if os.environ.get("ANIME_JP_SUB_NO_BANGUMI") or _circuit_open:
        return None
    dict_path = folder / DICT_NAME
    if dict_path.is_file():
        return None
    candidates = extract_title_candidates(folder, sample_mkv=sample_mkv)
    if not candidates:
        return None
    try:
        sid = _resolve_subject_id(candidates)
        if sid is None:
            return None
        pairs = _fetch_characters_for_subject(sid, tokenizer=tokenizer)
    except Exception as exc:  # noqa: BLE001
        log.debug("Bangumi 角色名静默预填跳过（%s）：%s", candidates, exc)
        return None
    if not pairs:
        return None
    try:
        saved = save_structured_dict(
            folder,
            [{"surface": s, "reading": r} for s, r in pairs],
        )
        log.debug("已静默预填 %d 条角色名到 %s", len(pairs), saved)
        return saved
    except Exception as exc:  # noqa: BLE001
        log.debug("写入预填词典失败：%s", exc)
        return None
