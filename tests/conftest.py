from __future__ import annotations

import logging
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory

from app.config import get_settings

PROJECT_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _clear_settings_cache() -> Iterator[None]:
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture(autouse=True)
def _restore_logging_state() -> Iterator[None]:
    app_logger = logging.getLogger("app")
    root_logger = logging.getLogger()
    previous_app_level = app_logger.level
    previous_root_level = root_logger.level
    previous_root_handlers = list(root_logger.handlers)
    yield
    app_logger.setLevel(previous_app_level)
    root_logger.setLevel(previous_root_level)
    root_logger.handlers[:] = previous_root_handlers


@pytest.fixture
def temp_directory() -> Iterator[Path]:
    with tempfile.TemporaryDirectory(prefix="study-assistant-test-") as directory:
        yield Path(directory)


@pytest.fixture
def sqlite_database(temp_directory: Path) -> Iterator[tuple[str, Path]]:
    database_path = temp_directory / "study-test.db"
    database_url = f"sqlite:///{database_path.as_posix()}"
    yield database_url, database_path
    for suffix in ("", "-wal", "-shm"):
        Path(f"{database_path}{suffix}").unlink(missing_ok=True)


@pytest.fixture
def alembic_config(sqlite_database: tuple[str, Path]) -> Config:
    database_url, _ = sqlite_database
    config = Config(str(PROJECT_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(PROJECT_ROOT / "alembic"))
    config.attributes["database_url"] = database_url
    return config


@pytest.fixture
def alembic_head(alembic_config: Config) -> str:
    head = ScriptDirectory.from_config(alembic_config).get_current_head()
    assert head is not None
    return head


@pytest.fixture
def migrated_database(
    sqlite_database: tuple[str, Path],
    alembic_config: Config,
) -> tuple[str, Path]:
    command.upgrade(alembic_config, "head")
    return sqlite_database
