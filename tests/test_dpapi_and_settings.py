"""Tests for Windows DPAPI secret storage and settings persistence."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from vtuber_clip_studio.models.settings import AppSettings
from vtuber_clip_studio.storage.settings_store import load_settings, save_settings
from vtuber_clip_studio.utils.dpapi import decrypt_secret, encrypt_secret


def test_dpapi_round_trip() -> None:
    secret = "sk-test-secret-123456-你好"
    encrypted = encrypt_secret(secret)
    if sys.platform == "win32":
        assert encrypted.startswith("dpapi:")
    assert secret not in encrypted
    assert decrypt_secret(encrypted) == secret


def test_dpapi_empty_and_invalid() -> None:
    assert encrypt_secret("") == ""
    assert decrypt_secret("") == ""
    with pytest.raises(ValueError):
        decrypt_secret("dpapi:not-valid-base64!!!")
    with pytest.raises(ValueError):
        decrypt_secret("unknown:abc")


def test_settings_never_writes_plaintext_api_key(tmp_path: Path) -> None:
    settings_path = tmp_path / "config" / "settings.json"
    plain_key = "sk-super-secret-plaintext-key-xyz"
    settings = AppSettings(
        api_base_url="https://api.deepseek.com/v1",
        api_model="deepseek-chat",
        api_key=plain_key,
        whisper_model_size="medium",
    )
    save_settings(settings, settings_path)

    raw_text = settings_path.read_text(encoding="utf-8")
    assert plain_key not in raw_text
    raw_json = json.loads(raw_text)
    assert "api_key" not in raw_json
    assert raw_json["api_key_encrypted"]

    loaded = load_settings(settings_path)
    assert loaded.api_key == plain_key
    assert loaded.api_base_url == "https://api.deepseek.com/v1"
    assert loaded.api_model == "deepseek-chat"
    assert loaded.whisper_model_size == "medium"


def test_load_missing_or_corrupt_settings_returns_defaults(tmp_path: Path) -> None:
    missing = tmp_path / "missing.json"
    assert load_settings(missing).api_model == AppSettings().api_model

    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("{invalid json", encoding="utf-8")
    assert load_settings(corrupt).api_model == AppSettings().api_model
