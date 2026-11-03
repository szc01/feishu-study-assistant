from __future__ import annotations

import argparse
import os
import re
import sqlite3
import sys
from collections.abc import Sequence
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

KEY_TABLES = frozenset(
    {
        "users",
        "sources",
        "cards",
        "review_logs",
        "review_sessions",
        "processed_events",
        "reminders",
        "alembic_version",
    }
)
_TIMESTAMP_FORMAT = "%Y%m%dT%H%M%S%fZ"


class BackupError(RuntimeError):
    pass


def _non_negative_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("必须是非负整数") from None
    if parsed < 0:
        raise argparse.ArgumentTypeError("必须是非负整数")
    return parsed


def _safe_prefix(value: str) -> str:
    if not value or value in {".", ".."} or "/" in value or "\\" in value:
        raise argparse.ArgumentTypeError("只能使用不含路径分隔符的文件名前缀")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.backup_sqlite",
        description="使用 SQLite 在线备份 API 创建一致性备份并清理过期备份。",
    )
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--backup-dir", required=True, type=Path)
    parser.add_argument("--retention-days", type=_non_negative_int, default=14)
    parser.add_argument("--prefix", type=_safe_prefix, default="study-assistant")
    return parser


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _integrity_ok(connection: sqlite3.Connection) -> bool:
    rows = connection.execute("PRAGMA integrity_check").fetchall()
    return rows == [("ok",)]


def _has_required_tables(connection: sqlite3.Connection) -> bool:
    rows = connection.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'"
    ).fetchall()
    return KEY_TABLES.issubset({str(row[0]) for row in rows})


def _copy_database(source: Path, target: Path) -> None:
    try:
        with (
            closing(sqlite3.connect(source, timeout=30)) as source_connection,
            closing(sqlite3.connect(target, timeout=30)) as target_connection,
        ):
            source_connection.backup(target_connection)
            target_connection.execute("PRAGMA journal_mode=DELETE")
            target_connection.commit()
            if not _integrity_ok(target_connection):
                raise BackupError("完整性校验未通过")
            if not _has_required_tables(target_connection):
                raise BackupError("备份缺少关键表")
    except BackupError:
        raise
    except sqlite3.Error:
        raise BackupError("SQLite 操作失败") from None
    except OSError:
        raise BackupError("文件操作失败") from None


def _remove_files(path: Path) -> None:
    for suffix in ("", "-wal", "-shm", "-journal"):
        Path(f"{path}{suffix}").unlink(missing_ok=True)


def _retention_cutoff(now: datetime, retention_days: int) -> datetime:
    return now - timedelta(days=retention_days)


def _is_expired_backup(
    path: Path,
    *,
    prefix: str,
    cutoff: datetime,
) -> bool:
    if path.is_symlink() or not path.is_file():
        return False
    pattern = re.compile(
        rf"^{re.escape(prefix)}-(?P<timestamp>\d{{8}}T\d{{12}}Z)\.db$"
    )
    match = pattern.fullmatch(path.name)
    if match is None:
        return False
    try:
        created = datetime.strptime(
            match.group("timestamp"), _TIMESTAMP_FORMAT
        ).replace(tzinfo=UTC)
    except ValueError:
        return False
    return created < cutoff


def _prepare_backup_directory(backup_dir: Path) -> None:
    try:
        backup_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(backup_dir, 0o700)
    except OSError:
        raise BackupError("备份目录权限设置失败") from None


def _create_private_file(path: Path) -> None:
    try:
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except OSError:
        raise BackupError("备份临时文件创建失败") from None
    try:
        os.close(descriptor)
        os.chmod(path, 0o600)
    except OSError:
        raise BackupError("备份临时文件权限设置失败") from None


def _apply_retention(
    backup_dir: Path,
    *,
    prefix: str,
    retention_days: int,
    now: datetime,
) -> None:
    cutoff = _retention_cutoff(now, retention_days)
    for path in backup_dir.iterdir():
        if not _is_expired_backup(path, prefix=prefix, cutoff=cutoff):
            continue
        try:
            path.unlink()
        except OSError:
            raise BackupError("清理旧备份失败") from None


def _run_backup(
    *,
    source: Path,
    backup_dir: Path,
    prefix: str,
    retention_days: int,
) -> int:
    if not source.is_file():
        print("备份失败：源数据库不存在", file=sys.stderr)
        return 1

    temp_path: Path | None = None
    try:
        _prepare_backup_directory(backup_dir)
        now = _utc_now()
        final_path = backup_dir / f"{prefix}-{now.strftime(_TIMESTAMP_FORMAT)}.db"
        if final_path.exists():
            raise BackupError("备份目标已存在")
        temp_path = backup_dir / f".{final_path.name}.tmp"
        _create_private_file(temp_path)
        _copy_database(source, temp_path)
        temp_path.replace(final_path)
        temp_path = None
        try:
            os.chmod(final_path, 0o600)
        except OSError:
            raise BackupError("备份文件权限设置失败") from None
        _apply_retention(
            backup_dir,
            prefix=prefix,
            retention_days=retention_days,
            now=now,
        )
    except BackupError as exc:
        print(f"备份失败：{exc}", file=sys.stderr)
        return 1
    except OSError:
        print("备份失败：文件操作失败", file=sys.stderr)
        return 1
    finally:
        if temp_path is not None:
            _remove_files(temp_path)

    print(f"OK 备份完成 {final_path.name}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    previous_umask = os.umask(0o077)
    try:
        return _run_backup(
            source=args.source,
            backup_dir=args.backup_dir,
            prefix=args.prefix,
            retention_days=args.retention_days,
        )
    finally:
        os.umask(previous_umask)


if __name__ == "__main__":
    raise SystemExit(main())
