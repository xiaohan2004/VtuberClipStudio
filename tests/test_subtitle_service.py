"""Integration tests for clip subtitle generation pipeline (mocked Whisper & AI)."""

from __future__ import annotations

from pathlib import Path

from vtuber_clip_studio.models.settings import AppSettings
from vtuber_clip_studio.models.transcript import FullTranscript, TranscriptSegment
from vtuber_clip_studio.services import subtitle_service
from vtuber_clip_studio.utils.srt import parse_srt


class _FakeWhisperService:
    def __init__(self) -> None:
        self.calls = 0

    def transcribe_audio(self, audio_path: Path, settings: AppSettings, **kwargs) -> FullTranscript:
        self.calls += 1
        return FullTranscript(
            duration_seconds=8.0,
            model_size="small",
            segments=[
                TranscriptSegment(id=1, start=0.2, end=2.0, text="What the fuck was that?"),
                TranscriptSegment(id=2, start=2.5, end=4.8, text="I think it was mumbling."),
            ],
        )


class _FakeAIClient:
    def __init__(self) -> None:
        self.calls = 0

    def chat_json(self, system_prompt: str, user_prompt: str, **kwargs):
        self.calls += 1
        if "翻译" in system_prompt:
            return {
                "translations": [
                    {"id": 1, "zh": "那到底是什么。"},
                    {"id": 2, "zh": "我觉得那是（不确定）。"},
                ]
            }
        return {
            "segments": [
                {"start": 0.2, "end": 2.0, "en": "What the fuck was that?"},
                {"start": 2.5, "end": 4.8, "en": "I think it was [?]!"},
            ]
        }


def test_subtitle_pipeline_and_skip_whisper_rerun(tmp_path: Path, monkeypatch) -> None:
    clip_mp4 = tmp_path / "clip_001.mp4"
    clip_mp4.write_bytes(b"fake-mp4")
    raw_srt = tmp_path / "clip_001_raw.srt"
    bilingual_srt = tmp_path / "clip_001_bilingual.srt"
    state_json = tmp_path / "clip_001_subtitles.json"

    def _fake_extract(inp: Path, out_wav: Path, ff: str = "") -> Path:
        out_wav.write_bytes(b"RIFF")
        return out_wav

    monkeypatch.setattr(subtitle_service, "extract_wav_16k", _fake_extract)
    monkeypatch.setattr(subtitle_service, "get_media_duration", lambda *a, **k: 8.0)

    whisper = _FakeWhisperService()
    ai = _FakeAIClient()
    settings = AppSettings(whisper_model_size="small", api_model="gpt-4o-mini")

    state = subtitle_service.generate_clip_subtitles(
        "clip_001",
        clip_mp4,
        raw_srt,
        bilingual_srt,
        state_json,
        settings,
        whisper_service=whisper,  # type: ignore[arg-type]
        ai_client=ai,  # type: ignore[arg-type]
        skip_whisper_if_exists=False,
    )

    assert whisper.calls == 1
    assert ai.calls == 2
    assert raw_srt.exists()
    assert bilingual_srt.exists()
    assert state_json.exists()
    assert len(state.entries) == 2

    parsed_bi = parse_srt(bilingual_srt.read_text(encoding="utf-8"))
    assert len(parsed_bi) == 2
    # Line 1 Chinese (no trailing punctuation), Line 2 English (profanity masked, no trailing punct)
    assert parsed_bi[0].lines == ["那到底是什么", "What the f*ck was that"]
    assert parsed_bi[1].lines == ["我觉得那是（不确定）", "I think it was [?]"]
    assert state.entries[1].uncertain is True

    # Rerun skipping Whisper
    ai2 = _FakeAIClient()
    subtitle_service.generate_clip_subtitles(
        "clip_001",
        clip_mp4,
        raw_srt,
        bilingual_srt,
        state_json,
        settings,
        whisper_service=whisper,  # type: ignore[arg-type]
        ai_client=ai2,  # type: ignore[arg-type]
        skip_whisper_if_exists=True,
    )
    assert whisper.calls == 1  # not called again
    assert ai2.calls == 2
