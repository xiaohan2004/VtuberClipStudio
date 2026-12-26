"""Transcript data models."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from vtuber_clip_studio.models.project import utc_now_iso


@dataclass
class TranscriptSegment:
    id: int
    start: float
    end: float
    text: str
    words: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "id": int(self.id),
            "start": round(float(self.start), 3),
            "end": round(float(self.end), 3),
            "text": self.text,
        }
        if self.words:
            payload["words"] = self.words
        return payload

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TranscriptSegment":
        return cls(
            id=int(data.get("id", 0)),
            start=float(data.get("start", 0.0)),
            end=float(data.get("end", 0.0)),
            text=str(data.get("text", "")),
            words=list(data.get("words") or []),
        )


@dataclass
class FullTranscript:
    language: str = "en"
    language_probability: float = 1.0
    duration_seconds: float = 0.0
    model_size: str = "small"
    created_at: str = field(default_factory=utc_now_iso)
    segments: list[TranscriptSegment] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "language": self.language,
            "language_probability": round(float(self.language_probability), 4),
            "duration_seconds": round(float(self.duration_seconds), 3),
            "model_size": self.model_size,
            "created_at": self.created_at,
            "segments": [seg.to_dict() for seg in self.segments],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "FullTranscript":
        raw_segments = data.get("segments") or []
        return cls(
            language=str(data.get("language", "en")),
            language_probability=float(data.get("language_probability", 1.0)),
            duration_seconds=float(data.get("duration_seconds", 0.0)),
            model_size=str(data.get("model_size", "small")),
            created_at=str(data.get("created_at", utc_now_iso())),
            segments=[
                TranscriptSegment.from_dict(seg)
                for seg in raw_segments
                if isinstance(seg, dict)
            ],
        )
