"""Settings persistence using Windows DPAPI for API key encryption."""

from __future__ import annotations

import logging
from pathlib import Path

from vtuber_clip_studio.models.settings import AppSettings
from vtuber_clip_studio.paths import get_settings_path
from vtuber_clip_studio.storage.json_store import read_json, write_json_atomic
from vtuber_clip_studio.utils.dpapi import decrypt_secret, encrypt_secret

logger = logging.getLogger(__name__)


def load_settings(settings_path: Path | None = None) -> AppSettings:
    """Load application settings from disk, returning defaults if missing or corrupt."""
    path = settings_path or get_settings_path()
    if not path.exists():
        return AppSettings()

    try:
        data = read_json(path)
    except Exception as exc:
        logger.warning("Failed to read settings from %s: %s", path, exc)
        return AppSettings()

    if not isinstance(data, dict):
        return AppSettings()

    api_key = ""
    encrypted = str(data.get("api_key_encrypted", "") or "")
    if encrypted:
        try:
            api_key = decrypt_secret(encrypted)
        except Exception as exc:
            logger.warning("Failed to decrypt saved API key: %s", exc)
            api_key = ""

    return AppSettings.from_storage_dict(data, api_key=api_key)


def save_settings(settings: AppSettings, settings_path: Path | None = None) -> Path:
    """Save application settings to disk without ever storing plaintext API keys."""
    path = settings_path or get_settings_path()
    encrypted = encrypt_secret(settings.api_key) if settings.api_key else ""
    payload = settings.to_storage_dict(api_key_encrypted=encrypted)
    # Double-check invariant: plaintext key must never be serialized.
    payload.pop("api_key", None)
    write_json_atomic(path, payload)
    return path
