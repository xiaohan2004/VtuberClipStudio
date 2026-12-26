"""Folder-based local project storage (no database)."""

from __future__ import annotations

import logging
import shutil
from pathlib import Path
from typing import Any

from vtuber_clip_studio.models.candidate import CandidatesFile
from vtuber_clip_studio.models.project import ClipRecord, ProjectData, next_clip_id
from vtuber_clip_studio.models.subtitle import ClipSubtitleState
from vtuber_clip_studio.models.transcript import FullTranscript
from vtuber_clip_studio.paths import ProjectPaths, allocate_project_folder
from vtuber_clip_studio.storage.json_store import read_json, write_json_atomic

logger = logging.getLogger(__name__)


def create_project(
    projects_dir: Path,
    metadata: dict[str, Any],
    custom_name: str = "",
) -> tuple[ProjectData, ProjectPaths]:
    """Create a new VOD project folder and initialize ``project.json``."""
    video_title = str(metadata.get("title") or "").strip()
    base_name = custom_name.strip() or video_title or str(metadata.get("video_id") or "VOD_Project")
    project_dir = allocate_project_folder(projects_dir, base_name)
    paths = ProjectPaths(project_dir)
    paths.ensure_dirs()

    project_id = project_dir.name
    display_name = custom_name.strip() or video_title or project_id
    project = ProjectData(
        project_id=project_id,
        name=display_name,
        youtube_url=str(metadata.get("webpage_url") or metadata.get("url") or "").strip(),
        video_id=str(metadata.get("video_id") or "").strip(),
        video_title=video_title,
        channel=str(metadata.get("channel") or "").strip(),
        duration_seconds=float(metadata.get("duration") or 0.0),
        thumbnail_url=str(metadata.get("thumbnail_url") or "").strip(),
    )
    save_project(project, paths)
    return project, paths


def load_project(project_dir: Path) -> tuple[ProjectData, ProjectPaths]:
    paths = ProjectPaths(project_dir)
    data = read_json(paths.project_json)
    if not isinstance(data, dict):
        raise ValueError(f"Invalid project.json in {project_dir}")
    project = ProjectData.from_dict(data)
    if not project.project_id:
        project.project_id = project_dir.name
    return project, paths


def save_project(project: ProjectData, paths: ProjectPaths) -> None:
    paths.ensure_dirs()
    project.touch()
    write_json_atomic(paths.project_json, project.to_dict())


def list_projects(projects_dir: Path) -> list[tuple[ProjectData, ProjectPaths]]:
    """Scan ``projects_dir`` for valid project folders, sorted newest ``updated_at`` first."""
    if not projects_dir.exists():
        return []
    results: list[tuple[ProjectData, ProjectPaths]] = []
    for entry in projects_dir.iterdir():
        if not entry.is_dir():
            continue
        project_json = entry / "project.json"
        if not project_json.exists():
            continue
        try:
            results.append(load_project(entry))
        except Exception as exc:
            logger.warning("Skipping invalid project folder %s: %s", entry, exc)
    results.sort(key=lambda item: item[0].updated_at, reverse=True)
    return results


def delete_project(project_dir: Path) -> None:
    """Safely remove a project directory tree."""
    resolved = project_dir.resolve()
    if resolved.exists() and (resolved / "project.json").exists():
        shutil.rmtree(resolved)
    elif resolved.exists():
        raise ValueError(f"Refusing to delete non-project directory: {resolved}")


def load_transcript(paths: ProjectPaths) -> FullTranscript | None:
    if not paths.full_transcript_json.exists():
        return None
    data = read_json(paths.full_transcript_json)
    if not isinstance(data, dict):
        return None
    return FullTranscript.from_dict(data)


def save_transcript(transcript: FullTranscript, paths: ProjectPaths) -> None:
    paths.transcript_dir.mkdir(parents=True, exist_ok=True)
    write_json_atomic(paths.full_transcript_json, transcript.to_dict())


