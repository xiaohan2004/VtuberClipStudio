"""YouTube metadata fetching and audio/clip downloads using yt-dlp."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

from vtuber_clip_studio.models.settings import AppSettings
from vtuber_clip_studio.services.errors import (
    ExternalToolError,
    TaskCancelledError,
    ValidationError,
)
from vtuber_clip_studio.services.ffmpeg_service import (
    find_ffmpeg,
    normalize_clip_mp4,
    subprocess_kwargs,
)

ProgressCallback = Callable[[int, str], None]
LogCallback = Callable[[str], None]

_YOUTUBE_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtu.be",
    "www.youtu.be",
}
_VALID_PATH_RE = re.compile(r"^/(watch|live/|shorts/|[A-Za-z0-9_-]{6,})")


def validate_youtube_url(url: str) -> str:
    """Validate and normalize a YouTube video/VOD URL."""
    cleaned = (url or "").strip()
    if not cleaned:
        raise ValidationError("请输入 YouTube 视频链接")
    if not cleaned.startswith(("http://", "https://")):
        cleaned = "https://" + cleaned
    parsed = urlparse(cleaned)
    host = (parsed.hostname or "").lower()
    if host not in _YOUTUBE_HOSTS:
        raise ValidationError(f"不支持的链接域名: {host or cleaned}，请输入 YouTube 链接")
    if host.endswith("youtu.be"):
        if not parsed.path.strip("/"):
            raise ValidationError("YouTube 短链接缺少视频 ID")
    else:
        if not _VALID_PATH_RE.match(parsed.path or ""):
            raise ValidationError("无效的 YouTube 视频链接路径")
    return cleaned


def _normalize_proxy_url(proxy: str) -> str:
    cleaned = (proxy or "").strip()
    if not cleaned:
        return ""
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", cleaned):
        return f"http://{cleaned}"
    return cleaned


def _resolve_effective_proxy(settings: AppSettings) -> str:
    """Return configured proxy or fall back to OS/environment HTTP proxy."""
    explicit = _normalize_proxy_url(settings.yt_dlp_proxy)
    if explicit:
        return explicit
    try:
        proxies = urllib.request.getproxies() or {}
    except Exception:
        proxies = {}
    for key in ("https", "http"):
        val = _normalize_proxy_url(str(proxies.get(key) or ""))
        if val:
            return val
    return ""


def parse_ffmpeg_progress_seconds(line: str) -> float | None:
    """Parse elapsed output seconds from ``ffmpeg -progress pipe:1`` lines."""
    text = (line or "").strip()
    if not text or "=" not in text:
        return None
    key, _, raw = text.partition("=")
    key = key.strip()
    raw = raw.strip()
    if key == "out_time_us":
        try:
            us = int(raw)
            return max(0.0, us / 1_000_000.0)
        except ValueError:
            return None
    if key == "out_time_ms":
        try:
            # FFmpeg actually writes microseconds under out_time_ms
            val = int(raw)
            return max(0.0, val / 1_000_000.0)
        except ValueError:
            return None
    if key == "out_time":
        m = re.match(r"^(-?)(\d+):(\d{2}):(\d{2}(?:\.\d+)?)$", raw)
        if not m or m.group(1) == "-":
            return None
        hours = int(m.group(2))
        minutes = int(m.group(3))
        secs = float(m.group(4))
        return max(0.0, hours * 3600.0 + minutes * 60.0 + secs)
    return None


_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*m")


def _detect_js_runtimes() -> dict[str, dict]:
    """Detect JS runtimes, prioritizing binaries bundled inside this Python environment."""
    runtimes: dict[str, dict] = {}
    scripts_dir = Path(sys.executable).resolve().parent
    exe_suffix = ".exe" if sys.platform == "win32" else ""
    specs = (
        ("deno", "deno"),
        ("node", "node"),
        ("bun", "bun"),
        ("quickjs", "qjs"),
    )
    for runtime_name, binary in specs:
        local_candidate = scripts_dir / f"{binary}{exe_suffix}"
        if local_candidate.is_file():
            runtimes[runtime_name] = {"path": str(local_candidate)}
            continue
        found = shutil.which(binary)
        if found:
            runtimes[runtime_name] = {"path": found}
    return runtimes or {"deno": {}}


def _client_option_variants(settings: AppSettings) -> list[tuple[str, dict]]:
    """Return ordered YouTube client strategies preferring JS-free InnerTube clients.

    ``android_vr`` and ``ios`` do not require solving ``base.js`` (immune to
    upstream EJS ``addOnDisposeCallback`` breakages), while falling back to the
    default EJS-enabled client (using bundled ``deno`` + ``yt-dlp-ejs``) when
    needed or when browser cookies are configured.
    """
    has_cookies = bool(settings.yt_dlp_cookies_browser.strip())
    no_js_opts = {
        "extractor_args": {"youtube": {"player_client": ["android_vr", "ios"]}},
    }
    if has_cookies:
        return [
            ("cookies + default/EJS", {}),
            ("android_vr/ios (免 JS 回退)", {**no_js_opts, "cookiesfrombrowser": None}),
        ]
    return [
        ("android_vr/ios (免 JS 挑战)", no_js_opts),
        ("default + EJS", {}),
    ]


def _apply_variant_opts(base_opts: dict, variant_opts: dict) -> dict:
    opts = dict(base_opts)
    for key, val in variant_opts.items():
        if val is None:
            opts.pop(key, None)
        else:
            opts[key] = val
    return opts


def get_yt_dlp_diagnostics() -> dict:
    """Return local yt-dlp, yt-dlp-ejs, and JS runtime diagnostic info."""
    version = ""
    try:
        import yt_dlp

        version = str(yt_dlp.version.__version__)
    except Exception:
        version = ""

    ejs_installed = False
    try:
        import yt_dlp_ejs  # noqa: F401

        ejs_installed = True
    except Exception:
        ejs_installed = False

    detected = _detect_js_runtimes()
    js_runtimes = {k: str(v["path"]) for k, v in detected.items() if isinstance(v, dict) and v.get("path")}
    return {
        "version": version,
        "ejs_installed": ejs_installed,
        "js_runtimes": js_runtimes,
    }


def upgrade_yt_dlp(
    *,
    include_nightly: bool = False,
    cancel_event: threading.Event | None = None,
) -> str:
    """Upgrade ``yt-dlp[default,deno]`` inside the current Python environment."""
    if cancel_event is not None and cancel_event.is_set():
        raise TaskCancelledError("任务已取消")
    cmd = [sys.executable, "-m", "pip", "install", "-U"]
    if include_nightly:
        cmd.append("--pre")
    cmd.append("yt-dlp[default,deno]")
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        **subprocess_kwargs(),
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()[-400:]
        raise ExternalToolError(f"更新 yt-dlp 失败: {detail}")
    info = get_yt_dlp_diagnostics()
    ver = info.get("version") or "未知"
    ejs_txt = "已安装" if info.get("ejs_installed") else "未安装"
    rts = ", ".join(info.get("js_runtimes", {}).keys()) or "无"
    return f"更新成功（重启软件后完全生效）：yt-dlp {ver} | yt-dlp-ejs {ejs_txt} | JS 运行时: {rts}"


class _YdlLogBridge:
    """Forward yt-dlp warnings/errors into our log callback without ANSI noise."""

    def __init__(self, log_cb: LogCallback | None) -> None:
        self._log_cb = log_cb
        self.had_js_challenge_error = False

    def _clean(self, msg: str) -> str:
        return _ANSI_ESCAPE_RE.sub("", str(msg or "")).strip()

    def _should_skip(self, text: str) -> bool:
        return (
            not text
            or "Support for Python version 3.10 has been deprecated" in text
        )

    def _format_msg(self, text: str) -> str:
        lower = text.lower()
        if "error solving n challenge" in lower or "n challenge solving failed" in lower:
            self.had_js_challenge_error = True
            first_line = text.splitlines()[0].strip()
            return f"{first_line}（已自动尝试免 JS 客户端/回退方案；也可在设置中更新 yt-dlp）"
        if "typeerror:" in lower and "\n" in text:
            return text.splitlines()[0].strip()
        return text

    def debug(self, msg: str) -> None:
        return

    def info(self, msg: str) -> None:
        return

    def warning(self, msg: str) -> None:
        cleaned = self._clean(msg)
        if not self._should_skip(cleaned):
            formatted = self._format_msg(cleaned)
            if self._log_cb:
                self._log_cb(f"[yt-dlp] {formatted}")

    def error(self, msg: str) -> None:
        cleaned = self._clean(msg)
        if not self._should_skip(cleaned):
            formatted = self._format_msg(cleaned)
            if self._log_cb:
                self._log_cb(f"[yt-dlp 错误] {formatted}")


def _base_ydl_opts(settings: AppSettings, log_cb: LogCallback | None = None) -> dict:
    opts: dict = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "nocheckcertificate": False,
        "js_runtimes": _detect_js_runtimes(),
        "remote_components": ["ejs:github"],
        "color": {"stdout": "no_color", "stderr": "no_color"},
    }
    if log_cb is not None:
        opts["logger"] = _YdlLogBridge(log_cb)
    ffmpeg = find_ffmpeg(settings.ffmpeg_path)
    if ffmpeg:
        opts["ffmpeg_location"] = str(Path(ffmpeg).parent)
    proxy = _resolve_effective_proxy(settings)
    if proxy:
        opts["proxy"] = proxy
    if settings.yt_dlp_cookies_browser.strip():
        browser = settings.yt_dlp_cookies_browser.strip().lower()
        opts["cookiesfrombrowser"] = (browser,)
    return opts


def _make_progress_hook(
    progress_cb: ProgressCallback | None,
    cancel_event: threading.Event | None,
    label: str,
    start_pct: int = 0,
    end_pct: int = 100,
) -> Callable[[dict], None]:
    def hook(data: dict) -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise TaskCancelledError("任务已取消")
        if progress_cb is None:
            return
        status = data.get("status")
        if status == "downloading":
            total = data.get("total_bytes") or data.get("total_bytes_estimate") or 0
            downloaded = data.get("downloaded_bytes") or 0
            speed = data.get("speed") or 0
            if total > 0:
                ratio = max(0.0, min(1.0, downloaded / total))
                pct = int(start_pct + ratio * (end_pct - start_pct))
                speed_mb = f" ({speed / (1024 * 1024):.1f} MB/s)" if speed else ""
                progress_cb(pct, f"{label} {ratio * 100:.1f}%{speed_mb}")
            else:
                mb = downloaded / (1024 * 1024)
                progress_cb(start_pct, f"{label} {mb:.1f} MB")
        elif status == "finished":
            progress_cb(end_pct, f"{label} 下载完成，正在处理...")

    return hook


def fetch_video_info(url: str, settings: AppSettings) -> dict:
    """Fetch YouTube video metadata without downloading media (multi-client fallback)."""
    valid_url = validate_youtube_url(url)
    try:
        import yt_dlp
    except ImportError as exc:
        raise ExternalToolError("未安装 yt-dlp，请先安装项目依赖。") from exc

    base_opts = _base_ydl_opts(settings)
    base_opts["skip_download"] = True

    info = None
    last_exc: Exception | None = None
    for _label, variant_opts in _client_option_variants(settings):
        opts = _apply_variant_opts(base_opts, variant_opts)
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                cand = ydl.extract_info(valid_url, download=False)
            if isinstance(cand, dict):
                info = cand
                break
        except Exception as exc:
            last_exc = exc

    if not isinstance(info, dict):
        raise ExternalToolError(f"获取 YouTube 视频信息失败: {last_exc or '未能获取到有效的视频信息'}")

    return {
        "video_id": str(info.get("id") or ""),
        "title": str(info.get("title") or "Untitled VOD"),
        "channel": str(info.get("channel") or info.get("uploader") or ""),
        "duration": float(info.get("duration") or 0.0),
        "thumbnail_url": str(info.get("thumbnail") or ""),
        "webpage_url": str(info.get("webpage_url") or valid_url),
    }


def _cleanup_temp_prefix(directory: Path, prefix: str) -> None:
    if not directory.exists():
        return
    for item in directory.iterdir():
        if item.name.startswith(prefix) and item.is_file():
            try:
                item.unlink()
            except OSError:
                pass


def download_audio(
    url: str,
    output_m4a_path: Path,
    settings: AppSettings,
    progress_cb: ProgressCallback | None = None,
    log_cb: LogCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> Path:
    """Download YouTube VOD audio and convert/save it as ``source/audio.m4a``."""
    valid_url = validate_youtube_url(url)
    try:
        import yt_dlp
    except ImportError as exc:
        raise ExternalToolError("未安装 yt-dlp，请先安装项目依赖。") from exc

    output_m4a_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_prefix = "_audio_download_tmp"
    _cleanup_temp_prefix(output_m4a_path.parent, tmp_prefix)

    base_opts = _base_ydl_opts(settings, log_cb=log_cb)
    base_opts.update(
        {
            "format": "bestaudio[ext=m4a]/bestaudio/best",
            "outtmpl": str(output_m4a_path.parent / f"{tmp_prefix}.%(ext)s"),
            "postprocessors": [
                {
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "m4a",
                    "preferredquality": "0",
                }
            ],
            "progress_hooks": [
                _make_progress_hook(progress_cb, cancel_event, "正在下载音频", 0, 95)
            ],
            "overwrites": True,
        }
    )

    if log_cb:
        log_cb(f"开始下载音频: {valid_url}")

    last_exc: Exception | None = None
    succeeded = False
    variants = _client_option_variants(settings)
    for idx, (label, variant_opts) in enumerate(variants, start=1):
        if cancel_event is not None and cancel_event.is_set():
            _cleanup_temp_prefix(output_m4a_path.parent, tmp_prefix)
            raise TaskCancelledError("任务已取消")
        opts = _apply_variant_opts(base_opts, variant_opts)
        if log_cb and idx > 1:
            log_cb(f"切换下载策略重试 ({label})...")
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                ydl.download([valid_url])
            succeeded = True
            break
        except TaskCancelledError:
            _cleanup_temp_prefix(output_m4a_path.parent, tmp_prefix)
            raise
        except Exception as exc:
            last_exc = exc
            _cleanup_temp_prefix(output_m4a_path.parent, tmp_prefix)
            if log_cb and idx < len(variants):
                log_cb(f"策略 {label} 下载音频失败，尝试下一策略: {exc}")

    if not succeeded:
        _cleanup_temp_prefix(output_m4a_path.parent, tmp_prefix)
        raise ExternalToolError(f"下载音频失败: {last_exc}") from last_exc

    if cancel_event is not None and cancel_event.is_set():
        _cleanup_temp_prefix(output_m4a_path.parent, tmp_prefix)
        raise TaskCancelledError("任务已取消")

    produced = output_m4a_path.parent / f"{tmp_prefix}.m4a"
    if not produced.exists():
        # Fallback if yt-dlp retained another audio extension
        candidates = sorted(output_m4a_path.parent.glob(f"{tmp_prefix}.*"))
        if not candidates:
            raise ExternalToolError("音频下载完成但未找到输出文件")
        produced = candidates[0]

    os.replace(produced, output_m4a_path)
    _cleanup_temp_prefix(output_m4a_path.parent, tmp_prefix)
    if progress_cb:
        progress_cb(100, "音频下载完成")
    if log_cb:
        log_cb(f"音频已保存: {output_m4a_path}")
    return output_m4a_path


def _has_usable_http_streams(info: dict) -> bool:
    selected = info.get("requested_formats") or [info]
    if not selected:
        return False
    return all(str(fmt.get("url") or "").startswith(("http://", "https://")) for fmt in selected)


def extract_clip_stream_info(
    url: str,
    settings: AppSettings,
    log_cb: LogCallback | None = None,
) -> dict:
    """Resolve downloadable video/audio stream URLs and headers once per VOD.

    Tries JS-free InnerTube clients (``android_vr``, ``ios``) first for public
    VODs so upstream ``base.js`` / EJS breakages do not affect users.
    """
    valid_url = validate_youtube_url(url)
    try:
        import yt_dlp
    except ImportError as exc:
        raise ExternalToolError("未安装 yt-dlp，请先安装项目依赖。") from exc

    base_opts = _base_ydl_opts(settings, log_cb=log_cb)
    base_opts.update(
        {
            "skip_download": True,
            "format": "bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/best",
        }
    )

    variants = _client_option_variants(settings)
    last_exc: Exception | None = None
    fallback_info: dict | None = None

    for idx, (label, variant_opts) in enumerate(variants, start=1):
        bridge = _YdlLogBridge(log_cb)
        opts = _apply_variant_opts(base_opts, variant_opts)
        opts["logger"] = bridge
        if log_cb:
            log_cb(f"尝试解析视频流 ({label})...")
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                cand = ydl.extract_info(valid_url, download=False)
            if isinstance(cand, dict) and _has_usable_http_streams(cand):
                if bridge.had_js_challenge_error and idx < len(variants):
                    fallback_info = cand
                    if log_cb:
                        log_cb(f"策略 {label} 出现 JS 挑战错误，尝试备用策略...")
                    continue
                return cand
            if isinstance(cand, dict):
                fallback_info = cand
        except Exception as exc:
            last_exc = exc
            if log_cb and idx < len(variants):
                log_cb(f"策略 {label} 解析失败，尝试下一策略: {exc}")

    if fallback_info is not None:
        return fallback_info
    raise ExternalToolError(f"解析 YouTube 视频流失败: {last_exc or '未能解析到有效的视频流信息'}")


def _run_ffmpeg_cut(
    cmd: list[str],
    duration: float,
    label: str,
    tmp_mp4: Path,
    output_mp4_path: Path,
    env: dict[str, str],
    progress_cb: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
    stall_timeout_sec: float | None = None,
) -> Path:
    """Execute an FFmpeg cut command with live pipe progress, cancel, and stall watchdog."""
    if progress_cb:
        progress_cb(10, f"正在处理 {label} (0.0s / {duration:.1f}s)...")

    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        **subprocess_kwargs(),
    )

    stderr_chunks: list[str] = []

    def _read_stderr() -> None:
        if proc.stderr is None:
            return
        try:
            for err_line in proc.stderr:
                stderr_chunks.append(err_line)
        except Exception:
            pass

    stderr_thread = threading.Thread(target=_read_stderr, daemon=True)
    stderr_thread.start()

    cancelled_flag = threading.Event()
    stalled_flag = threading.Event()
    stop_watcher = threading.Event()
    last_activity = [time.monotonic()]

    def _terminate_proc() -> None:
        try:
            proc.terminate()
        except Exception:
            pass
        if proc.poll() is None:
            try:
                proc.wait(timeout=2.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    def _watch_cancel() -> None:
        while not stop_watcher.wait(0.2):
            if cancel_event is not None and cancel_event.is_set():
                cancelled_flag.set()
                _terminate_proc()
                break
            if (
                stall_timeout_sec is not None
                and stall_timeout_sec > 0
                and (time.monotonic() - last_activity[0]) > stall_timeout_sec
            ):
                stalled_flag.set()
                _terminate_proc()
                break

    watcher_thread = threading.Thread(target=_watch_cancel, daemon=True)
    watcher_thread.start()

    last_pct = 10
    try:
        if proc.stdout is not None:
            for raw_line in proc.stdout:
                last_activity[0] = time.monotonic()
                if cancel_event is not None and cancel_event.is_set():
                    cancelled_flag.set()
                    break
                if stalled_flag.is_set():
                    break
                elapsed = parse_ffmpeg_progress_seconds(raw_line)
                if elapsed is not None and progress_cb:
                    ratio = max(0.0, min(1.0, elapsed / duration))
                    pct = int(10 + ratio * 88)
                    if pct != last_pct:
                        last_pct = pct
                    progress_cb(
                        pct,
                        f"正在处理 {label}: "
                        f"{min(elapsed, duration):.1f}s / {duration:.1f}s ({int(ratio * 100)}%)",
                    )
        proc.wait()
    finally:
        stop_watcher.set()
        watcher_thread.join(timeout=1.0)
        stderr_thread.join(timeout=1.0)
        if proc.stdout:
            proc.stdout.close()
        if proc.stderr:
            proc.stderr.close()

    if cancelled_flag.is_set() or (cancel_event is not None and cancel_event.is_set()):
        if tmp_mp4.exists():
            try:
                tmp_mp4.unlink()
            except OSError:
                pass
        raise TaskCancelledError("任务已取消")

    if stalled_flag.is_set():
        if tmp_mp4.exists():
            try:
                tmp_mp4.unlink()
            except OSError:
                pass
        raise ExternalToolError(
            f"FFmpeg 拉流超时（超过 {int(stall_timeout_sec or 0)} 秒无进度）"
        )

    if proc.returncode != 0 or not tmp_mp4.exists() or tmp_mp4.stat().st_size == 0:
        if tmp_mp4.exists():
            try:
                tmp_mp4.unlink()
            except OSError:
                pass
        detail = "".join(stderr_chunks).strip()[-400:]
        raise ExternalToolError(f"FFmpeg 下载切片失败: {detail or f'退出码 {proc.returncode}'}")

    os.replace(tmp_mp4, output_mp4_path)
    return output_mp4_path


def _cut_local_video_ffmpeg(
    source_video_path: Path,
    start_sec: float,
    end_sec: float,
    output_mp4_path: Path,
    settings: AppSettings,
    progress_cb: ProgressCallback | None = None,
    log_cb: LogCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> Path:
    """Cut a clip cleanly from a locally cached source MP4 via FFmpeg."""
    ffmpeg = find_ffmpeg(settings.ffmpeg_path)
    if not ffmpeg:
        raise ExternalToolError("未检测到 FFmpeg")

    duration = max(0.1, end_sec - start_sec)
    tmp_mp4 = output_mp4_path.with_suffix(".dl.tmp.mp4")
    if tmp_mp4.exists():
        try:
            tmp_mp4.unlink()
        except OSError:
            pass

    cmd: list[str] = [
        ffmpeg,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-progress",
        "pipe:1",
        "-nostats",
        "-ss",
        f"{start_sec:.3f}",
        "-t",
        f"{duration:.3f}",
        "-i",
        str(source_video_path),
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "20",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-movflags",
        "+faststart",
        "-avoid_negative_ts",
        "make_zero",
        str(tmp_mp4),
    ]
    if log_cb:
        log_cb(f"从本地缓存视频切片 {output_mp4_path.stem}: {start_sec:.1f}s -> {end_sec:.1f}s")
    return _run_ffmpeg_cut(
        cmd,
        duration,
        output_mp4_path.stem,
        tmp_mp4,
        output_mp4_path,
        os.environ.copy(),
        progress_cb=progress_cb,
        cancel_event=cancel_event,
        stall_timeout_sec=None,
    )


def download_source_video(
    url: str,
    output_video_path: Path,
    settings: AppSettings,
    progress_cb: ProgressCallback | None = None,
    log_cb: LogCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> Path:
    """Download the full YouTube VOD via yt-dlp's native HTTP client into ``source/video.mp4``."""
    valid_url = validate_youtube_url(url)
    try:
        import yt_dlp
    except ImportError as exc:
        raise ExternalToolError("未安装 yt-dlp，请先安装项目依赖。") from exc

    output_video_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_prefix = "_video_download_tmp"
    _cleanup_temp_prefix(output_video_path.parent, tmp_prefix)

    base_opts = _base_ydl_opts(settings, log_cb=log_cb)
    base_opts.update(
        {
            "format": "bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/best",
            "merge_output_format": "mp4",
            "outtmpl": str(output_video_path.parent / f"{tmp_prefix}.%(ext)s"),
            "progress_hooks": [
                _make_progress_hook(progress_cb, cancel_event, "正在下载原视频缓存", 0, 95)
            ],
            "overwrites": True,
        }
    )

    if log_cb:
        log_cb(f"开始使用 yt-dlp 原生下载原视频缓存: {output_video_path.name}")

    last_exc: Exception | None = None
    succeeded = False
    variants = _client_option_variants(settings)
    for idx, (label, variant_opts) in enumerate(variants, start=1):
        if cancel_event is not None and cancel_event.is_set():
            _cleanup_temp_prefix(output_video_path.parent, tmp_prefix)
            raise TaskCancelledError("任务已取消")
        opts = _apply_variant_opts(base_opts, variant_opts)
        if log_cb and idx > 1:
            log_cb(f"切换下载策略重试 ({label})...")
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                ydl.download([valid_url])
            succeeded = True
            break
        except TaskCancelledError:
            _cleanup_temp_prefix(output_video_path.parent, tmp_prefix)
            raise
        except Exception as exc:
            last_exc = exc
            _cleanup_temp_prefix(output_video_path.parent, tmp_prefix)
            if log_cb and idx < len(variants):
                log_cb(f"策略 {label} 下载原视频失败，尝试下一策略: {exc}")

    if not succeeded:
        _cleanup_temp_prefix(output_video_path.parent, tmp_prefix)
        raise ExternalToolError(f"下载原视频缓存失败: {last_exc}") from last_exc

    if cancel_event is not None and cancel_event.is_set():
        _cleanup_temp_prefix(output_video_path.parent, tmp_prefix)
        raise TaskCancelledError("任务已取消")

    candidates = [
        p
        for p in sorted(output_video_path.parent.glob(f"{tmp_prefix}.*"))
        if p.suffix.lower() in {".mp4", ".mkv", ".webm", ".mov"}
    ]
    if not candidates:
        _cleanup_temp_prefix(output_video_path.parent, tmp_prefix)
        raise ExternalToolError("原视频下载完成但未找到视频文件")

    produced = candidates[0]
    os.replace(produced, output_video_path)
    _cleanup_temp_prefix(output_video_path.parent, tmp_prefix)
    if progress_cb:
        progress_cb(100, "原视频缓存下载完成")
    if log_cb:
        log_cb(f"原视频已缓存: {output_video_path}")
    return output_video_path


