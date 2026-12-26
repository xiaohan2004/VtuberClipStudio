"""Headless PySide6 smoke tests covering MainWindow, dialogs, and all 4 tabs."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from vtuber_clip_studio.models.candidate import CandidateScores, CandidatesFile, ClipCandidate
from vtuber_clip_studio.models.settings import AppSettings
from vtuber_clip_studio.models.subtitle import BilingualSubtitleEntry, ClipSubtitleState
from vtuber_clip_studio.models.transcript import FullTranscript, TranscriptSegment
from vtuber_clip_studio.storage.project_store import (
    create_project,
    save_candidates,
    save_project,
    save_subtitle_state,
    save_transcript,
)
from vtuber_clip_studio.ui.dialogs.settings_dialog import SettingsDialog
from vtuber_clip_studio.ui.main_window import MainWindow
from vtuber_clip_studio.utils.srt import (
    bilingual_entries_to_srt,
    transcript_segments_to_srt,
    write_text_atomic,
)


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def test_main_window_and_full_workflow_ui_smoke(qapp, tmp_path: Path) -> None:
    settings = AppSettings(projects_dir=str(tmp_path), api_model="gpt-4o-mini")
    project, paths = create_project(
        tmp_path,
        {
            "video_id": "demo001",
            "title": "Kuro Demo Stream",
            "channel": "Kuro",
            "duration": 3600,
            "webpage_url": "https://www.youtube.com/watch?v=demo001",
        },
        custom_name="Kuro_VOD",
    )

    # Populate transcript
    tr = FullTranscript(
        duration_seconds=3600,
        model_size="small",
        segments=[
            TranscriptSegment(id=1, start=10, end=15, text="Hello everyone welcome"),
            TranscriptSegment(id=2, start=20, end=28, text="Oh no that was hilarious"),
        ],
    )
    save_transcript(tr, paths)
    write_text_atomic(paths.full_transcript_srt, transcript_segments_to_srt(tr.segments))

    # Populate candidates
    cands = CandidatesFile(
        candidates=[
            ClipCandidate(
                id="cand_001",
                title="搞笑开场",
                start_sec=10,
                end_sec=45,
                summary="开场搞笑互动",
                reason="节奏紧凑",
                scores=CandidateScores(funniness=9, story_completeness=8, standalone_clarity=9, clippability=9, overall=8.8),
                transcript_excerpt="[00:00:10] Hello everyone welcome",
                status="pending",
            )
        ]
    )
    save_candidates(cands, paths)

    # Instantiate window and open project
    window = MainWindow(settings=settings)
    assert window.manager_view.table.rowCount() == 1

    window.open_project(project, paths)
    ws = window.workspace_view
    assert window.stack.currentIndex() == 1
    assert ws.transcription_tab.table.rowCount() == 2
    assert ws.recommendations_tab.table.rowCount() == 1

    # Confirm candidate -> should sync clip_001 into Tab 3
    ws.recommendations_tab.table.selectRow(0)
    ws.recommendations_tab._set_current_status("confirmed")
    assert len(project.clips) == 1
    assert project.clips[0].clip_id == "clip_001"
    assert ws.clip_processing_tab.table.rowCount() == 1

    # Create fake clip mp4 + subtitles -> verify Tab 4 preview loads bilingual lines
    mp4 = paths.clip_mp4("clip_001")
    mp4.write_bytes(b"fake")
    project.clips[0].status = "done"
    project.clips[0].subtitle_status = "done"
    save_project(project, paths)

    entries = [
        BilingualSubtitleEntry(index=1, start=0.0, end=2.0, zh="你好大家", en="hello everyone", uncertain=False),
        BilingualSubtitleEntry(index=2, start=2.5, end=4.5, zh="这是（不确定）", en="this is [?]", uncertain=True),
    ]
    sub_state = ClipSubtitleState(clip_id="clip_001", whisper_model="small", ai_model="gpt-4o-mini", entries=entries)
    save_subtitle_state(sub_state, paths)
    write_text_atomic(paths.clip_raw_srt("clip_001"), transcript_segments_to_srt(tr.segments))
    write_text_atomic(paths.clip_bilingual_srt("clip_001"), bilingual_entries_to_srt(entries))

    ws.subtitle_export_tab.refresh_clips()
    assert ws.subtitle_export_tab.clips_table.rowCount() == 1
    assert ws.subtitle_export_tab.sub_table.rowCount() == 2
    assert "你好大家" in ws.subtitle_export_tab.bilingual_srt_edit.toPlainText()

    # Settings dialog instantiates cleanly
    dlg = SettingsDialog(settings, parent=window)
    assert dlg.model_edit.text() == "gpt-4o-mini"
    dlg.reject()

    # Switch back and close cleanly
    window.show_project_manager()
    assert window.stack.currentIndex() == 0
    window.close()
    qapp.processEvents()
