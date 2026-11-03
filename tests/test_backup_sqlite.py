from __future__ import annotations

import os
import re
import sqlite3
import stat
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from scripts import backup_sqlite

_SENTINEL = "sentinel-study-content-never-print"
_TIMESTAMP_FORMAT = "%Y%m%dT%H%M%S%fZ"
_BACKUP_NAME = re.compile(r"study-assistant-\d{8}T\d{12}Z\.db")


def _create_tables(
    connection: sqlite3.Connection,
    *,
    missing_table: str | None = None,
) -> None:
    for table in sorted(backup_sqlite.KEY_TABLES):
        if table == missing_table:
            continue
        connection.execute(
            f"CREATE TABLE {table} (id INTEGER PRIMARY KEY, payload TEXT)"
        )


def _create_source(
    path: Path,
    *,
    missing_table: str | None = None,
) -> None:
    with closing(sqlite3.connect(path)) as connection:
        _create_tables(connection, missing_table=missing_table)
        connection.execute("INSERT INTO users (payload) VALUES (?)", (_SENTINEL,))
        connection.commit()


def _backup_files(backup_dir: Path) -> list[Path]:
    return sorted(backup_dir.glob("study-assistant-*.db"))


def _captured(capsys: pytest.CaptureFixture[str]) -> str:
    captured = capsys.readouterr()
    return captured.out + captured.err


