"""Unit tests for WhisperService anonymous model download, progress, cancel, and CUDA->CPU fallback."""

from __future__ import annotations

import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from vtuber_clip_studio.models.settings import AppSettings
from vtuber_clip_studio.services import whisper_service
from vtuber_clip_studio.services.errors import ExternalToolError, TaskCancelledError
from vtuber_clip_studio.services.whisper_service import WhisperService


def test_resolve_model_dir_uses_token_false_and_emits_progress(monkeypatch, tmp_path: Path) -> None:
    calls: list[tuple[str, dict]] = []
    progress_events: list[tuple[int, str]] = []

    def _fake_snapshot_download(repo_id: str, **kwargs):
        calls.append((repo_id, kwargs))
        tqdm_cls = kwargs["tqdm_class"]
        bar = tqdm_cls(total=100 * 1024 * 1024, unit="B", desc="Downloading bytes")
        bar.update(50 * 1024 * 1024)
        bar.update(50 * 1024 * 1024)
        bar.close()
        return str(tmp_path)

    import huggingface_hub

    monkeypatch.setattr(huggingface_hub, "snapshot_download", _fake_snapshot_download)
    svc = WhisperService()
    resolved = svc._resolve_model_dir(
        "medium",
        progress_cb=lambda pct, msg: progress_events.append((pct, msg)),
    )
    assert resolved == str(tmp_path)
    assert len(calls) == 1
    assert calls[0][0] == "Systran/faster-whisper-medium"
    assert calls[0][1]["token"] is False
    assert any(pct == 100 and "MB" in msg for pct, msg in progress_events)


def test_resolve_model_dir_cancel_raises_cancelled(monkeypatch, tmp_path: Path) -> None:
    cancel_event = threading.Event()
    cancel_event.set()

    def _fake_snapshot_download(repo_id: str, **kwargs):
        tqdm_cls = kwargs["tqdm_class"]
        bar = tqdm_cls(total=100, unit="B", desc="Downloading bytes")
        bar.update(10)
        return str(tmp_path)

    import huggingface_hub

    monkeypatch.setattr(huggingface_hub, "snapshot_download", _fake_snapshot_download)
    svc = WhisperService()
    with pytest.raises(TaskCancelledError):
        svc._resolve_model_dir("small", cancel_event=cancel_event)


def test_transcribe_audio_downloads_once_on_cuda_fallback(monkeypatch, tmp_path: Path) -> None:
    audio = tmp_path / "sample.wav"
    audio.write_bytes(b"RIFF")

    download_calls: list[dict] = []

    def _fake_snapshot_download(repo_id: str, **kwargs):
        download_calls.append({"repo_id": repo_id, **kwargs})
        return str(tmp_path / "model_dir")

    import faster_whisper
    import huggingface_hub

    monkeypatch.setattr(huggingface_hub, "snapshot_download", _fake_snapshot_download)
    monkeypatch.setattr(
        whisper_service,
        "resolve_device_and_compute",
        lambda device, compute: ("cuda", "int8_float16"),
    )
    monkeypatch.setattr(whisper_service, "get_media_duration", lambda *a, **k: 10.0)

    loaded_devices: list[tuple[str, str, bool]] = []

    class _FakeWhisperModel:
        def __init__(self, model_dir: str, device: str, compute_type: str, local_files_only: bool = False):
            loaded_devices.append((device, compute_type, local_files_only))
            if device == "cuda":
                raise RuntimeError("cublas64_12.dll not found")

        def transcribe(self, path: str, **kwargs):
            seg = SimpleNamespace(start=0.0, end=2.0, text="Hello chat", words=[])
            info = SimpleNamespace(language="en", language_probability=0.99, duration=2.0)
            return iter([seg]), info

    monkeypatch.setattr(faster_whisper, "WhisperModel", _FakeWhisperModel)

    svc = WhisperService()
    settings = AppSettings(whisper_model_size="medium", whisper_device="auto", whisper_compute_type="auto")
    logs: list[str] = []
    tr = svc.transcribe_audio(audio, settings, log_cb=logs.append)

    assert len(download_calls) == 1
    assert download_calls[0]["token"] is False
    assert loaded_devices == [("cuda", "int8_float16", True), ("cpu", "int8", True)]
    assert len(tr.segments) == 1
    assert tr.segments[0].text == "Hello chat"
    assert any("回退到 CPU" in line for line in logs)


def test_transcribe_audio_download_error_does_not_fallback(monkeypatch, tmp_path: Path) -> None:
    audio = tmp_path / "sample.wav"
    audio.write_bytes(b"RIFF")

    download_calls = 0

    def _fail_download(repo_id: str, **kwargs):
        nonlocal download_calls
        download_calls += 1
        raise RuntimeError("network unreachable")

    import huggingface_hub

    monkeypatch.setattr(huggingface_hub, "snapshot_download", _fail_download)
    monkeypatch.setattr(
        whisper_service,
        "resolve_device_and_compute",
        lambda device, compute: ("cuda", "int8_float16"),
    )
    monkeypatch.setattr(whisper_service, "get_media_duration", lambda *a, **k: 10.0)

    svc = WhisperService()
    settings = AppSettings(whisper_model_size="medium", whisper_device="auto")
    with pytest.raises(ExternalToolError, match="下载或读取 Whisper 模型失败"):
        svc.transcribe_audio(audio, settings)
    assert download_calls == 1
