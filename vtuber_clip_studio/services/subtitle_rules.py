"""Deterministic enforcement of all bilingual subtitle formatting & timing rules."""

from __future__ import annotations

import re

from vtuber_clip_studio.models.subtitle import BilingualSubtitleEntry

# Ordered from longer patterns to shorter stems.
# All patterns use word boundaries to prevent false positives (classic, assistant, pass, class...).
_PROFANITY_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bmotherfuck([a-z]*)\b", re.IGNORECASE), r"motherf*ck\1"),
    (re.compile(r"\bbullshit([a-z]*)\b", re.IGNORECASE), r"bullsh*t\1"),
    (re.compile(r"\bfuck([a-z]*)\b", re.IGNORECASE), r"f*ck\1"),
    (re.compile(r"\bshit([a-z]*)\b", re.IGNORECASE), r"sh*t\1"),
    (re.compile(r"\bbitch([a-z]*)\b", re.IGNORECASE), r"b*tch\1"),
    (re.compile(r"\basshole([a-z]*)\b", re.IGNORECASE), r"a*shole\1"),
    (re.compile(r"\bbastard([a-z]*)\b", re.IGNORECASE), r"b*stard\1"),
    (re.compile(r"\bcunt([a-z]*)\b", re.IGNORECASE), r"c*nt\1"),
    (re.compile(r"\bdickhead([a-z]*)\b", re.IGNORECASE), r"d*ckhead\1"),
    (re.compile(r"\bdick(s?)\b", re.IGNORECASE), r"d*ck\1"),
    (re.compile(r"\bgoddamn([a-z]*)\b", re.IGNORECASE), r"godd*mn\1"),
    (re.compile(r"\bdamn([a-z]*)\b", re.IGNORECASE), r"d*mn\1"),
    (re.compile(r"\bpiss(ed|ing|es)?\b", re.IGNORECASE), r"p*ss\1"),
    (re.compile(r"\bslut(s?)\b", re.IGNORECASE), r"sl*t\1"),
    (re.compile(r"\bwhore(s?)\b", re.IGNORECASE), r"wh*re\1"),
    (re.compile(r"\bwtf\b", re.IGNORECASE), r"w*f"),
]

_TRAILING_PUNCT_CHARS = set(".,!?;:。，！？；：、…~～")
_PROTECTED_ENDINGS = ("（不确定）", "(不确定)", "[不确定]", "[?]")


def _match_case(original: str, masked: str) -> str:
    """Preserve original casing (ALL CAPS, Title Case, lowercase) when masking."""
    if original.isupper():
        return masked.upper()
    if original[0].isupper():
        return masked[0].upper() + masked[1:]
    return masked


def mask_english_profanity(text: str) -> str:
    """Mask English profanity using asterisks while preserving casing and avoiding false positives."""
    if not text:
        return ""
    result = text
    for pattern, template in _PROFANITY_PATTERNS:
        def _repl(match: re.Match[str], tmpl: str = template) -> str:
            original = match.group(0)
            masked = match.expand(tmpl)
            return _match_case(original, masked)

        result = pattern.sub(_repl, result)
    return result


def strip_trailing_punctuation(text: str) -> str:
    """Strip sentence-ending punctuation from Chinese or English subtitle lines.

    Explicitly preserves uncertainty markers such as ``[?]`` and ``（不确定）``.
    """
    cleaned = (text or "").strip()
    if not cleaned:
        return ""

    # Preserve uncertainty markers even when trailing punctuation follows them
    for marker in _PROTECTED_ENDINGS:
        if cleaned.endswith(marker):
            return cleaned
        # Handle case like "hello [?]." -> "hello [?]"
        stripped_tmp = cleaned
        while stripped_tmp and (stripped_tmp[-1] in _TRAILING_PUNCT_CHARS or stripped_tmp[-1].isspace()):
            stripped_tmp = stripped_tmp[:-1]
        if stripped_tmp.endswith(marker):
            return stripped_tmp

    # Normal trailing punctuation stripping
    while cleaned and (cleaned[-1] in _TRAILING_PUNCT_CHARS or cleaned[-1].isspace()):
        cleaned = cleaned[:-1]
    return cleaned


def detect_uncertainty(en_text: str, zh_text: str) -> bool:
    """Return True if either subtitle line carries an uncertainty marker."""
    combined = f"{en_text or ''} {zh_text or ''}"
    return (
        "[?]" in combined
        or "（不确定）" in combined
        or "(不确定)" in combined
        or "[不确定]" in combined
    )


def _estimate_max_duration(en_text: str, zh_text: str) -> float:
    words = len((en_text or "").split())
    zh_len = len((zh_text or "").strip())
    effective = max(float(words), zh_len * 0.55)
    return max(2.0, min(7.5, effective * 0.65 + 1.5))


def adjust_subtitle_timings(
    entries: list[BilingualSubtitleEntry],
    *,
    max_duration: float | None = None,
) -> list[BilingualSubtitleEntry]:
    """Adjust subtitle end times to avoid flashes, lingering silence, and overlaps."""
    if not entries:
        return []

    ordered = sorted(entries, key=lambda e: (e.start, e.end))
    adjusted: list[BilingualSubtitleEntry] = []

    for i, entry in enumerate(ordered):
        start = max(0.0, float(entry.start))
        end = max(start + 0.1, float(entry.end))
        next_start = (
            max(0.0, float(ordered[i + 1].start)) if i + 1 < len(ordered) else None
        )

        # Cap excessively long lingering subtitles based on line length
        max_len = _estimate_max_duration(entry.en, entry.zh)
        if end - start > max_len:
            end = start + max_len

        # Prevent ultra-short flashes (< 1.0s) when space allows
        gap_buffer = 0.04
        if end - start < 1.0:
            target_end = start + 1.0
            if next_start is not None:
                target_end = min(target_end, next_start - gap_buffer)
            if target_end > end:
                end = target_end
        elif next_start is not None:
            # Gentle +0.25s reading tail when gap is roomy
            if next_start - end >= 0.30:
                end = min(end + 0.25, next_start - 0.05)

        if max_duration is not None and max_duration > 0:
            end = min(end, float(max_duration))

        # Strictly avoid overlapping the next subtitle
        if next_start is not None and end > next_start:
            end = max(start + 0.08, next_start - 0.02)
            if end > next_start and next_start > start:
                end = next_start

        if max_duration is not None and max_duration > 0:
            end = min(end, float(max_duration))
            if start >= end:
                start = max(0.0, end - 0.1)

        adjusted.append(
            BilingualSubtitleEntry(
                index=i + 1,
                start=round(start, 3),
                end=round(max(start + 0.05, end), 3),
                zh=entry.zh,
                en=entry.en,
                uncertain=entry.uncertain,
            )
        )

    return adjusted


def normalize_bilingual_entries(
    entries: list[BilingualSubtitleEntry],
    *,
    max_duration: float | None = None,
) -> list[BilingualSubtitleEntry]:
    """Apply all deterministic bilingual subtitle rules and timing cleanup."""
    cleaned: list[BilingualSubtitleEntry] = []
    for entry in entries:
        en = mask_english_profanity(strip_trailing_punctuation(entry.en))
        zh = strip_trailing_punctuation(entry.zh)
        if not en and not zh:
            continue
        uncertain = entry.uncertain or detect_uncertainty(en, zh)
        cleaned.append(
            BilingualSubtitleEntry(
                index=entry.index,
                start=entry.start,
                end=entry.end,
                zh=zh,
                en=en,
                uncertain=uncertain,
            )
        )
    return adjust_subtitle_timings(cleaned, max_duration=max_duration)
