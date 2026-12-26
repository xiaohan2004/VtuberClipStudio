"""Clip recommendation candidate data models."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

from vtuber_clip_studio.models.project import utc_now_iso


def _clamp_score(value: Any) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return 0.0
    return round(max(0.0, min(10.0, num)), 1)


@dataclass
class CandidateScores:
    funniness: float = 0.0
    story_completeness: float = 0.0
    standalone_clarity: float = 0.0
    clippability: float = 0.0
    overall: float = 0.0

    def to_dict(self) -> dict[str, float]:
        return {
            "funniness": _clamp_score(self.funniness),
            "story_completeness": _clamp_score(self.story_completeness),
            "standalone_clarity": _clamp_score(self.standalone_clarity),
            "clippability": _clamp_score(self.clippability),
            "overall": _clamp_score(self.overall),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "CandidateScores":
        if not isinstance(data, dict):
            return cls()
        funniness = _clamp_score(data.get("funniness", 0.0))
        story = _clamp_score(data.get("story_completeness", 0.0))
        clarity = _clamp_score(data.get("standalone_clarity", 0.0))
        clippable = _clamp_score(data.get("clippability", 0.0))
        raw_overall = data.get("overall")
        if raw_overall is None:
            overall = round((funniness + story + clarity + clippable) / 4.0, 1)
        else:
            overall = _clamp_score(raw_overall)
        return cls(
            funniness=funniness,
            story_completeness=story,
            standalone_clarity=clarity,
            clippability=clippable,
            overall=overall,
        )


@dataclass
class ClipCandidate:
    id: str
    title: str
    start_sec: float
    end_sec: float
    summary: str = ""
    reason: str = ""
    scores: CandidateScores = field(default_factory=CandidateScores)
    transcript_excerpt: str = ""
    status: str = "pending"  # pending | confirmed | ignored
    clip_id: Optional[str] = None

    @property
    def duration_sec(self) -> float:
        return max(0.0, float(self.end_sec) - float(self.start_sec))

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "start_sec": round(float(self.start_sec), 3),
            "end_sec": round(float(self.end_sec), 3),
            "summary": self.summary,
            "reason": self.reason,
            "scores": self.scores.to_dict(),
            "transcript_excerpt": self.transcript_excerpt,
            "status": self.status,
            "clip_id": self.clip_id,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ClipCandidate":
        status = str(data.get("status", "pending"))
        if status not in {"pending", "confirmed", "ignored"}:
            status = "pending"
        return cls(
            id=str(data.get("id", "cand_001")),
            title=str(data.get("title", "未命名片段")),
            start_sec=float(data.get("start_sec", 0.0)),
            end_sec=float(data.get("end_sec", 0.0)),
            summary=str(data.get("summary", "")),
            reason=str(data.get("reason", "")),
            scores=CandidateScores.from_dict(data.get("scores")),
            transcript_excerpt=str(data.get("transcript_excerpt", "")),
            status=status,
            clip_id=data.get("clip_id"),
        )


@dataclass
class CandidatesFile:
    created_at: str = field(default_factory=utc_now_iso)
    window_minutes: int = 5
    overlap_seconds: int = 30
    model: str = ""
    candidates: list[ClipCandidate] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "created_at": self.created_at,
            "window_minutes": int(self.window_minutes),
            "overlap_seconds": int(self.overlap_seconds),
            "model": self.model,
            "candidates": [cand.to_dict() for cand in self.candidates],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CandidatesFile":
        raw_cands = data.get("candidates") or []
        return cls(
            created_at=str(data.get("created_at", utc_now_iso())),
            window_minutes=int(data.get("window_minutes", 5)),
            overlap_seconds=int(data.get("overlap_seconds", 30)),
            model=str(data.get("model", "")),
            candidates=[
                ClipCandidate.from_dict(item)
                for item in raw_cands
                if isinstance(item, dict)
            ],
        )
