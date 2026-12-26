"""Application and per-project filesystem path helpers."""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from pathlib import Path

_ILLEGAL_WIN_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WHITESPACE_RUN = re.compile(r"[\s_]+")
_RESERVED_WIN_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def get_app_root() -> Path:
    """Return the root directory of the application or frozen executable."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def get_config_dir(app_root: Path | None = None) -> Path:
    root = app_root or get_app_root()
    return root / "config"


def get_settings_path(app_root: Path | None = None) -> Path:
    return get_config_dir(app_root) / "settings.json"


def get_projects_dir(app_root: Path | None = None, custom_dir: str = "projects") -> Path:
    root = app_root or get_app_root()
    candidate = Path(custom_dir.strip()) if custom_dir and custom_dir.strip() else Path("projects")
    if candidate.is_absolute():
        return candidate
    return (root / candidate).resolve()


def sanitize_folder_name(name: str, max_len: int = 60) -> str:
    """Sanitize a string for safe use as a Windows folder name."""
    cleaned = _ILLEGAL_WIN_CHARS.sub("_", (name or "").strip())
    cleaned = _WHITESPACE_RUN.sub("_", cleaned)
    cleaned = cleaned.strip(" ._")
    if max_len > 0 and len(cleaned) > max_len:
        cleaned = cleaned[:max_len].strip(" ._")
    if not cleaned or cleaned.upper() in _RESERVED_WIN_NAMES:
        return "VOD_Project"
    return cleaned


def allocate_project_folder(projects_dir: Path, base_name: str) -> Path:
    """Allocate a unique project folder name such as ``Base_001``, ``Base_002``."""
    projects_dir.mkdir(parents=True, exist_ok=True)
    safe_base = sanitize_folder_name(base_name, max_len=52)
    index = 1
    while True:
        candidate = projects_dir / f"{safe_base}_{index:03d}"
        if not candidate.exists():
            return candidate
        index += 1


@dataclass(frozen=True)
class ProjectPaths:
    """Resolved paths inside a single VOD project directory."""

    project_dir: Path

    @property
    def project_json(self) -> Path:
        return self.project_dir / "project.json"

    @property
    def source_dir(self) -> Path:
        return self.project_dir / "source"

    @property
    def audio_m4a(self) -> Path:
        return self.source_dir / "audio.m4a"

    @property
    def video_mp4(self) -> Path:
        return self.source_dir / "video.mp4"

    @property
    def transcript_dir(self) -> Path:
        return self.project_dir / "transcript"

    @property
    def full_transcript_json(self) -> Path:
        return self.transcript_dir / "full_transcript.json"

    @property
    def full_transcript_srt(self) -> Path:
        return self.transcript_dir / "full_transcript.srt"

    @property
    def candidates_dir(self) -> Path:
        return self.project_dir / "candidates"

    @property
    def candidates_json(self) -> Path:
        return self.candidates_dir / "candidates.json"

    @property
    def clips_dir(self) -> Path:
        return self.project_dir / "clips"

    @property
    def subtitles_dir(self) -> Path:
        return self.project_dir / "subtitles"

    def clip_mp4(self, clip_id: str) -> Path:
        return self.clips_dir / f"{clip_id}.mp4"

    def clip_raw_srt(self, clip_id: str) -> Path:
        return self.subtitles_dir / f"{clip_id}_raw.srt"

    def clip_bilingual_srt(self, clip_id: str) -> Path:
        return self.subtitles_dir / f"{clip_id}_bilingual.srt"

    def clip_subtitle_state_json(self, clip_id: str) -> Path:
        return self.subtitles_dir / f"{clip_id}_subtitles.json"

    def ensure_dirs(self) -> None:
        for directory in (
            self.project_dir,
            self.source_dir,
            self.transcript_dir,
            self.candidates_dir,
            self.clips_dir,
            self.subtitles_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)