def load_candidates(paths: ProjectPaths) -> CandidatesFile | None:
    if not paths.candidates_json.exists():
        return None
    data = read_json(paths.candidates_json)
    if not isinstance(data, dict):
        return None
    return CandidatesFile.from_dict(data)


def save_candidates(candidates: CandidatesFile, paths: ProjectPaths) -> None:
    paths.candidates_dir.mkdir(parents=True, exist_ok=True)
    write_json_atomic(paths.candidates_json, candidates.to_dict())


def load_subtitle_state(paths: ProjectPaths, clip_id: str) -> ClipSubtitleState | None:
    state_path = paths.clip_subtitle_state_json(clip_id)
    if not state_path.exists():
        return None
    data = read_json(state_path)
    if not isinstance(data, dict):
        return None
    return ClipSubtitleState.from_dict(data)


def save_subtitle_state(state: ClipSubtitleState, paths: ProjectPaths) -> None:
    paths.subtitles_dir.mkdir(parents=True, exist_ok=True)
    write_json_atomic(paths.clip_subtitle_state_json(state.clip_id), state.to_dict())


def refresh_project_stage_statuses(project: ProjectData, paths: ProjectPaths) -> None:
    """Recompute coarse project stage indicators from actual project artifacts."""
    if paths.full_transcript_json.exists() and paths.full_transcript_srt.exists():
        project.stage_status["transcription"] = "done"

    if paths.candidates_json.exists():
        cands = load_candidates(paths)
        if cands and cands.candidates:
            project.stage_status["recommendations"] = "done"

    if project.clips:
        done_clips = sum(1 for c in project.clips if c.status == "done")
        if done_clips == len(project.clips):
            project.stage_status["clips"] = "done"
        elif done_clips > 0:
            project.stage_status["clips"] = "partial"
        elif any(c.status == "failed" for c in project.clips):
            project.stage_status["clips"] = "failed"
        else:
            project.stage_status["clips"] = "pending"

        done_subs = sum(1 for c in project.clips if c.subtitle_status == "done")
        if done_subs > 0 and done_subs == done_clips and done_clips > 0:
            project.stage_status["subtitles"] = "done"
        elif done_subs > 0:
            project.stage_status["subtitles"] = "partial"
        elif any(c.subtitle_status == "failed" for c in project.clips):
            project.stage_status["subtitles"] = "failed"


def sync_confirmed_candidates_to_clips(
    project: ProjectData,
    candidates_file: CandidatesFile,
    *,
    force_update_times: bool = False,
) -> bool:
    """Ensure every confirmed candidate has a matching :class:`ClipRecord`.

    Returns ``True`` if any changes were made to ``project`` or ``candidates_file``.
    """
    changed = False
    for cand in candidates_file.candidates:
        if cand.status != "confirmed":
            continue
        existing = project.find_clip_by_candidate(cand.id)
        if existing is None:
            clip_id = cand.clip_id or next_clip_id(project)
            if project.get_clip(clip_id) is not None:
                clip_id = next_clip_id(project)
            record = ClipRecord(
                clip_id=clip_id,
                candidate_id=cand.id,
                title=cand.title,
                start_sec=cand.start_sec,
                end_sec=cand.end_sec,
                video_path=f"clips/{clip_id}.mp4",
                status="pending",
            )
            project.clips.append(record)
            cand.clip_id = clip_id
            changed = True
        else:
            if cand.clip_id != existing.clip_id:
                cand.clip_id = existing.clip_id
                changed = True
            # Keep pending clips synced; update done clips only when explicitly requested
            if existing.title != cand.title:
                existing.title = cand.title
                changed = True
            if (existing.status != "done" or force_update_times) and (
                abs(existing.start_sec - cand.start_sec) > 1e-3
                or abs(existing.end_sec - cand.end_sec) > 1e-3
            ):
                existing.start_sec = cand.start_sec
                existing.end_sec = cand.end_sec
                if existing.status == "done" and force_update_times:
                    # Mark as pending only when user explicitly changed timing from recommendations
                    existing.status = "pending"
                changed = True
    return changed
