"""Project metadata and clip record data models."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

_CLIP_ID_RE = re.compile(r"^clip_(\d+)$")

DEFAULT_STAGE_STATUS = {
    "transcription": "not_started",
    "recommendations": "not_started",
    "clips": "not_started",
    "subtitles": "not_started",
}


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


@dataclass
class ClipRecord:
    clip_id: str
    title: str
    start_sec: float
    end_sec: float
    candidate_id: Optional[str] = None
    video_path: str = ""
    status: str = "pending"  # pending | downloading | done | failed
    error_message: str = ""
    raw_srt_path: str = ""
    bilingual_srt_path: str = ""
    subtitle_status: str = "not_started"  # not_started | transcribing | proofreading | translating | done | failed
    subtitle_error: str = ""

    @property
    def duration_sec(self) -> float:
        return max(0.0, float(self.end_sec) - float(self.start_sec))

    def to_dict(self) -> dict[str, Any]:
        return {
            "clip_id": self.clip_id,
            "candidate_id": self.candidate_id,
            "title": self.title,
            "start_sec": round(float(self.start_sec), 3),
            "end_sec": round(float(self.end_sec), 3),
            "video_path": self.video_path,
            "status": self.status,
            "error_message": self.error_message,
            "raw_srt_path": self.raw_srt_path,
            "bilingual_srt_path": self.bilingual_srt_path,
            "subtitle_status": self.subtitle_status,
            "subtitle_error": self.subtitle_error,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ClipRecord":
        clip_id = str(data.get("clip_id", "clip_001"))
        return cls(
            clip_id=clip_id,
            candidate_id=data.get("candidate_id"),
            title=str(data.get("title", clip_id)),
            start_sec=float(data.get("start_sec", 0.0)),
            end_sec=float(data.get("end_sec", 0.0)),
            video_path=str(data.get("video_path") or f"clips/{clip_id}.mp4"),
            status=str(data.get("status", "pending")),
            error_message=str(data.get("error_message", "")),
            raw_srt_path=str(data.get("raw_srt_path", "")),
            bilingual_srt_path=str(data.get("bilingual_srt_path", "")),
            subtitle_status=str(data.get("subtitle_status", "not_started")),
            subtitle_error=str(data.get("subtitle_error", "")),
        )


@dataclass
class ProjectData:
    project_id: str
    name: str
    youtube_url: str
    video_id: str = ""
    video_title: str = ""
    channel: str = ""
    duration_seconds: float = 0.0
    thumbnail_url: str = ""
    created_at: str = field(default_factory=utc_now_iso)
    updated_at: str = field(default_factory=utc_now_iso)
    stage_status: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_STAGE_STATUS))
    clips: list[ClipRecord] = field(default_factory=list)

    def touch(self) -> None:
        self.updated_at = utc_now_iso()

    def get_clip(self, clip_id: str) -> Optional[ClipRecord]:
        for clip in self.clips:
            if clip.clip_id == clip_id:
                return clip
        return None

    def find_clip_by_candidate(self, candidate_id: str) -> Optional[ClipRecord]:
        for clip in self.clips:
            if clip.candidate_id == candidate_id:
                return clip
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "project_id": self.project_id,
            "name": self.name,
            "youtube_url": self.youtube_url,
            "video_id": self.video_id,
            "video_title": self.video_title,
            "channel": self.channel,
            "duration_seconds": round(float(self.duration_seconds), 3),
            "thumbnail_url": self.thumbnail_url,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "stage_status": {**DEFAULT_STAGE_STATUS, **self.stage_status},
            "clips": [clip.to_dict() for clip in self.clips],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ProjectData":
        stage = dict(DEFAULT_STAGE_STATUS)
        raw_stage = data.get("stage_status")
        if isinstance(raw_stage, dict):
            stage.update({str(k): str(v) for k, v in raw_stage.items()})
        raw_clips = data.get("clips") or []
        return cls(
            project_id=str(data.get("project_id", "")),
            name=str(data.get("name", data.get("project_id", ""))),
            youtube_url=str(data.get("youtube_url", "")),
            video_id=str(data.get("video_id", "")),
            video_title=str(data.get("video_title", "")),
            channel=str(data.get("channel", "")),
            duration_seconds=float(data.get("duration_seconds", 0.0)),
            thumbnail_url=str(data.get("thumbnail_url", "")),
            created_at=str(data.get("created_at", utc_now_iso())),
            updated_at=str(data.get("updated_at", utc_now_iso())),
            stage_status=stage,
            clips=[ClipRecord.from_dict(item) for item in raw_clips if isinstance(item, dict)],
        )


def next_clip_id(project: ProjectData) -> str:
    """Return the next monotonic clip ID (e.g. ``clip_001``, ``clip_002``)."""
    max_num = 0
    for clip in project.clips:
        match = _CLIP_ID_RE.match(clip.clip_id)
        if match:
            max_num = max(max_num, int(match.group(1)))
    return f"clip_{max_num + 1:03d}"
