"""Tests for deterministic subtitle formatting and timing rules."""

from __future__ import annotations

import pytest

from vtuber_clip_studio.models.subtitle import BilingualSubtitleEntry
from vtuber_clip_studio.services.subtitle_rules import (
    adjust_subtitle_timings,
    detect_uncertainty,
    mask_english_profanity,
    normalize_bilingual_entries,
    strip_trailing_punctuation,
)


def test_mask_english_profanity_and_no_false_positives() -> None:
    assert mask_english_profanity("what the fuck") == "what the f*ck"
    assert mask_english_profanity("Fucking shit!") == "F*cking sh*t!"
    assert mask_english_profanity("OH SHIT THAT BITCH") == "OH SH*T THAT B*TCH"
    assert mask_english_profanity("bullshit asshole damn") == "bullsh*t a*shole d*mn"
    # Idempotent on already masked words
    assert mask_english_profanity("what the f*ck and sh*t") == "what the f*ck and sh*t"
    # No false positives on benign words
    benign = "That classic assistant can pass the class with a great title and cocktail"
    assert mask_english_profanity(benign) == benign


def test_strip_trailing_punctuation_preserves_uncertainty() -> None:
    assert strip_trailing_punctuation("hello world.") == "hello world"
    assert strip_trailing_punctuation("你好世界！") == "你好世界"
    assert strip_trailing_punctuation("wait...  ") == "wait"
    assert strip_trailing_punctuation("maybe something [?]") == "maybe something [?]"
    assert strip_trailing_punctuation("maybe something [?].") == "maybe something [?]"
    assert strip_trailing_punctuation("可能是某件事（不确定）") == "可能是某件事（不确定）"
    assert strip_trailing_punctuation("可能是某件事（不确定）。") == "可能是某件事（不确定）"


def test_detect_uncertainty() -> None:
    assert detect_uncertainty("he said [?] yesterday", "他说了什么") is True
    assert detect_uncertainty("he said something", "他说了（不确定）") is True
    assert detect_uncertainty("clear line", "清晰翻译") is False


def test_adjust_subtitle_timings_non_overlap_and_bounds() -> None:
    entries = [
        BilingualSubtitleEntry(index=1, start=0.5, end=0.7, zh="短", en="hi"),
        BilingualSubtitleEntry(index=2, start=1.2, end=3.5, zh="重叠", en="overlap test"),
        BilingualSubtitleEntry(index=3, start=2.8, end=15.0, zh="很长静止", en="stay too long"),
    ]
    adjusted = adjust_subtitle_timings(entries, max_duration=10.0)
    assert len(adjusted) == 3
    # First entry extended gently from 0.2s flash toward 1.0s without hitting next_start
    assert adjusted[0].end > 0.7
    assert adjusted[0].end <= adjusted[1].start
    # Second entry trimmed to not overlap third
    assert adjusted[1].end <= adjusted[2].start
    # Third entry capped by max_duration and reading length
    assert adjusted[2].end < 10.0


def test_normalize_bilingual_entries_combined() -> None:
    raw = [
        BilingualSubtitleEntry(
            index=10,
            start=0.0,
            end=2.0,
            zh="那到底是什么（不确定）。",
            en="what the fuck was [?]!",
        ),
    ]
    out = normalize_bilingual_entries(raw)
    assert len(out) == 1
    assert out[0].index == 1
    assert out[0].en == "what the f*ck was [?]"
    assert out[0].zh == "那到底是什么（不确定）"
    assert out[0].uncertain is True
    assert out[0].start == pytest.approx(0.0)
