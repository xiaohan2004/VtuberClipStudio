"""Tests for recommendation windowing, mocked AI calls, deduplication, and excerpts."""

from __future__ import annotations

from vtuber_clip_studio.models.candidate import CandidateScores, ClipCandidate
from vtuber_clip_studio.models.settings import AppSettings
from vtuber_clip_studio.models.transcript import FullTranscript, TranscriptSegment
from vtuber_clip_studio.services.recommendation_service import (
    analyze_transcript_for_clips,
    build_transcript_windows,
    deduplicate_candidates,
    extract_transcript_excerpt,
)


class _FakeAIClient:
    def __init__(self, responses: list[dict]) -> None:
        self._responses = responses
        self.calls = 0

    def chat_json(self, system_prompt: str, user_prompt: str, **kwargs):
        idx = min(self.calls, len(self._responses) - 1)
        self.calls += 1
        return self._responses[idx]


def test_build_windows_with_overlap() -> None:
    segments = [
        TranscriptSegment(id=i + 1, start=i * 30.0, end=(i + 1) * 30.0, text=f"line {i}")
        for i in range(25)  # 750s total
    ]
    windows = build_transcript_windows(segments, window_sec=300.0, overlap_sec=30.0)
    assert len(windows) >= 3
    # Consecutive windows overlap by ~30s
    assert windows[0].end_sec > windows[1].start_sec
    assert windows[0].segments[0].id == 1


def test_deduplicate_candidates_merges_overlaps() -> None:
    cands = [
        ClipCandidate(
            id="a",
            title="Lower score",
            start_sec=100,
            end_sec=160,
            scores=CandidateScores(overall=7.0),
        ),
        ClipCandidate(
            id="b",
            title="Higher score",
            start_sec=110,
            end_sec=170,
            scores=CandidateScores(overall=9.2),
        ),
        ClipCandidate(
            id="c",
            title="Too short",
            start_sec=200,
            end_sec=205,
            scores=CandidateScores(overall=9.9),
        ),
        ClipCandidate(
            id="d",
            title="Distinct clip",
            start_sec=300,
            end_sec=380,
            scores=CandidateScores(overall=8.1),
        ),
    ]
    result = deduplicate_candidates(cands, video_duration=400.0)
    assert len(result) == 2
    assert result[0].id == "cand_001"
    assert result[0].title == "Higher score"
    assert result[0].start_sec == 100
    assert result[0].end_sec == 170
    assert result[1].id == "cand_002"


def test_analyze_transcript_for_clips_mocked() -> None:
    segments = [
        TranscriptSegment(id=i + 1, start=i * 60.0, end=(i + 1) * 60.0, text=f"joke number {i}")
        for i in range(10)  # 600s
    ]
    transcript = FullTranscript(duration_seconds=600.0, segments=segments)
    fake_ai = _FakeAIClient(
        [
            {
                "clips": [
                    {
                        "title": "Opening laugh",
                        "start_sec": 30,
                        "end_sec": 120,
                        "summary": "Funny intro",
                        "reason": "High energy",
                        "scores": {
                            "funniness": 9,
                            "story_completeness": 8,
                            "standalone_clarity": 9,
                            "clippability": 8,
                            "overall": 8.5,
                        },
                    }
                ]
            },
            {
                "clips": [
                    {
                        "title": "Duplicate opening laugh",
                        "start_sec": 35,
                        "end_sec": 125,
                        "summary": "Same joke",
                        "reason": "Duplicate from overlap",
                        "scores": {"overall": 7.5},
                    },
                    {
                        "title": "Ending chaos",
                        "start_sec": 420,
                        "end_sec": 510,
                        "summary": "Big reaction",
                        "reason": "Great clip ending",
                        "scores": {"overall": 9.1},
                    },
                ]
            },
        ]
    )
    settings = AppSettings(recommend_window_minutes=5, recommend_overlap_seconds=30)
    res = analyze_transcript_for_clips(transcript, settings, ai_client=fake_ai)
    assert fake_ai.calls >= 2
    assert len(res.candidates) == 2
    assert res.candidates[0].title == "Opening laugh"
    assert "joke number 1" in res.candidates[0].transcript_excerpt
    assert res.candidates[1].title == "Ending chaos"
    assert "joke number 7" in extract_transcript_excerpt(segments, 420, 510)