def _download_clip_direct_ffmpeg(
    info: dict,
    start_sec: float,
    end_sec: float,
    output_mp4_path: Path,
    settings: AppSettings,
    progress_cb: ProgressCallback | None = None,
    log_cb: LogCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> Path:
    """Cut and encode a clip directly via FFmpeg with real-time progress and cancel."""
    ffmpeg = find_ffmpeg(settings.ffmpeg_path)
    if not ffmpeg:
        raise ExternalToolError("未检测到 FFmpeg")

    proxy = _resolve_effective_proxy(settings)
    if proxy and proxy.lower().startswith("socks"):
        raise ExternalToolError("FFmpeg 直连暂不支持 SOCKS 代理，改用 yt-dlp 回退模式")

    selected_formats = info.get("requested_formats") or [info]
    if not selected_formats:
        raise ExternalToolError("视频流列表为空")

    for fmt in selected_formats:
        stream_url = str(fmt.get("url") or "")
        if not stream_url.startswith(("http://", "https://")):
            raise ExternalToolError("视频流不是 HTTP/HTTPS 直链，改用 yt-dlp 回退模式")

    duration = max(0.1, end_sec - start_sec)
    tmp_mp4 = output_mp4_path.with_suffix(".dl.tmp.mp4")
    if tmp_mp4.exists():
        try:
            tmp_mp4.unlink()
        except OSError:
            pass

    cmd: list[str] = [
        ffmpeg,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-progress",
        "pipe:1",
        "-nostats",
    ]

    default_headers = info.get("http_headers") or {}
    for fmt in selected_formats:
        headers = dict(default_headers)
        if isinstance(fmt.get("http_headers"), dict):
            headers.update(fmt["http_headers"])
        cookie_val = str(fmt.get("cookies") or info.get("cookies") or "").strip()
        if cookie_val and "Cookie" not in headers and "cookie" not in headers:
            headers["Cookie"] = cookie_val
        if headers:
            header_blob = "".join(f"{k}: {v}\r\n" for k, v in headers.items() if v is not None)
            cmd.extend(["-headers", header_blob])
        cmd.extend(["-ss", f"{start_sec:.3f}", "-t", f"{duration:.3f}", "-i", str(fmt["url"])])

    if len(selected_formats) >= 2:
        cmd.extend(["-map", "0:0", "-map", "1:0"])
    else:
        cmd.extend(["-map", "0:v:0?", "-map", "0:a:0?"])

    cmd.extend(
        [
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "20",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-movflags",
            "+faststart",
            "-avoid_negative_ts",
            "make_zero",
            str(tmp_mp4),
        ]
    )

    env = os.environ.copy()
    if proxy:
        env["HTTP_PROXY"] = proxy
        env["http_proxy"] = proxy
        env["HTTPS_PROXY"] = proxy
        env["https_proxy"] = proxy

    if log_cb:
        proxy_note = f"（代理: {proxy}）" if proxy else ""
        log_cb(f"FFmpeg 直接切片 {output_mp4_path.stem}: {start_sec:.1f}s -> {end_sec:.1f}s {proxy_note}".strip())
    return _run_ffmpeg_cut(
        cmd,
        duration,
        output_mp4_path.stem,
        tmp_mp4,
        output_mp4_path,
        env,
        progress_cb=progress_cb,
        cancel_event=cancel_event,
        stall_timeout_sec=45.0,
    )


def download_clip_section(
    url: str,
    start_sec: float,
    end_sec: float,
    output_mp4_path: Path,
    settings: AppSettings,
    progress_cb: ProgressCallback | None = None,
    log_cb: LogCallback | None = None,
    cancel_event: threading.Event | None = None,
    *,
    preloaded_info: dict | None = None,
    source_video_cache_path: Path | None = None,
) -> Path:
    """Download a specific time range ``[start_sec, end_sec]`` and normalize to MP4."""
    valid_url = validate_youtube_url(url)
    start = max(0.0, float(start_sec))
    end = float(end_sec)
    if end <= start:
        raise ValidationError(f"结束时间必须大于开始时间 ({start:.1f}s >= {end:.1f}s)")

    output_mp4_path.parent.mkdir(parents=True, exist_ok=True)
    if cancel_event is not None and cancel_event.is_set():
        raise TaskCancelledError("任务已取消")

    # Path 1: reuse locally cached full VOD video if already present
    if source_video_cache_path is not None and source_video_cache_path.exists() and source_video_cache_path.stat().st_size > 0:
        _cut_local_video_ffmpeg(
            source_video_cache_path,
            start,
            end,
            output_mp4_path,
            settings,
            progress_cb=progress_cb,
            log_cb=log_cb,
            cancel_event=cancel_event,
        )
        if progress_cb:
            progress_cb(100, f"{output_mp4_path.stem}.mp4 处理完成")
        if log_cb:
            log_cb(f"切片已生成: {output_mp4_path}")
        return output_mp4_path

    if progress_cb:
        progress_cb(2, f"正在解析 {output_mp4_path.stem} 视频流...")

    # Path 2: fast remote FFmpeg cut with real-time progress & JS-solved stream URLs
    try:
        info = preloaded_info or extract_clip_stream_info(valid_url, settings, log_cb=log_cb)
        _download_clip_direct_ffmpeg(
            info,
            start,
            end,
            output_mp4_path,
            settings,
            progress_cb=progress_cb,
            log_cb=log_cb,
            cancel_event=cancel_event,
        )
        if progress_cb:
            progress_cb(100, f"{output_mp4_path.stem}.mp4 处理完成")
        if log_cb:
            log_cb(f"切片已生成: {output_mp4_path}")
        return output_mp4_path
    except TaskCancelledError:
        raise
    except Exception as direct_exc:
        if source_video_cache_path is not None:
            if log_cb:
                log_cb(
                    f"直连切片未成功 ({direct_exc})，改为通过 yt-dlp 下载一次原视频缓存后本地切片..."
                )
            def _dl_prog(pct: int, msg: str) -> None:
                if progress_cb:
                    progress_cb(int(pct * 0.75), msg)

            download_source_video(
                valid_url,
                source_video_cache_path,
                settings,
                progress_cb=_dl_prog,
                log_cb=log_cb,
                cancel_event=cancel_event,
            )

            def _cut_prog(pct: int, msg: str) -> None:
                if progress_cb:
                    progress_cb(int(75 + pct * 0.25), msg)

            _cut_local_video_ffmpeg(
                source_video_cache_path,
                start,
                end,
                output_mp4_path,
                settings,
                progress_cb=_cut_prog,
                log_cb=log_cb,
                cancel_event=cancel_event,
            )
            if progress_cb:
                progress_cb(100, f"{output_mp4_path.stem}.mp4 处理完成")
            if log_cb:
                log_cb(f"切片已生成: {output_mp4_path}")
            return output_mp4_path

        if log_cb:
            log_cb(f"直连切片未成功，回退到 yt-dlp 下载模式: {direct_exc}")

    # Fallback: yt-dlp download_ranges + normalize_clip_mp4
    try:
        import yt_dlp
        from yt_dlp.utils import download_range_func
    except ImportError as exc:
        raise ExternalToolError("未安装 yt-dlp，请先安装项目依赖。") from exc

    tmp_prefix = f"_{output_mp4_path.stem}_raw_tmp"
    _cleanup_temp_prefix(output_mp4_path.parent, tmp_prefix)

    opts = _base_ydl_opts(settings, log_cb=log_cb)
    opts.update(
        {
            "format": "bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/best",
            "merge_output_format": "mp4",
            "download_ranges": download_range_func(None, [(start, end)]),
            "force_keyframes_at_cuts": True,
            "outtmpl": str(output_mp4_path.parent / f"{tmp_prefix}.%(ext)s"),
            "progress_hooks": [
                _make_progress_hook(progress_cb, cancel_event, f"正在下载 {output_mp4_path.stem}", 0, 82)
            ],
            "overwrites": True,
        }
    )

    if progress_cb:
        progress_cb(10, f"正在使用 yt-dlp 回退模式下载 {output_mp4_path.stem}（期间无实时百分比）...")
    if log_cb:
        log_cb(f"回退下载片段 {output_mp4_path.stem}: {start:.1f}s -> {end:.1f}s")

    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.download([valid_url])
    except TaskCancelledError:
        _cleanup_temp_prefix(output_mp4_path.parent, tmp_prefix)
        raise
    except Exception as exc:
        _cleanup_temp_prefix(output_mp4_path.parent, tmp_prefix)
        raise ExternalToolError(f"下载视频片段失败: {exc}") from exc

    if cancel_event is not None and cancel_event.is_set():
        _cleanup_temp_prefix(output_mp4_path.parent, tmp_prefix)
        raise TaskCancelledError("任务已取消")

    downloaded_candidates = [
        p
        for p in sorted(output_mp4_path.parent.glob(f"{tmp_prefix}.*"))
        if p.suffix.lower() in {".mp4", ".mkv", ".webm", ".mov"}
    ]
    if not downloaded_candidates:
        _cleanup_temp_prefix(output_mp4_path.parent, tmp_prefix)
        raise ExternalToolError("片段下载完成但未找到视频文件")

    raw_file = downloaded_candidates[0]
    if progress_cb:
        progress_cb(88, f"正在用 FFmpeg 处理 {output_mp4_path.stem}.mp4 ...")
    try:
        normalize_clip_mp4(raw_file, output_mp4_path, settings.ffmpeg_path)
    finally:
        _cleanup_temp_prefix(output_mp4_path.parent, tmp_prefix)

    if progress_cb:
        progress_cb(100, f"{output_mp4_path.stem}.mp4 处理完成")
    if log_cb:
        log_cb(f"切片已生成: {output_mp4_path}")
    return output_mp4_path
