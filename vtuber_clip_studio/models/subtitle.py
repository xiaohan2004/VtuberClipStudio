"""Bilingual subtitle entry and state data models."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from vtuber_clip_studio.models.project import utc_now_iso
from vtuber_clip_studio.models.transcript import TranscriptSegment


@dataclass
class BilingualSubtitleEntry:
    index: int
    start: float
    end: float
    zh: str
    en: str
    uncertain: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": int(self.index),
            "start": round(float(self.start), 3),
            "end": round(float(self.end), 3),
            "zh": self.zh,
            "en": self.en,
            "uncertain": bool(self.uncertain),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "BilingualSubtitleEntry":
        return cls(
            index=int(data.get("index", 1)),
            start=float(data.get("start", 0.0)),
            end=float(data.get("end", 0.0)),
            zh=str(data.get("zh", "")),
            en=str(data.get("en", "")),
            uncertain=bool(data.get("uncertain", False)),
        )


@dataclass
class ClipSubtitleState:
    clip_id: str
    created_at: str = field(default_factory=utc_now_iso)
    updated_at: str = field(default_factory=utc_now_iso)
    whisper_model: str = ""
    ai_model: str = ""
    raw_segments: list[TranscriptSegment] = field(default_factory=list)
    entries: list[BilingualSubtitleEntry] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "clip_id": self.clip_id,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "whisper_model": self.whisper_model,
            "ai_model": self.ai_model,
            "raw_segments": [seg.to_dict() for seg in self.raw_segments],
            "entries": [entry.to_dict() for entry in self.entries],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ClipSubtitleState":
        return cls(
            clip_id=str(data.get("clip_id", "")),
            created_at=str(data.get("created_at", utc_now_iso())),
            updated_at=str(data.get("updated_at", utc_now_iso())),
            whisper_model=str(data.get("whisper_model", "")),
            ai_model=str(data.get("ai_model", "")),
            raw_segments=[
                TranscriptSegment.from_dict(s)
                for s in (data.get("raw_segments") or [])
                if isinstance(s, dict)
            ],
            entries=[
                BilingualSubtitleEntry.from_dict(e)
                for e in (data.get("entries") or [])
                if isinstance(e, dict)
            ],
        )
