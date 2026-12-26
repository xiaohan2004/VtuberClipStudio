"""Unit tests for youtube_service proxy resolution, FFmpeg progress parsing, and direct clip cutting."""

from __future__ import annotations

import io
import threading
import time
from pathlib import Path

import pytest

from vtuber_clip_studio.models.settings import AppSettings
from vtuber_clip_studio.services import youtube_service
from vtuber_clip_studio.services.errors import TaskCancelledError
from vtuber_clip_studio.services.youtube_service import (
    _YdlLogBridge,
    _base_ydl_opts,
    _client_option_variants,
    _detect_js_runtimes,
    _resolve_effective_proxy,
    download_clip_section,
    extract_clip_stream_info,
    get_yt_dlp_diagnostics,
    parse_ffmpeg_progress_seconds,
)


def test_detect_js_runtimes_and_base_ydl_opts() -> None:
    runtimes = _detect_js_runtimes()
    assert isinstance(runtimes, dict) and runtimes
    assert "deno" in runtimes
    # Bundled deno inside .venv\Scripts must be picked up first
    assert ".venv" in runtimes["deno"]["path"].lower()
    opts = _base_ydl_opts(AppSettings())
    assert "deno" in opts["js_runtimes"]
    assert opts["remote_components"] == ["ejs:github"]
    assert opts["color"] == {"stdout": "no_color", "stderr": "no_color"}


def test_client_option_variants_prefers_js_free_clients() -> None:
    pub_variants = _client_option_variants(AppSettings(yt_dlp_cookies_browser=""))
    assert pub_variants[0][1]["extractor_args"]["youtube"]["player_client"] == ["android_vr", "ios"]
    assert pub_variants[1][1] == {}

    cookie_variants = _client_option_variants(AppSettings(yt_dlp_cookies_browser="chrome"))
    assert cookie_variants[0][1] == {}
    assert cookie_variants[1][1]["extractor_args"]["youtube"]["player_client"] == ["android_vr", "ios"]
    assert cookie_variants[1][1]["cookiesfrombrowser"] is None


def test_extract_clip_stream_info_falls_back_between_variants(monkeypatch) -> None:
    import yt_dlp

    attempts: list[dict] = []

    class _FakeYDL:
        def __init__(self, opts: dict) -> None:
            self._opts = opts
            attempts.append(opts)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def extract_info(self, url: str, download: bool = False):
            if len(attempts) == 1:
                raise RuntimeError("android_vr failed")
            return {"url": "https://example.com/fallback.mp4"}

    monkeypatch.setattr(yt_dlp, "YoutubeDL", _FakeYDL)
    info = extract_clip_stream_info("https://www.youtube.com/watch?v=demo_video_01", AppSettings())
    assert info["url"] == "https://example.com/fallback.mp4"
    assert len(attempts) == 2
    assert attempts[0]["extractor_args"]["youtube"]["player_client"] == ["android_vr", "ios"]
    assert "extractor_args" not in attempts[1]


def test_get_yt_dlp_diagnostics() -> None:
    diag = get_yt_dlp_diagnostics()
    assert diag["version"]
    assert diag["ejs_installed"] is True
    assert "deno" in diag["js_runtimes"]


def test_ydl_log_bridge_strips_ansi_and_skips_py310_deprecation() -> None:
    logs: list[str] = []
    bridge = _YdlLogBridge(logs.append)
    bridge.warning("\x1b[0;33mDeprecated Feature:\x1b[0m Support for Python version 3.10 has been deprecated.")
    bridge.error("\x1b[0;31mDeprecated Feature:\x1b[0m Support for Python version 3.10 has been deprecated.")
    bridge.warning("\x1b[0;33mSome real warning\x1b[0m")
    assert logs == ["[yt-dlp] Some real warning"]
    assert bridge.had_js_challenge_error is False

    bridge.warning(
        "[youtube] [jsc] Error solving n challenge request using \"node\" provider: failed\n"
        "TypeError: a.addOnDisposeCallback is not a function\n"
        "    at line 4292"
    )
    assert bridge.had_js_challenge_error is True
    assert len(logs) == 2
    assert "\n" not in logs[1]
    assert "Error solving n challenge" in logs[1]


