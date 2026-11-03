from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.exc import OperationalError

from app.db.engine import create_engine_from_url
from app.db.session import Database, DatabaseNotWritableError


class FakeCursor:
    def fetchone(self) -> tuple[int]:
        return (0,)


class FakeConnection:
    def __init__(self, error: BaseException | None = None) -> None:
        self.error = error
        self.statements: list[str] = []
        self.rollbacks = 0
        self.closed = 0

    def execute(self, statement: str) -> FakeCursor:
        self.statements.append(statement)
        if self.error is not None:
            raise self.error
        return FakeCursor()

    def rollback(self) -> None:
        self.rollbacks += 1

    def close(self) -> None:
        self.closed += 1


class FakeEngine:
    def __init__(
        self,
        connection: FakeConnection | None = None,
        error: BaseException | None = None,
    ) -> None:
        self.connection = connection
        self.error = error

    def raw_connection(self) -> FakeConnection:
        if self.error is not None:
            raise self.error
        assert self.connection is not None
        return self.connection


def _database(engine: object) -> Database:
    database = object.__new__(Database)
    database.engine = engine
    return database


def test_verify_writable_uses_immediate_transaction_and_rolls_back() -> None:
    connection = FakeConnection()

    _database(FakeEngine(connection)).verify_writable()

    assert connection.statements == [
        "BEGIN IMMEDIATE",
        "PRAGMA user_version",
        "PRAGMA user_version = 0",
    ]
    assert connection.rollbacks == 1
    assert connection.closed == 1


def test_verify_writable_maps_readonly_error_to_fixed_message() -> None:
    raw_error = sqlite3.OperationalError(
        "attempt to write a readonly database: /private/study.db"
    )
    connection = FakeConnection(error=raw_error)

    with pytest.raises(DatabaseNotWritableError) as captured:
        _database(FakeEngine(connection)).verify_writable()

    message = str(captured.value)
    assert message == "数据库不可写"
    assert "readonly" not in message
    assert "/private/study.db" not in message
    assert connection.rollbacks == 1
    assert connection.closed == 1


def test_verify_writable_maps_sqlalchemy_error_to_fixed_message() -> None:
    raw_error = OperationalError(
        "BEGIN IMMEDIATE",
        {},
        Exception("readonly database /private/study.db"),
    )
    connection = FakeConnection(error=raw_error)

    with pytest.raises(DatabaseNotWritableError) as captured:
        _database(FakeEngine(connection)).verify_writable()

    message = str(captured.value)
    assert message == "数据库不可写"
    assert "readonly" not in message
    assert connection.closed == 1


def test_verify_writable_closes_connection_when_raw_connection_fails() -> None:
    with pytest.raises(DatabaseNotWritableError) as captured:
        _database(
            FakeEngine(error=sqlite3.OperationalError("unable to open"))
        ).verify_writable()

    assert str(captured.value) == "数据库不可写"


def test_verify_writable_accepts_real_writable_database(
    sqlite_database: tuple[str, Path],
) -> None:
    database_url, _ = sqlite_database
    database = Database(create_engine_from_url(database_url))
    try:
        database.verify_writable()
    finally:
        database.dispose()


@pytest.mark.skipif(
    os.name != "posix" or getattr(os, "geteuid", lambda: 1)() == 0,
    reason="需要非 root 的 POSIX 文件权限",
)
def test_verify_writable_rejects_read_only_database(tmp_path: Path) -> None:
    database_path = tmp_path / "readonly.db"
    connection = sqlite3.connect(database_path)
    try:
        connection.execute("CREATE TABLE probe (id INTEGER)")
        connection.execute("PRAGMA journal_mode=DELETE")
        connection.commit()
    finally:
        connection.close()
    os.chmod(database_path, 0o400)
    database = Database(create_engine_from_url(f"sqlite:///{database_path}"))
    try:
        with pytest.raises(DatabaseNotWritableError) as captured:
            database.verify_writable()
    finally:
        database.dispose()
        os.chmod(database_path, 0o600)

    assert str(captured.value) == "数据库不可写"


def test_verify_writable_does_not_block_follow_up_writes(
    sqlite_database: tuple[str, Path],
) -> None:
    database_url, _ = sqlite_database
    engine = create_engine_from_url(database_url)
    database = Database(engine)
    try:
        database.verify_writable()
        with engine.begin() as connection:
            connection.exec_driver_sql("CREATE TABLE probe (id INTEGER)")
            connection.exec_driver_sql("INSERT INTO probe (id) VALUES (1)")
    finally:
        database.dispose()


def test_verify_writable_error_does_not_include_original_exception(
    caplog: pytest.LogCaptureFixture,
) -> None:
    connection: Any = FakeConnection(
        error=sqlite3.OperationalError("attempt to write a readonly database")
    )

    with caplog.at_level("DEBUG"), pytest.raises(DatabaseNotWritableError):
        _database(FakeEngine(connection)).verify_writable()

    assert "readonly" not in caplog.text
