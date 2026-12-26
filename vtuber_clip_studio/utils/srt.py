"""SRT subtitle reading, parsing, formatting, and atomic writing."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Protocol

from vtuber_clip_studio.utils.timecode import format_srt_time, parse_timecode

_TIMING_LINE_RE = re.compile(
    r"^\s*(\d{1,2}:\d{2}:\d{2}[.,]\d{1,3})\s*-->\s*(\d{1,2}:\d{2}:\d{2}[.,]\d{1,3})"
)


class _SegmentLike(Protocol):
    start: float
    end: float
    text: str


class _BilingualLike(Protocol):
    start: float
    end: float
    zh: str
    en: str


@dataclass
class SrtItem:
    index: int
    start: float
    end: float
    lines: list[str]


def format_srt(items: Iterable[SrtItem]) -> str:
    """Format SRT items into standard UTF-8 SRT content."""
    blocks: list[str] = []
    for idx, item in enumerate(items, start=1):
        start_ts = format_srt_time(item.start)
        end_ts = format_srt_time(max(item.start + 0.01, item.end))
        text_body = "\n".join(line.strip() for line in item.lines if line is not None)
        blocks.append(f"{idx}\n{start_ts} --> {end_ts}\n{text_body}")
    return ("\n\n".join(blocks) + "\n") if blocks else ""


def parse_srt(text: str) -> list[SrtItem]:
    """Parse SRT text into a list of :class:`SrtItem`."""
    cleaned = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    raw_blocks = re.split(r"\n{2,}", cleaned.strip())
    items: list[SrtItem] = []

    for block in raw_blocks:
        lines = block.split("\n")
        if len(lines) < 2:
            continue
        timing_idx = -1
        match = None
        for i, line in enumerate(lines[:2]):
            m = _TIMING_LINE_RE.match(line)
            if m:
                timing_idx = i
                match = m
                break
        if match is None or timing_idx == -1:
            continue
        try:
            start = parse_timecode(match.group(1))
            end = parse_timecode(match.group(2))
        except ValueError:
            continue
        index = len(items) + 1
        if timing_idx == 1 and lines[0].strip().isdigit():
            index = int(lines[0].strip())
        body = [line for line in lines[timing_idx + 1 :]]
        items.append(SrtItem(index=index, start=start, end=end, lines=body))
    return items


def read_srt(path: Path) -> list[SrtItem]:
    return parse_srt(path.read_text(encoding="utf-8"))


def write_srt(path: Path, items: Iterable[SrtItem]) -> None:
    """Atomically write an SRT file as UTF-8."""
    path.parent.mkdir(parents=True, exist_ok=True)
    content = format_srt(items)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(content, encoding="utf-8", newline="\n")
    os.replace(tmp_path, path)


def write_text_atomic(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(content, encoding="utf-8", newline="\n")
    os.replace(tmp_path, path)


def transcript_segments_to_srt(segments: Iterable[_SegmentLike]) -> str:
    items = [
        SrtItem(index=i, start=seg.start, end=seg.end, lines=[seg.text.strip()])
        for i, seg in enumerate(segments, start=1)
        if seg.text and seg.text.strip()
    ]
    return format_srt(items)


def bilingual_entries_to_srt(entries: Iterable[_BilingualLike]) -> str:
    """Convert bilingual entries to SRT with strictly Line 1 = Chinese, Line 2 = English."""
    items = [
        SrtItem(
            index=i,
            start=entry.start,
            end=entry.end,
            lines=[entry.zh.strip(), entry.en.strip()],
        )
        for i, entry in enumerate(entries, start=1)
    ]
    return format_srt(items)