def test_download_clip_section_falls_back_to_source_cache_and_reuses_it(
    monkeypatch,
    tmp_path: Path,
) -> None:
    cache_video = tmp_path / "video.mp4"
    clip1 = tmp_path / "clip_001.mp4"
    clip2 = tmp_path / "clip_002.mp4"

    direct_calls = 0
    cache_dl_calls = 0
    local_cut_calls = 0

    def _fail_direct(*args, **kwargs):
        nonlocal direct_calls
        direct_calls += 1
        raise RuntimeError("403 Forbidden")

    def _fake_download_source(url, out_path: Path, settings, progress_cb=None, **kwargs):
        nonlocal cache_dl_calls
        cache_dl_calls += 1
        out_path.write_bytes(b"FULL_SOURCE_VIDEO")
        if progress_cb:
            progress_cb(100, "done")
        return out_path

    def _fake_local_cut(src: Path, start, end, out_path: Path, settings, progress_cb=None, **kwargs):
        nonlocal local_cut_calls
        local_cut_calls += 1
        assert src == cache_video
        out_path.write_bytes(b"CLIP_BYTES")
        if progress_cb:
            progress_cb(100, "done")
        return out_path

    monkeypatch.setattr(youtube_service, "_download_clip_direct_ffmpeg", _fail_direct)
    monkeypatch.setattr(youtube_service, "download_source_video", _fake_download_source)
    monkeypatch.setattr(youtube_service, "_cut_local_video_ffmpeg", _fake_local_cut)

    fake_info = {"url": "https://example.com/video.mp4"}
    url = "https://www.youtube.com/watch?v=demo_video_01"
    settings = AppSettings()

    # First clip: direct fails -> downloads source cache once -> cuts locally
    download_clip_section(
        url, 10.0, 20.0, clip1, settings,
        preloaded_info=fake_info,
        source_video_cache_path=cache_video,
    )
    assert direct_calls == 1
    assert cache_dl_calls == 1
    assert local_cut_calls == 1
    assert clip1.exists()

    # Second clip: reuses source/video.mp4 immediately without direct or re-download
    download_clip_section(
        url, 30.0, 45.0, clip2, settings,
        preloaded_info=fake_info,
        source_video_cache_path=cache_video,
    )
    assert direct_calls == 1
    assert cache_dl_calls == 1
    assert local_cut_calls == 2
    assert clip2.exists()


def test_resolve_effective_proxy(monkeypatch) -> None:
    s_explicit = AppSettings(yt_dlp_proxy="127.0.0.1:7890")
    assert _resolve_effective_proxy(s_explicit) == "http://127.0.0.1:7890"

    s_full = AppSettings(yt_dlp_proxy="https://proxy.local:8443")
    assert _resolve_effective_proxy(s_full) == "https://proxy.local:8443"

    monkeypatch.setattr(
        youtube_service.urllib.request,
        "getproxies",
        lambda: {"https": "127.0.0.1:10809"},
    )
    assert _resolve_effective_proxy(AppSettings()) == "http://127.0.0.1:10809"


def test_parse_ffmpeg_progress_seconds() -> None:
    assert parse_ffmpeg_progress_seconds("out_time_us=12500000") == pytest.approx(12.5)
    assert parse_ffmpeg_progress_seconds("out_time_ms=5000000") == pytest.approx(5.0)
    assert parse_ffmpeg_progress_seconds("out_time=00:01:02.500000") == pytest.approx(62.5)
    assert parse_ffmpeg_progress_seconds("out_time=-00:00:01.000000") is None
    assert parse_ffmpeg_progress_seconds("frame=120") is None
    assert parse_ffmpeg_progress_seconds("progress=continue") is None


def test_download_clip_section_direct_ffmpeg_with_proxy_and_progress(
    monkeypatch,
    tmp_path: Path,
) -> None:
    out_mp4 = tmp_path / "clip_001.mp4"
    monkeypatch.setattr(youtube_service, "find_ffmpeg", lambda *a, **k: "ffmpeg.exe")
    monkeypatch.setattr(
        youtube_service.urllib.request,
        "getproxies",
        lambda: {"https": "http://127.0.0.1:7890"},
    )

    fake_info = {
        "requested_formats": [
            {"url": "https://example.com/video.mp4", "http_headers": {"User-Agent": "Test"}},
            {"url": "https://example.com/audio.m4a", "http_headers": {"User-Agent": "Test"}},
        ]
    }

    captured: dict = {}

    class _FakePopen:
        def __init__(self, cmd, stdout=None, stderr=None, env=None, **kwargs):
            captured["cmd"] = cmd
            captured["env"] = env
            self.returncode = 0
            # Write fake temp MP4 matching the -o path at end of cmd
            Path(cmd[-1]).write_bytes(b"FAKE_MP4_BYTES")
            self.stdout = io.StringIO(
                "out_time_us=5000000\nprogress=continue\n"
                "out_time_us=10000000\nprogress=end\n"
            )
            self.stderr = io.StringIO("")

        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

        def terminate(self):
            pass

        def kill(self):
            pass

    monkeypatch.setattr(youtube_service.subprocess, "Popen", _FakePopen)

    events: list[tuple[int, str]] = []
    result = download_clip_section(
        "https://www.youtube.com/watch?v=demo_video_01",
        10.0,
        20.0,
        out_mp4,
        AppSettings(),
        progress_cb=lambda pct, msg: events.append((pct, msg)),
        preloaded_info=fake_info,
    )

    assert result == out_mp4
    assert out_mp4.exists()
    assert out_mp4.read_bytes() == b"FAKE_MP4_BYTES"
    assert captured["env"]["HTTP_PROXY"] == "http://127.0.0.1:7890"
    assert captured["env"]["HTTPS_PROXY"] == "http://127.0.0.1:7890"
    assert any("5.0s / 10.0s" in msg for _p, msg in events)
    assert events[-1][0] == 100


