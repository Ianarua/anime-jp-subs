# -*- coding: utf-8 -*-
"""统一强类型配置加载（环境变量 > 番剧目录 config.ini > 项目根 config.ini > 默认值）。"""

from __future__ import annotations

import configparser
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

CONFIG_NAME = "config.ini"


def project_root() -> Path | None:
    """向上查找 pyproject.toml 所在项目根目录；pip 安装环境返回 None。"""
    for parent in Path(__file__).resolve().parents:
        if (parent / "pyproject.toml").is_file():
            return parent
    return None


@dataclass(slots=True)
class PathsConfig:
    ffmpeg: str = ""
    ffprobe: str = ""
    mkvmerge: str = ""
    mkvpropedit: str = ""
    model_dir: Path = field(default_factory=lambda: (project_root() or Path.cwd()) / "models")
    tools_dir: Path = field(default_factory=lambda: _default_tools_dir())
    log_dir: Path | None = None
    font_path: Path | None = None


@dataclass(slots=True)
class AsrConfig:
    model_name: str = "large-v3"
    language: str = "ja"
    compute_type: str = "int8"
    beam_size: int = 5
    vad_filter: bool = True
    vad_threshold: float = 0.45
    vad_min_speech_ms: int = 100
    vad_max_speech_s: float = 10.0
    vad_min_silence_ms: int = 300
    vad_speech_pad_ms: int = 80
    use_dict_hotwords: bool = True


@dataclass(slots=True)
class SegmentConfig:
    line_width_ratio: float = 0.80
    pause_cut_s: float = 0.50
    first_token_gap_s: float = 0.45
    lead_in_s: float = 0.05
    min_show_s: float = 0.45
    min_gap_s: float = 0.04


@dataclass(slots=True)
class FuriganaConfig:
    main_px: int | None = None
    bottom_px: int | None = None
    max_chars: int | None = None
    main_height_ratio: float = 60 / 1080
    ruby_ratio: float = 27 / 60
    ruby_min_ratio: float = 0.30
    bottom_ratio: float = 50 / 1080
    margin_x_ratio: float = 0.0208
    main_outline: int = 3
    ruby_outline: int = 2
    main_bold: bool = True
    ruby_bold: bool = True


@dataclass(slots=True)
class LlmConfig:
    enabled: bool = False
    explicitly_disabled: bool = False
    base_url: str = "https://api.deepseek.com"
    api_key: str = ""
    model: str = "deepseek-flash"
    batch_size: int = 100
    timeout_s: int = 90
    temperature: float = 0.2
    disable_thinking: bool = True


@dataclass(slots=True)
class AppConfig:
    paths: PathsConfig = field(default_factory=PathsConfig)
    asr: AsrConfig = field(default_factory=AsrConfig)
    segment: SegmentConfig = field(default_factory=SegmentConfig)
    furigana: FuriganaConfig = field(default_factory=FuriganaConfig)
    llm: LlmConfig = field(default_factory=LlmConfig)

    @property
    def model_path(self) -> Path:
        p = self.paths.model_dir
        if p.name.lower() == self.asr.model_name.lower():
            return p
        if p.is_dir() and any((p / f).is_file() for f in ("model.bin", "config.json", "tokenizer.json")):
            return p
        return p / self.asr.model_name


def _default_tools_dir() -> Path:
    root = project_root()
    if root is not None:
        return root / "tools"
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home())
    return base / "anime-jp-sub" / "tools"


def _config_files(folder: Path | None = None) -> list[Path]:
    files: list[Path] = []
    env_cfg = os.environ.get("ANIME_JP_SUB_CONFIG")
    if env_cfg:
        files.append(Path(env_cfg))
    else:
        root = project_root()
        if root is not None:
            files.append(root / CONFIG_NAME)
        files.append(Path(__file__).resolve().parent / CONFIG_NAME)
    if folder is not None:
        files.append(Path(folder) / CONFIG_NAME)
    return files


def _read_raw_ini(folder: Path | None = None) -> dict[str, dict[str, str]]:
    merged: dict[str, dict[str, str]] = {}
    for p in _config_files(folder):
        if not p.is_file():
            continue
        parser = configparser.ConfigParser()
        try:
            parser.read(p, encoding="utf-8-sig")
        except Exception as exc:  # noqa: BLE001
            log.warning("读取配置 %s 失败：%s（已忽略）", p, exc)
            continue
        for sec in parser.sections():
            merged.setdefault(sec, {}).update({k: v.strip() for k, v in parser.items(sec)})
    return merged


def _opt_int(raw: dict[str, str], key: str, default: int | None = None) -> int | None:
    val = raw.get(key)
    if val is None or val == "":
        return default
    try:
        return int(val)
    except ValueError:
        log.warning("配置项 %s=%r 不是整数，使用默认值 %r", key, val, default)
        return default


def _opt_float(raw: dict[str, str], key: str, default: float) -> float:
    val = raw.get(key)
    if val is None or val == "":
        return default
    try:
        return float(val)
    except ValueError:
        log.warning("配置项 %s=%r 不是数字，使用默认值 %r", key, val, default)
        return default


