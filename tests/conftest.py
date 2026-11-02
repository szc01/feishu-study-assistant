from __future__ import annotations

import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config

from app.config import get_settings

PROJECT_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _clear_settings_cache() -> Iterator[None]:
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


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
def migrated_database(
    sqlite_database: tuple[str, Path],
    alembic_config: Config,
) -> tuple[str, Path]:
    command.upgrade(alembic_config, "head")
    return sqlite_database
