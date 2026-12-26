"""Timecode formatting and parsing helpers."""

from __future__ import annotations

import re

_HMS_RE = re.compile(
    r"^\s*(?:(?P<h>\d+):)?(?P<m>\d{1,2}):(?P<s>\d{1,2})(?:[.,](?P<ms>\d{1,3}))?\s*$"
)
_SECONDS_RE = re.compile(r"^\s*(?P<sec>\d+(?:[.,]\d+)?)\s*$")


def format_hms(seconds: float) -> str:
    """Format seconds as ``HH:MM:SS`` (clamping negatives to 0)."""
    total = max(0, int(round(float(seconds))))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def format_srt_time(seconds: float) -> str:
    """Format seconds as SRT timestamp ``HH:MM:SS,mmm``."""
    total_ms = max(0, int(round(float(seconds) * 1000)))
    hours, rem = divmod(total_ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, millis = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def parse_timecode(text: str) -> float:
    """Parse ``HH:MM:SS``, ``MM:SS``, ``HH:MM:SS,mmm``, ``HH:MM:SS.mmm`` or raw seconds."""
    if text is None:
        raise ValueError("时间不能为空")
    raw = str(text).strip()
    if not raw:
        raise ValueError("时间不能为空")

    m = _HMS_RE.match(raw)
    if m:
        hours = int(m.group("h")) if m.group("h") is not None else 0
        minutes = int(m.group("m"))
        secs = int(m.group("s"))
        ms_str = m.group("ms") or "0"
        ms = int(ms_str.ljust(3, "0"))
        if minutes >= 60 or secs >= 60:
            raise ValueError(f"无效的时间格式: {raw}")
        return hours * 3600.0 + minutes * 60.0 + secs + ms / 1000.0

    m_sec = _SECONDS_RE.match(raw)
    if m_sec:
        val = float(m_sec.group("sec").replace(",", "."))
        if val < 0:
            raise ValueError(f"时间不能为负数: {raw}")
        return val

    raise ValueError(f"无法解析时间格式: {raw}（示例: 00:12:34 或 12:34）")