def test_download_clip_section_direct_ffmpeg_cancel(monkeypatch, tmp_path: Path) -> None:
    out_mp4 = tmp_path / "clip_002.mp4"
    monkeypatch.setattr(youtube_service, "find_ffmpeg", lambda *a, **k: "ffmpeg.exe")
    fake_info = {"url": "https://example.com/video.mp4"}

    cancel_event = threading.Event()
    terminated = False

    class _SlowStdout:
        def __init__(self):
            self._count = 0

        def __iter__(self):
            return self

        def __next__(self):
            self._count += 1
            if self._count == 1:
                return "out_time_us=1000000\n"
            cancel_event.set()
            time.sleep(0.3)
            raise StopIteration

        def close(self):
            pass

    class _FakePopen:
        def __init__(self, cmd, stdout=None, stderr=None, env=None, **kwargs):
            self.returncode = None
            Path(cmd[-1]).write_bytes(b"PARTIAL")
            self.stdout = _SlowStdout()
            self.stderr = io.StringIO("")

        def poll(self):
            return self.returncode

        def wait(self, timeout=None):
            self.returncode = -1
            return -1

        def terminate(self):
            nonlocal terminated
            terminated = True
            self.returncode = -1

        def kill(self):
            self.returncode = -9

    monkeypatch.setattr(youtube_service.subprocess, "Popen", _FakePopen)

    with pytest.raises(TaskCancelledError):
        download_clip_section(
            "https://www.youtube.com/watch?v=demo_video_01",
            0.0,
            20.0,
            out_mp4,
            AppSettings(),
            cancel_event=cancel_event,
            preloaded_info=fake_info,
        )

    assert not out_mp4.exists()
    assert not out_mp4.with_suffix(".dl.tmp.mp4").exists()
    assert terminated or cancel_event.is_set()


def test_run_ffmpeg_cut_stall_timeout_terminates_process(monkeypatch, tmp_path: Path) -> None:
    from vtuber_clip_studio.services.errors import ExternalToolError

    out_mp4 = tmp_path / "stalled.mp4"
    tmp_mp4 = tmp_path / "stalled.dl.tmp.mp4"
    tmp_mp4.write_bytes(b"PARTIAL")

    terminated = False
    stop_stream = threading.Event()

    class _StalledStdout:
        def __iter__(self):
            return self

        def __next__(self):
            while not stop_stream.is_set():
                time.sleep(0.05)
            raise StopIteration

        def close(self):
            pass

    class _FakePopen:
        def __init__(self, cmd, stdout=None, stderr=None, env=None, **kwargs):
            self.returncode = None
            self.stdout = _StalledStdout()
            self.stderr = io.StringIO("")

        def poll(self):
            return self.returncode

        def wait(self, timeout=None):
            stop_stream.set()
            self.returncode = -1
            return -1

        def terminate(self):
            nonlocal terminated
            terminated = True
            stop_stream.set()
            self.returncode = -1

        def kill(self):
            stop_stream.set()
            self.returncode = -9

    monkeypatch.setattr(youtube_service.subprocess, "Popen", _FakePopen)

    with pytest.raises(ExternalToolError, match="拉流超时"):
        youtube_service._run_ffmpeg_cut(
            ["ffmpeg", "-i", "https://example.com/v.mp4", str(tmp_mp4)],
            20.0,
            "stalled",
            tmp_mp4,
            out_mp4,
            {},
            stall_timeout_sec=0.35,
        )

    assert terminated is True
    assert not tmp_mp4.exists()
    assert not out_mp4.exists()