def test_backup_creates_verified_copy(
    temp_directory: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source = temp_directory / "study.db"
    backup_dir = temp_directory / "backups"
    _create_source(source)

    result = backup_sqlite.main(
        [
            "--source",
            str(source),
            "--backup-dir",
            str(backup_dir),
        ]
    )

    assert result == 0
    backups = _backup_files(backup_dir)
    assert len(backups) == 1
    assert _BACKUP_NAME.fullmatch(backups[0].name)
    with closing(sqlite3.connect(backups[0])) as connection:
        assert connection.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert connection.execute("SELECT payload FROM users").fetchone() == (
            _SENTINEL,
        )
    assert not list(backup_dir.glob(".*.tmp*"))
    assert "OK 备份完成" in _captured(capsys)


@pytest.mark.skipif(os.name != "posix", reason="POSIX 权限位")
def test_backup_directory_and_file_permissions_are_restricted(
    temp_directory: Path,
) -> None:
    source = temp_directory / "study.db"
    backup_dir = temp_directory / "backups"
    _create_source(source)

    result = backup_sqlite.main(
        [
            "--source",
            str(source),
            "--backup-dir",
            str(backup_dir),
        ]
    )

    assert result == 0
    backups = _backup_files(backup_dir)
    assert len(backups) == 1
    assert stat.S_IMODE(backup_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(backups[0].stat().st_mode) == 0o600


@pytest.mark.skipif(os.name != "posix", reason="POSIX 权限位")
def test_existing_backup_directory_is_tightened(temp_directory: Path) -> None:
    source = temp_directory / "study.db"
    backup_dir = temp_directory / "backups"
    backup_dir.mkdir()
    os.chmod(backup_dir, 0o755)
    _create_source(source)

    result = backup_sqlite.main(
        [
            "--source",
            str(source),
            "--backup-dir",
            str(backup_dir),
        ]
    )

    assert result == 0
    assert stat.S_IMODE(backup_dir.stat().st_mode) == 0o700


@pytest.mark.skipif(os.name != "posix", reason="POSIX 权限位")
def test_temp_backup_file_is_private_before_copy(
    temp_directory: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = temp_directory / "study.db"
    backup_dir = temp_directory / "backups"
    _create_source(source)
    modes: list[int] = []
    original_copy = backup_sqlite._copy_database

    def recording_copy(source_path: Path, target_path: Path) -> None:
        modes.append(stat.S_IMODE(target_path.stat().st_mode))
        original_copy(source_path, target_path)

    monkeypatch.setattr(backup_sqlite, "_copy_database", recording_copy)

    result = backup_sqlite.main(
        [
            "--source",
            str(source),
            "--backup-dir",
            str(backup_dir),
        ]
    )

    assert result == 0
    assert modes == [0o600]


def test_failure_path_restores_previous_umask(
    temp_directory: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source = temp_directory / "missing.db"
    backup_dir = temp_directory / "backups"
    calls: list[int] = []
    state = {"value": 0o022}

    def fake_umask(mask: int) -> int:
        calls.append(mask)
        previous = state["value"]
        state["value"] = mask
        return previous

    monkeypatch.setattr(backup_sqlite.os, "umask", fake_umask)

    assert (
        backup_sqlite.main(
            [
                "--source",
                str(source),
                "--backup-dir",
                str(backup_dir),
            ]
        )
        == 1
    )

    assert calls == [0o077, 0o022]
    assert state["value"] == 0o022
    assert "备份失败：源数据库不存在" in _captured(capsys)


@pytest.mark.skipif(os.name != "posix", reason="POSIX umask")
def test_failure_path_restores_real_umask(
    temp_directory: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source = temp_directory / "missing.db"
    backup_dir = temp_directory / "backups"
    previous = os.umask(0o022)
    try:
        assert (
            backup_sqlite.main(
                [
                    "--source",
                    str(source),
                    "--backup-dir",
                    str(backup_dir),
                ]
            )
            == 1
        )
        current = os.umask(0o022)
        assert current == 0o022
    finally:
        os.umask(previous)
    assert "备份失败：源数据库不存在" in _captured(capsys)


def test_backup_fails_when_directory_permissions_cannot_be_set(
    temp_directory: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source = temp_directory / "study.db"
    backup_dir = temp_directory / "backups"
    _create_source(source)

    def deny_chmod(_path: object, _mode: int) -> None:
        raise OSError("permission denied")

    monkeypatch.setattr(backup_sqlite.os, "chmod", deny_chmod)

    result = backup_sqlite.main(
        [
            "--source",
            str(source),
            "--backup-dir",
            str(backup_dir),
        ]
    )

    assert result == 1
    output = _captured(capsys)
    assert "备份失败：备份目录权限设置失败" in output
    assert str(backup_dir) not in output
    assert "permission denied" not in output


def test_backup_includes_committed_wal_data(temp_directory: Path) -> None:
    source = temp_directory / "study.db"
    backup_dir = temp_directory / "backups"
    backup_dir.mkdir()
    connection = sqlite3.connect(source)
    try:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA wal_autocheckpoint=0")
        _create_tables(connection)
        connection.execute("INSERT INTO users (payload) VALUES (?)", (_SENTINEL,))
        connection.commit()

        wal_path = Path(f"{source}-wal")
        assert wal_path.is_file()
        assert wal_path.stat().st_size > 0

        result = backup_sqlite.main(
            [
                "--source",
                str(source),
                "--backup-dir",
                str(backup_dir),
            ]
        )
    finally:
        connection.close()

    assert result == 0
    backups = _backup_files(backup_dir)
    assert len(backups) == 1
    with closing(sqlite3.connect(backups[0])) as backup_connection:
        assert backup_connection.execute(
            "SELECT payload FROM users"
        ).fetchone() == (_SENTINEL,)
        assert backup_connection.execute(
            "PRAGMA integrity_check"
        ).fetchone() == ("ok",)


def test_backup_removes_temp_file_when_integrity_check_fails(
    temp_directory: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source = temp_directory / "study.db"
    backup_dir = temp_directory / "backups"
    _create_source(source)
    monkeypatch.setattr(
        backup_sqlite,
        "_integrity_ok",
        lambda _connection: False,
    )

    result = backup_sqlite.main(
        [
            "--source",
            str(source),
            "--backup-dir",
            str(backup_dir),
        ]
    )

    assert result == 1
    assert list(backup_dir.iterdir()) == []
    output = _captured(capsys)
    assert "备份失败：完整性校验未通过" in output
    assert _SENTINEL not in output


def test_backup_fails_when_key_table_is_missing(
    temp_directory: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source = temp_directory / "study.db"
    backup_dir = temp_directory / "backups"
    _create_source(source, missing_table="reminders")

    result = backup_sqlite.main(
        [
            "--source",
            str(source),
            "--backup-dir",
            str(backup_dir),
        ]
    )

    assert result == 1
    assert list(backup_dir.iterdir()) == []
    output = _captured(capsys)
    assert "备份失败：备份缺少关键表" in output
    assert _SENTINEL not in output


def test_retention_only_deletes_matching_expired_backups(
    temp_directory: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = temp_directory / "study.db"
    backup_dir = temp_directory / "backups"
    backup_dir.mkdir()
    _create_source(source)
    now = datetime(2026, 11, 3, 12, 0, tzinfo=UTC)
    old_timestamp = (now - timedelta(days=20)).strftime(_TIMESTAMP_FORMAT)
    old_backup = backup_dir / f"study-assistant-{old_timestamp}.db"
    other_prefix = backup_dir / f"other-{old_timestamp}.db"
    unknown = backup_dir / "study-assistant-notes.txt"
    for path in (old_backup, other_prefix, unknown):
        path.write_text("unknown file", encoding="utf-8")
    monkeypatch.setattr(backup_sqlite, "_utc_now", lambda: now)

    result = backup_sqlite.main(
        [
            "--source",
            str(source),
            "--backup-dir",
            str(backup_dir),
        ]
    )

    assert result == 0
    assert not old_backup.exists()
    assert other_prefix.exists()
    assert unknown.exists()
    backups = _backup_files(backup_dir)
    assert len(backups) == 1
    assert backups[0].name == f"study-assistant-{now.strftime(_TIMESTAMP_FORMAT)}.db"
    assert not list(backup_dir.glob(".*.tmp*"))


def test_missing_source_fails_with_fixed_message(
    temp_directory: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source = temp_directory / "missing.db"
    backup_dir = temp_directory / "backups"

    result = backup_sqlite.main(
        [
            "--source",
            str(source),
            "--backup-dir",
            str(backup_dir),
        ]
    )

    assert result == 1
    assert not backup_dir.exists()
    output = _captured(capsys)
    assert "备份失败：源数据库不存在" in output
    assert str(source) not in output


def test_backup_preserves_real_migrated_database(
    migrated_database: tuple[str, Path],
    temp_directory: Path,
    alembic_head: str,
) -> None:
    _, database_path = migrated_database
    backup_dir = temp_directory / "backups"

    result = backup_sqlite.main(
        [
            "--source",
            str(database_path),
            "--backup-dir",
            str(backup_dir),
        ]
    )

    assert result == 0
    backups = _backup_files(backup_dir)
    assert len(backups) == 1
    with closing(sqlite3.connect(backups[0])) as connection:
        revision = connection.execute("SELECT version_num FROM alembic_version")
        assert revision.fetchone() == (alembic_head,)
        tables = {
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
    assert backup_sqlite.KEY_TABLES.issubset(tables)
