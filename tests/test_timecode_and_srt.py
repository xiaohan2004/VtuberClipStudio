"""Tests for timecode formatting/parsing and SRT serialization."""

from __future__ import annotations

from pathlib import Path

import pytest

from vtuber_clip_studio.models.subtitle import BilingualSubtitleEntry
from vtuber_clip_studio.models.transcript import TranscriptSegment
from vtuber_clip_studio.utils.srt import (
    SrtItem,
    bilingual_entries_to_srt,
    parse_srt,
    read_srt,
    transcript_segments_to_srt,
    write_srt,
)
from vtuber_clip_studio.utils.timecode import format_hms, format_srt_time, parse_timecode


def test_format_hms() -> None:
    assert format_hms(0) == "00:00:00"
    assert format_hms(-5) == "00:00:00"
    assert format_hms(65) == "00:01:05"
    assert format_hms(3723) == "01:02:03"


def test_format_srt_time() -> None:
    assert format_srt_time(0) == "00:00:00,000"
    assert format_srt_time(12.345) == "00:00:12,345"
    assert format_srt_time(3661.007) == "01:01:01,007"


def test_parse_timecode_variants() -> None:
    assert parse_timecode("01:02:03") == pytest.approx(3723.0)
    assert parse_timecode("12:34") == pytest.approx(754.0)
    assert parse_timecode("00:01:02,500") == pytest.approx(62.5)
    assert parse_timecode("00:01:02.25") == pytest.approx(62.25)
    assert parse_timecode("45.5") == pytest.approx(45.5)


@pytest.mark.parametrize("bad", ["", "   ", "abc", "00:99:00", "-10"])
def test_parse_timecode_invalid(bad: str) -> None:
    with pytest.raises(ValueError):
        parse_timecode(bad)


def test_srt_round_trip(tmp_path: Path) -> None:
    items = [
        SrtItem(index=1, start=0.5, end=2.25, lines=["你好", "hello"]),
        SrtItem(index=2, start=3.0, end=5.5, lines=["测试", "testing"]),
    ]
    srt_path = tmp_path / "sample.srt"
    write_srt(srt_path, items)
    parsed = read_srt(srt_path)
    assert len(parsed) == 2
    assert parsed[0].lines == ["你好", "hello"]
    assert parsed[0].start == pytest.approx(0.5)
    assert parsed[0].end == pytest.approx(2.25)
    assert parsed[1].lines == ["测试", "testing"]


def test_bilingual_line_order_zh_first_en_second() -> None:
    entries = [
        BilingualSubtitleEntry(index=1, start=1.0, end=3.0, zh="那是什么", en="what is that"),
    ]
    srt = bilingual_entries_to_srt(entries)
    parsed = parse_srt(srt)
    assert len(parsed) == 1
    assert parsed[0].lines[0] == "那是什么"
    assert parsed[0].lines[1] == "what is that"


def test_transcript_segments_to_srt() -> None:
    segs = [
        TranscriptSegment(id=1, start=0.0, end=2.0, text="Hello chat"),
        TranscriptSegment(id=2, start=2.0, end=4.0, text="   "),
        TranscriptSegment(id=3, start=4.0, end=6.0, text="Let's go"),
    ]
    parsed = parse_srt(transcript_segments_to_srt(segs))
    assert [p.lines[0] for p in parsed] == ["Hello chat", "Let's go"]