def _opt_bool(raw: dict[str, str], key: str, default: bool) -> bool:
    val = raw.get(key)
    if val is None or val == "":
        return default
    low = val.lower()
    if low in ("1", "true", "yes", "on"):
        return True
    if low in ("0", "false", "no", "off"):
        return False
    return default


def load_config(folder: Path | None = None) -> AppConfig:
    """加载合并后的强类型配置（每次调用返回独立实例，无全局可变状态）。"""
    raw = _read_raw_ini(folder)
    p_sec = raw.get("paths", {})
    a_sec = raw.get("asr", {})
    s_sec = raw.get("segment", {})
    f_sec = raw.get("furigana", {})
    l_sec = raw.get("llm", {})

    model_dir_str = os.environ.get("ANIME_JP_SUB_MODEL_DIR") or p_sec.get("model_dir")
    tools_dir_str = os.environ.get("ANIME_JP_SUB_TOOLS_DIR") or p_sec.get("tools_dir")
    log_dir_str = os.environ.get("ANIME_JP_SUB_LOG_DIR") or p_sec.get("log_dir")
    font_str = os.environ.get("ANIME_JP_SUB_FONT") or p_sec.get("font")

    paths = PathsConfig(
        ffmpeg=os.environ.get("ANIME_JP_SUB_FFMPEG") or p_sec.get("ffmpeg", ""),
        ffprobe=os.environ.get("ANIME_JP_SUB_FFPROBE") or p_sec.get("ffprobe", ""),
        mkvmerge=os.environ.get("ANIME_JP_SUB_MKVMERGE") or p_sec.get("mkvmerge", ""),
        mkvpropedit=os.environ.get("ANIME_JP_SUB_MKVPROPEDIT") or p_sec.get("mkvpropedit", ""),
        model_dir=Path(model_dir_str) if model_dir_str else (project_root() or Path.cwd()) / "models",
        tools_dir=Path(tools_dir_str) if tools_dir_str else _default_tools_dir(),
        log_dir=Path(log_dir_str) if log_dir_str else None,
        font_path=Path(font_str) if font_str else None,
    )

    asr = AsrConfig(
        model_name=a_sec.get("model") or "large-v3",
        language=a_sec.get("language") or "ja",
        compute_type=a_sec.get("compute_type") or "int8",
        beam_size=_opt_int(a_sec, "beam_size", 5) or 5,
        vad_filter=_opt_bool(a_sec, "vad_filter", True),
        vad_threshold=_opt_float(a_sec, "vad_threshold", 0.45),
        vad_min_speech_ms=_opt_int(a_sec, "vad_min_speech_ms", 100) or 100,
        vad_max_speech_s=_opt_float(a_sec, "vad_max_speech_s", 10.0),
        vad_min_silence_ms=_opt_int(a_sec, "vad_min_silence_ms", 300) or 300,
        vad_speech_pad_ms=_opt_int(a_sec, "vad_speech_pad_ms", 80) or 80,
        use_dict_hotwords=_opt_bool(a_sec, "use_dict_hotwords", True),
    )

    segment = SegmentConfig(
        line_width_ratio=_opt_float(s_sec, "line_width_ratio", 0.80),
        pause_cut_s=_opt_float(s_sec, "pause_cut_s", 0.50),
        first_token_gap_s=_opt_float(s_sec, "first_token_gap_s", 0.45),
        lead_in_s=_opt_float(s_sec, "lead_in_s", 0.05),
        min_show_s=_opt_float(s_sec, "min_show_s", 0.45),
        min_gap_s=_opt_float(s_sec, "min_gap_s", 0.04),
    )

    furigana = FuriganaConfig(
        main_px=_opt_int(f_sec, "main_px", None),
        bottom_px=_opt_int(f_sec, "bottom_px", None),
        max_chars=_opt_int(f_sec, "max_chars", None),
    )

    llm_key = (
        os.environ.get("ANIME_JP_SUB_LLM_API_KEY")
        or os.environ.get("DEEPSEEK_API_KEY")
        or l_sec.get("api_key", "")
    )
    raw_enabled = l_sec.get("enabled", "").strip().lower()
    explicitly_disabled = raw_enabled in ("0", "false", "no", "off")
    llm_enabled_default = bool(llm_key)
    llm = LlmConfig(
        enabled=_opt_bool(l_sec, "enabled", llm_enabled_default),
        explicitly_disabled=explicitly_disabled,
        base_url=(os.environ.get("ANIME_JP_SUB_LLM_BASE_URL") or l_sec.get("base_url") or "https://api.deepseek.com").rstrip("/"),
        api_key=llm_key,
        model=os.environ.get("ANIME_JP_SUB_LLM_MODEL") or l_sec.get("model") or "deepseek-flash",
        batch_size=_opt_int(l_sec, "batch_size", 100) or 100,
        timeout_s=_opt_int(l_sec, "timeout_s", 90) or 90,
        temperature=_opt_float(l_sec, "temperature", 0.2),
        disable_thinking=_opt_bool(l_sec, "disable_thinking", True),
    )

    return AppConfig(paths=paths, asr=asr, segment=segment, furigana=furigana, llm=llm)


