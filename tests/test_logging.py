from __future__ import annotations

import logging
from pathlib import Path

import pytest

from app.config import Settings
from app.factory import create_app


def _settings(temp_directory: Path, log_level: str) -> Settings:
    database_path = temp_directory / "logging.db"
    return Settings(
        _env_file=None,
        database_url=f"sqlite:///{database_path.as_posix()}",
        log_level=log_level,
    )


@pytest.mark.parametrize(
    ("configured_level", "expected_level"),
    [("DEBUG", logging.DEBUG), ("WARNING", logging.WARNING)],
)
def test_log_level_is_applied(
    temp_directory: Path,
    configured_level: str,
    expected_level: int,
) -> None:
    application = create_app(_settings(temp_directory, configured_level))

    try:
        assert logging.getLogger("app").level == expected_level
        assert logging.getLogger("app").getEffectiveLevel() == expected_level
        assert logging.getLogger("app.api.health").getEffectiveLevel() == expected_level
    finally:
        application.state.database.dispose()


def test_log_level_can_be_applied_repeatedly(temp_directory: Path) -> None:
    debug_app = create_app(_settings(temp_directory, "DEBUG"))
    try:
        assert logging.getLogger("app").getEffectiveLevel() == logging.DEBUG
    finally:
        debug_app.state.database.dispose()

    warning_app = create_app(_settings(temp_directory, "WARNING"))
    try:
        assert logging.getLogger("app").getEffectiveLevel() == logging.WARNING
    finally:
        warning_app.state.database.dispose()


def test_logging_configuration_keeps_pytest_capture(
    temp_directory: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    application = create_app(_settings(temp_directory, "DEBUG"))

    try:
        with caplog.at_level(logging.DEBUG):
            logging.getLogger("app.test_capture").debug("捕获测试日志")
        assert "捕获测试日志" in caplog.text
    finally:
        application.state.database.dispose()
