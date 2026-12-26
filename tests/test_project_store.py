"""Tests for folder-based local project storage and candidate-to-clip syncing."""

from __future__ import annotations

from pathlib import Path

from vtuber_clip_studio.models.candidate import CandidateScores, CandidatesFile, ClipCandidate
from vtuber_clip_studio.models.project import next_clip_id
from vtuber_clip_studio.paths import sanitize_folder_name
from vtuber_clip_studio.storage.project_store import (
    create_project,
    delete_project,
    list_projects,
    load_project,
    save_project,
    sync_confirmed_candidates_to_clips,
)


def test_sanitize_folder_name() -> None:
    assert sanitize_folder_name('Kuro: Best / Moments? *2026*') == "Kuro_Best_Moments_2026"
    assert sanitize_folder_name("   ") == "VOD_Project"
    assert sanitize_folder_name("CON") == "VOD_Project"


def test_create_list_load_delete_project(tmp_path: Path) -> None:
    meta = {
        "video_id": "abc123",
        "title": "Kuro VOD: Chaos Stream!",
        "channel": "Kuro",
        "duration": 7200,
        "webpage_url": "https://www.youtube.com/watch?v=abc123",
    }
    proj1, paths1 = create_project(tmp_path, meta, custom_name="Kuro VOD")
    proj2, paths2 = create_project(tmp_path, meta, custom_name="Kuro VOD")

    assert paths1.project_dir.name == "Kuro_VOD_001"
    assert paths2.project_dir.name == "Kuro_VOD_002"

    for subdir in ("source", "transcript", "candidates", "clips", "subtitles"):
        assert (paths1.project_dir / subdir).is_dir()
    assert paths1.project_json.exists()

    loaded, _ = load_project(paths1.project_dir)
    assert loaded.project_id == proj1.project_id
    assert loaded.video_title == "Kuro VOD: Chaos Stream!"

    listed = list_projects(tmp_path)
    assert len(listed) == 2

    delete_project(paths2.project_dir)
    assert not paths2.project_dir.exists()
    assert len(list_projects(tmp_path)) == 1


def test_sync_confirmed_candidates_and_stable_clip_ids(tmp_path: Path) -> None:
    meta = {"video_id": "vid", "title": "Test", "duration": 600, "webpage_url": "https://youtu.be/vid"}
    project, paths = create_project(tmp_path, meta)

    cands = CandidatesFile(
        candidates=[
            ClipCandidate(
                id="cand_001",
                title="First Funny",
                start_sec=10,
                end_sec=60,
                scores=CandidateScores(overall=9.0),
                status="confirmed",
            ),
            ClipCandidate(
                id="cand_002",
                title="Ignored Clip",
                start_sec=80,
                end_sec=120,
                status="ignored",
            ),
            ClipCandidate(
                id="cand_003",
                title="Second Funny",
                start_sec=150,
                end_sec=210,
                status="confirmed",
            ),
        ]
    )

    changed = sync_confirmed_candidates_to_clips(project, cands)
    assert changed is True
    assert [c.clip_id for c in project.clips] == ["clip_001", "clip_002"]
    assert cands.candidates[0].clip_id == "clip_001"
    assert cands.candidates[2].clip_id == "clip_002"
    assert next_clip_id(project) == "clip_003"

    # Idempotent re-sync
    assert sync_confirmed_candidates_to_clips(project, cands) is False

    # Updating candidate time propagates when force_update_times=True
    project.clips[0].status = "done"
    cands.candidates[0].end_sec = 75
    assert sync_confirmed_candidates_to_clips(project, cands, force_update_times=True) is True
    assert project.clips[0].end_sec == 75
    assert project.clips[0].status == "pending"

    save_project(project, paths)
    reloaded, _ = load_project(paths.project_dir)
    assert len(reloaded.clips) == 2
