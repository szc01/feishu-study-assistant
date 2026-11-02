from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from app.config import Settings

_DATABASE_URL = "sqlite:///feishu-config-test.db"
_SECRET = "feishu-app-secret-value"


def _settings(**overrides: object) -> Settings:
    return Settings(_env_file=None, database_url=_DATABASE_URL, **overrides)


def test_feishu_is_disabled_by_default() -> None:
    settings = _settings()

    assert settings.feishu_enabled is False
    assert settings.feishu_app_id is None
    assert settings.feishu_app_secret is None


def test_blank_feishu_values_are_normalized_to_none() -> None:
    settings = _settings(
        feishu_app_id="   ",
        feishu_app_secret="   ",
    )

    assert settings.feishu_app_id is None
    assert settings.feishu_app_secret is None


def test_enabled_feishu_accepts_app_id_and_secret() -> None:
    settings = _settings(
        feishu_enabled=True,
        feishu_app_id="cli_test_app",
        feishu_app_secret=_SECRET,
    )

    assert settings.feishu_enabled is True
    assert settings.feishu_app_id == "cli_test_app"
    assert settings.feishu_app_secret is not None
    assert settings.feishu_app_secret.get_secret_value() == _SECRET


def test_enabled_feishu_requires_app_id() -> None:
    with pytest.raises(ValidationError) as exc_info:
        _settings(feishu_enabled=True, feishu_app_secret=_SECRET)

    assert "FEISHU_APP_ID" in str(exc_info.value)
    assert _SECRET not in str(exc_info.value)


def test_enabled_feishu_requires_app_secret() -> None:
    with pytest.raises(ValidationError) as exc_info:
        _settings(feishu_enabled=True, feishu_app_id="cli_test_app")

    assert "FEISHU_APP_SECRET" in str(exc_info.value)


def test_enabled_feishu_with_blank_values_is_rejected() -> None:
    with pytest.raises(ValidationError):
        _settings(feishu_enabled=True, feishu_app_id="  ", feishu_app_secret="  ")


def test_feishu_secret_is_hidden_from_repr_and_str() -> None:
    settings = _settings(
        feishu_enabled=True,
        feishu_app_id="cli_test_app",
        feishu_app_secret=_SECRET,
    )

    assert _SECRET not in repr(settings)
    assert _SECRET not in str(settings)
    assert _SECRET not in repr(settings.feishu_app_secret)


def test_feishu_values_are_read_from_environment(
    temp_directory: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(temp_directory)
    monkeypatch.setenv("DATABASE_URL", _DATABASE_URL)
    monkeypatch.setenv("FEISHU_ENABLED", "true")
    monkeypatch.setenv("FEISHU_APP_ID", "cli_from_env")
    monkeypatch.setenv("FEISHU_APP_SECRET", _SECRET)

    settings = Settings()

    assert settings.feishu_enabled is True
    assert settings.feishu_app_id == "cli_from_env"
    assert settings.feishu_app_secret is not None
    assert settings.feishu_app_secret.get_secret_value() == _SECRET
