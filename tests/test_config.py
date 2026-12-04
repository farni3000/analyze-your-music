from __future__ import annotations

import pytest

from src.config import load_config


def _clear_lastfm(monkeypatch) -> None:
    for key in (
        "LASTFM_API_KEY",
        "LASTFM_USERNAME",
        "LASTFM_DATA_SOURCE",
        "LASTFM_PROFILE_DIR",
        "EMAIL_ENABLED",
        "LLM_ENABLED",
    ):
        monkeypatch.delenv(key, raising=False)


def test_web_source_does_not_require_api_key(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    _clear_lastfm(monkeypatch)
    monkeypatch.setenv("LASTFM_USERNAME", "der_farni")
    monkeypatch.setenv("LASTFM_DATA_SOURCE", "web")
    config = load_config()
    assert config.lastfm_data_source == "web"
    assert config.recommendations_enabled is False
    assert config.lastfm_timestamp_offset_minutes == -60


def test_api_source_requires_api_key(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    _clear_lastfm(monkeypatch)
    monkeypatch.setenv("LASTFM_USERNAME", "der_farni")
    monkeypatch.setenv("LASTFM_DATA_SOURCE", "api")
    with pytest.raises(ValueError, match="LASTFM_API_KEY"):
        load_config()


def test_invalid_data_source_is_rejected(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    _clear_lastfm(monkeypatch)
    monkeypatch.setenv("LASTFM_USERNAME", "der_farni")
    monkeypatch.setenv("LASTFM_DATA_SOURCE", "browser")
    with pytest.raises(ValueError, match="LASTFM_DATA_SOURCE"):
        load_config()