_PROVIDER_URL_HINTS: tuple[tuple[str, str], ...] = (
    ("deepseek", "api.deepseek.com"),
    ("openai", "api.openai.com"),
    ("gemini", "generativelanguage.googleapis.com"),
    ("qwen", "dashscope.aliyuncs.com"),
    ("zhipu", "open.bigmodel.cn"),
    ("kimi", "api.moonshot.cn"),
    ("ark", "ark.cn-beijing.volces.com"),
    ("siliconflow", "api.siliconflow.cn"),
    ("openrouter", "openrouter.ai"),
    ("ollama", "11434"),
)


def infer_llm_provider(base_url: str) -> str:
    low = (base_url or "").strip().lower()
    for pid, needle in _PROVIDER_URL_HINTS:
        if needle in low:
            return pid
    return "custom"


def load_llm_profiles() -> dict[str, dict[str, str]]:
    """读取各供应商独立保存的 LLM 配置段 [llm.<provider>]（兼容旧版单 [llm] 配置）。"""
    raw = _read_raw_ini(None)
    profiles: dict[str, dict[str, str]] = {}
    for sec_name, vals in raw.items():
        if not sec_name.startswith("llm."):
            continue
        pid = sec_name[4:].strip().lower()
        if not pid:
            continue
        profiles[pid] = {
            "base_url": vals.get("base_url", "").strip().rstrip("/"),
            "model": vals.get("model", "").strip(),
            "api_key": vals.get("api_key", "").strip(),
        }

    # 兼容已有单一 [llm] 段：仅回填到其对应供应商，绝不串到其他供应商
    cfg = load_config()
    if cfg.llm.api_key:
        active_pid = infer_llm_provider(cfg.llm.base_url)
        if active_pid not in profiles or not profiles[active_pid].get("api_key"):
            profiles[active_pid] = {
                "base_url": cfg.llm.base_url,
                "model": cfg.llm.model,
                "api_key": cfg.llm.api_key,
            }
    return profiles


def save_llm_preference(
    enabled: bool,
    api_key: str = "",
    base_url: str = "https://api.deepseek.com",
    model: str = "deepseek-flash",
    provider: str = "",
) -> Path | None:
    """把用户的 LLM 选择写入项目根目录的 config.ini（不覆盖其他配置段，并按供应商隔离存储）。"""
    root = project_root()
    if root is None:
        return None
    cfg_path = root / CONFIG_NAME
    parser = configparser.ConfigParser()
    if cfg_path.is_file():
        try:
            parser.read(cfg_path, encoding="utf-8-sig")
        except Exception:  # noqa: BLE001
            pass
    if not parser.has_section("llm"):
        parser.add_section("llm")
    parser.set("llm", "enabled", "true" if enabled else "false")
    clean_url = (base_url or "").strip().rstrip("/")
    clean_model = (model or "").strip()
    clean_key = (api_key or "").strip()
    if enabled and clean_key:
        parser.set("llm", "base_url", clean_url)
        parser.set("llm", "api_key", clean_key)
        parser.set("llm", "model", clean_model)
        parser.set("llm", "batch_size", "100")
        parser.set("llm", "disable_thinking", "true")

    pid = (provider or "").strip().lower() or infer_llm_provider(clean_url)
    if pid and clean_url and (clean_key or pid == "ollama"):
        sec = f"llm.{pid}"
        if not parser.has_section(sec):
            parser.add_section(sec)
        parser.set(sec, "base_url", clean_url)
        parser.set(sec, "model", clean_model)
        parser.set(sec, "api_key", clean_key)

    with cfg_path.open("w", encoding="utf-8") as f:
        parser.write(f)
    return cfg_path


def save_model_dir(chosen_dir: Path, model_name: str = "large-v3") -> Path | None:
    """把用户选择的 Whisper 模型目录写入项目根 config.ini 的 [paths] model_dir（保留其他配置段）。"""
    root = project_root()
    if root is None:
        return None
    chosen = Path(chosen_dir).expanduser().resolve()
    # 如果用户直接点了 large-v3 文件夹，写入其父目录保持配置整洁，避免拼出 large-v3/large-v3
    stored = chosen.parent if chosen.name.lower() == model_name.lower() else chosen

    cfg_path = root / CONFIG_NAME
    parser = configparser.ConfigParser()
    if cfg_path.is_file():
        try:
            parser.read(cfg_path, encoding="utf-8-sig")
        except Exception:  # noqa: BLE001
            pass
    if not parser.has_section("paths"):
        parser.add_section("paths")
    parser.set("paths", "model_dir", str(stored))
    with cfg_path.open("w", encoding="utf-8") as f:
        parser.write(f)
    return cfg_path
