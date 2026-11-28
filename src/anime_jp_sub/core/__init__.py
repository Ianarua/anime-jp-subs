# -*- coding: utf-8 -*-
"""核心底座：数据模型、配置与日志。"""

from .config import (
    AppConfig,
    AsrConfig,
    FuriganaConfig,
    LlmConfig,
    PathsConfig,
    SegmentConfig,
    load_config,
    project_root,
    save_llm_preference,
)
from .logging_setup import (
    close_logging,
    configure_logging,
    remember_project_path,
    resolve_log_file,
    setup_console,
)
from .models import (
    EpisodeResult,
    MediaInfo,
    RubySpan,
    SubtitleLine,
    TrackInfo,
    TranscriptSegment,
    Word,
)

__all__ = [
    "AppConfig",
    "AsrConfig",
    "EpisodeResult",
    "FuriganaConfig",
    "LlmConfig",
    "MediaInfo",
    "PathsConfig",
    "RubySpan",
    "SegmentConfig",
    "SubtitleLine",
    "TrackInfo",
    "TranscriptSegment",
    "Word",
    "close_logging",
    "configure_logging",
    "load_config",
    "project_root",
    "remember_project_path",
    "resolve_log_file",
    "save_llm_preference",
    "setup_console",
]
