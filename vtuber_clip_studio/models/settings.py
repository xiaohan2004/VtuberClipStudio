"""Application settings data model and API provider presets."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

API_PRESETS: dict[str, tuple[str, str]] = {
    "OpenAI": ("https://api.openai.com/v1", "gpt-4o-mini"),
    "DeepSeek": ("https://api.deepseek.com/v1", "deepseek-chat"),
    "Gemini OpenAI兼容": (
        "https://generativelanguage.googleapis.com/v1beta/openai/",
        "gemini-2.5-flash",
    ),
    "OpenRouter": ("https://openrouter.ai/api/v1", "openai/gpt-4o-mini"),
    "本地 Ollama": ("http://localhost:11434/v1", "qwen2.5:14b"),
    "自定义": ("", ""),
}

WHISPER_MODEL_SIZES = [
    "tiny",
    "base",
    "small",
    "medium",
    "large-v3-turbo",
    "large-v3",
]


@dataclass
class AppSettings:
    """User-configurable application settings.

    Note: ``api_key`` is kept in memory only. ``settings_store`` serializes it
    exclusively under ``api_key_encrypted`` using Windows DPAPI.
    """

    api_base_url: str = "https://api.openai.com/v1"
    api_model: str = "gpt-4o-mini"
    api_key: str = ""
    api_temperature: float = 0.3
    api_timeout_seconds: int = 120

    whisper_model_size: str = "small"
    whisper_device: str = "auto"  # auto | cuda | cpu
    whisper_compute_type: str = "auto"  # auto | float16 | int8_float16 | int8
    whisper_vad_filter: bool = True

    ffmpeg_path: str = ""
    yt_dlp_proxy: str = ""
    yt_dlp_cookies_browser: str = ""
    projects_dir: str = "projects"

    recommend_window_minutes: int = 5
    recommend_overlap_seconds: int = 30

    def to_storage_dict(self, api_key_encrypted: str) -> dict[str, Any]:
        return {
            "api_base_url": self.api_base_url.strip(),
            "api_model": self.api_model.strip(),
            "api_key_encrypted": api_key_encrypted,
            "api_temperature": float(self.api_temperature),
            "api_timeout_seconds": int(self.api_timeout_seconds),
            "whisper_model_size": self.whisper_model_size,
            "whisper_device": self.whisper_device,
            "whisper_compute_type": self.whisper_compute_type,
            "whisper_vad_filter": bool(self.whisper_vad_filter),
            "ffmpeg_path": self.ffmpeg_path.strip(),
            "yt_dlp_proxy": self.yt_dlp_proxy.strip(),
            "yt_dlp_cookies_browser": self.yt_dlp_cookies_browser.strip(),
            "projects_dir": self.projects_dir.strip() or "projects",
            "recommend_window_minutes": max(1, int(self.recommend_window_minutes)),
            "recommend_overlap_seconds": max(0, int(self.recommend_overlap_seconds)),
        }

    @classmethod
    def from_storage_dict(cls, data: dict[str, Any], api_key: str = "") -> "AppSettings":
        return cls(
            api_base_url=str(data.get("api_base_url", cls.api_base_url)).strip(),
            api_model=str(data.get("api_model", cls.api_model)).strip(),
            api_key=api_key,
            api_temperature=float(data.get("api_temperature", cls.api_temperature)),
            api_timeout_seconds=max(10, int(data.get("api_timeout_seconds", cls.api_timeout_seconds))),
            whisper_model_size=str(data.get("whisper_model_size", cls.whisper_model_size)),
            whisper_device=str(data.get("whisper_device", cls.whisper_device)),
            whisper_compute_type=str(data.get("whisper_compute_type", cls.whisper_compute_type)),
            whisper_vad_filter=bool(data.get("whisper_vad_filter", cls.whisper_vad_filter)),
            ffmpeg_path=str(data.get("ffmpeg_path", "")),
            yt_dlp_proxy=str(data.get("yt_dlp_proxy", "")),
            yt_dlp_cookies_browser=str(data.get("yt_dlp_cookies_browser", "")),
            projects_dir=str(data.get("projects_dir", "projects")) or "projects",
            recommend_window_minutes=max(1, int(data.get("recommend_window_minutes", 5))),
            recommend_overlap_seconds=max(0, int(data.get("recommend_overlap_seconds", 30))),
        )
