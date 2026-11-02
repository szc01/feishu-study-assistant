from __future__ import annotations

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from sqlalchemy import Engine

from app.db.engine import SQLITE_BUSY_TIMEOUT_MS, create_engine_from_url


@pytest.fixture
def engine(sqlite_database: tuple[str, Path]) -> Iterator[Engine]:
    database_url, _ = sqlite_database
    database_engine = create_engine_from_url(database_url)
    yield database_engine
    database_engine.dispose()


def _select_one(engine: Engine) -> int:
    with engine.connect() as connection:
        return int(connection.exec_driver_sql("SELECT 1").scalar_one())


def test_sqlite_pragmas_are_applied(engine: Engine) -> None:
    with engine.connect() as connection:
        journal_mode = connection.exec_driver_sql("PRAGMA journal_mode").scalar_one()
        foreign_keys = connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one()
        busy_timeout = connection.exec_driver_sql("PRAGMA busy_timeout").scalar_one()

    assert str(journal_mode).lower() == "wal"
    assert foreign_keys == 1
    assert busy_timeout == SQLITE_BUSY_TIMEOUT_MS


def test_engine_can_be_used_from_multiple_threads(engine: Engine) -> None:
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(_select_one, [engine, engine]))

    assert results == [1, 1]
