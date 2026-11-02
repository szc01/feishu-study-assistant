from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from app.config import Settings, get_settings
from app.factory import create_app


def test_missing_database_url_refuses_startup(
    temp_directory: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(temp_directory)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    get_settings.cache_clear()

    with pytest.raises(ValidationError):
        create_app()


def test_blank_database_url_is_rejected() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, database_url="   ")


def test_settings_read_values_from_environment(
    temp_directory: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(temp_directory)
    monkeypatch.setenv("DATABASE_URL", "sqlite:///from-env.db")
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")

    settings = Settings(_env_file=None)

    assert settings.database_url == "sqlite:///from-env.db"
    assert settings.app_env == "test"
    assert settings.log_level == "DEBUG"


def test_create_app_accepts_injected_settings(temp_directory: Path) -> None:
    settings = Settings(
        _env_file=None,
        database_url=f"sqlite:///{(temp_directory / 'injected.db').as_posix()}",
        app_env="test",
    )

    app = create_app(settings)

    assert app.state.settings is settings
    app.state.database.dispose()
