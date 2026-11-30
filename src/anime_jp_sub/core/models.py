# -*- coding: utf-8 -*-
"""核心数据模型（纯 dataclass，无外部副作用）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path


@dataclass(slots=True)
class Word:
    start: float
    end: float
    text: str


@dataclass(slots=True)
class TranscriptSegment:
    start: float
    end: float
    text: str
    words: list[Word] = field(default_factory=list)


@dataclass(slots=True)
class SubtitleLine:
    start: float
    end: float
    text: str

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)


@dataclass(slots=True)
class RubySpan:
    start: int
    length: int
    reading: str


@dataclass(slots=True)
class TrackInfo:
    stream_index: int
    codec_type: str          # "video" | "audio" | "subtitle" | "attachment"
    codec_name: str = ""
    language: str = ""
    title: str = ""
    filename: str = ""
    width: int = 0
    height: int = 0
    mkv_id: int | None = None


@dataclass(slots=True)
class MediaInfo:
    path: Path
    videos: list[TrackInfo] = field(default_factory=list)
    audios: list[TrackInfo] = field(default_factory=list)
    subtitles: list[TrackInfo] = field(default_factory=list)
    attachments: list[TrackInfo] = field(default_factory=list)

    @property
    def resolution(self) -> tuple[int, int]:
        if self.videos and self.videos[0].width and self.videos[0].height:
            return self.videos[0].width, self.videos[0].height
        return 1920, 1080


@dataclass(slots=True)
class EpisodeResult:
    name: str
    ok: bool
    elapsed_s: float = 0.0
    line_count: int = 0
    error: str = ""


class JobCancelledError(Exception):
    """用户主动中途取消当前处理任务时抛出。"""
