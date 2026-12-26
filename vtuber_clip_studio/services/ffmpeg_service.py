"""FFmpeg / ffprobe discovery and media processing helpers."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from vtuber_clip_studio.services.errors import ExternalToolError


def subprocess_kwargs() -> dict:
    """Return subprocess keyword args suppressing console flashes on Windows."""
    if sys.platform == "win32":
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {}


def find_ffmpeg(configured_path: str = "") -> str | None:
    """Locate ``ffmpeg`` from configured path, PATH, or common Windows directories."""
    if configured_path:
        p = Path(configured_path.strip().strip('"'))
        if p.is_file():
            return str(p)
        if p.is_dir():
            for name in ("ffmpeg.exe", "ffmpeg"):
                cand = p / name
                if cand.is_file():
                    return str(cand)

    on_path = shutil.which("ffmpeg")
    if on_path:
        return on_path

    if sys.platform == "win32":
        candidates = [
            Path(r"C:\ffmpeg\bin\ffmpeg.exe"),
            Path(r"C:\Program Files\ffmpeg\bin\ffmpeg.exe"),
        ]
        for cand in candidates:
            if cand.is_file():
                return str(cand)
    return None


def find_ffprobe(ffmpeg_path: str = "") -> str | None:
    """Locate ``ffprobe`` adjacent to ``ffmpeg`` or on PATH."""
    resolved_ffmpeg = find_ffmpeg(ffmpeg_path)
    if resolved_ffmpeg:
        ff_dir = Path(resolved_ffmpeg).parent
        for name in ("ffprobe.exe", "ffprobe"):
            cand = ff_dir / name
            if cand.is_file():
                return str(cand)
    return shutil.which("ffprobe")


def _require_ffmpeg(configured_path: str = "") -> str:
    ffmpeg = find_ffmpeg(configured_path)
    if not ffmpeg:
        raise ExternalToolError(
            "未检测到 FFmpeg。请确认 FFmpeg 已加入系统 PATH，或在「设置」中指定 ffmpeg.exe 路径。"
        )
    return ffmpeg


def probe_media_streams(media_path: Path, ffmpeg_path: str = "") -> dict:
    """Return ffprobe JSON format + stream info for ``media_path``."""
    ffprobe = find_ffprobe(ffmpeg_path)
    if not ffprobe:
        return {}
    cmd = [
        ffprobe,
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(media_path),
    ]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        **subprocess_kwargs(),
    )
    if proc.returncode != 0:
        return {}
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError:
        return {}


def get_media_duration(media_path: Path, ffmpeg_path: str = "") -> float:
    """Return media duration in seconds via ffprobe (0.0 if unavailable)."""
    info = probe_media_streams(media_path, ffmpeg_path)
    fmt = info.get("format") or {}
    try:
        return max(0.0, float(fmt.get("duration") or 0.0))
    except (TypeError, ValueError):
        return 0.0


def extract_wav_16k(input_path: Path, output_wav_path: Path, ffmpeg_path: str = "") -> Path:
    """Extract 16kHz mono PCM WAV for reliable Whisper ingestion."""
    ffmpeg = _require_ffmpeg(ffmpeg_path)
    output_wav_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg,
        "-y",
        "-i",
        str(input_path),
        "-vn",
        "-acodec",
        "pcm_s16le",
        "-ar",
        "16000",
        "-ac",
        "1",
        str(output_wav_path),
    ]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        **subprocess_kwargs(),
    )
    if proc.returncode != 0 or not output_wav_path.exists():
        detail = (proc.stderr or proc.stdout or "").strip()[-400:]
        raise ExternalToolError(f"FFmpeg 提取音频失败: {detail}")
    return output_wav_path


def normalize_clip_mp4(
    input_path: Path,
    output_path: Path,
    ffmpeg_path: str = "",
) -> Path:
    """Normalize a downloaded clip into a clean, faststart MP4 file.

    Uses stream copy when video is H.264 and audio is AAC; otherwise transcodes
    to ``libx264`` + ``aac`` for broad editing-software compatibility.
    """
    ffmpeg = _require_ffmpeg(ffmpeg_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_output = output_path.with_suffix(".norm.tmp.mp4")
    if tmp_output.exists():
        tmp_output.unlink()

    info = probe_media_streams(input_path, ffmpeg_path)
    video_codec = ""
    audio_codec = ""
    for stream in info.get("streams") or []:
        stype = stream.get("codec_type")
        if stype == "video" and not video_codec:
            video_codec = str(stream.get("codec_name") or "").lower()
        elif stype == "audio" and not audio_codec:
            audio_codec = str(stream.get("codec_name") or "").lower()

    can_copy = video_codec == "h264" and audio_codec in {"aac", ""}

    if can_copy:
        cmd = [
            ffmpeg,
            "-y",
            "-i",
            str(input_path),
            "-c",
            "copy",
            "-movflags",
            "+faststart",
            "-avoid_negative_ts",
            "make_zero",
            str(tmp_output),
        ]
    else:
        cmd = [
            ffmpeg,
            "-y",
            "-i",
            str(input_path),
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
            str(tmp_output),
        ]

    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        **subprocess_kwargs(),
    )
    if proc.returncode != 0 or not tmp_output.exists():
        if can_copy:
            # Fallback to transcode if remux fails on odd cut boundaries
            cmd = [
                ffmpeg,
                "-y",
                "-i",
                str(input_path),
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
                str(tmp_output),
            ]
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                **subprocess_kwargs(),
            )
        if proc.returncode != 0 or not tmp_output.exists():
            detail = (proc.stderr or proc.stdout or "").strip()[-400:]
            raise ExternalToolError(f"FFmpeg 封装 MP4 失败: {detail}")

    os.replace(tmp_output, output_path)
    return output_path
