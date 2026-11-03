from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from app.db.session import DatabaseNotWritableError
from scripts import preflight

_LLM_KEY = "sentinel-llm-key-never-print"
_FEISHU_SECRET = "sentinel-feishu-secret-never-print"


def _set_production_env(
    monkeypatch: pytest.MonkeyPatch,
    database_url: str,
    **overrides: str | None,
) -> None:
    values: dict[str, str | None] = {
        "APP_ENV": "production",
        "DATABASE_URL": database_url,
        "LOG_LEVEL": "INFO",
        "CARD_GENERATOR_PROVIDER": "llm",
        "LLM_BASE_URL": "https://llm.example.com/v1",
        "LLM_API_KEY": _LLM_KEY,
        "LLM_MODEL": "test-model",
        "FEISHU_ENABLED": "true",
        "FEISHU_APP_ID": "cli_test_app",
        "FEISHU_APP_SECRET": _FEISHU_SECRET,
    }
    values.update(overrides)
    for key, value in values.items():
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, value)


def _output(capsys: pytest.CaptureFixture[str]) -> str:
    captured = capsys.readouterr()
    return captured.out + captured.err


def test_preflight_passes_with_complete_production_config(
    migrated_database: tuple[str, Path],
    temp_directory: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    database_url, _ = migrated_database
    monkeypatch.chdir(temp_directory)
    _set_production_env(monkeypatch, database_url)

    assert preflight.main([]) == 0

    output = _output(capsys)
    assert "FAIL" not in output
    assert "OK 预检通过" in output
    assert "OK 数据库架构 0006" in output
    assert "OK 数据库可写" in output
    assert _LLM_KEY not in output
    assert _FEISHU_SECRET not in output


def test_preflight_rejects_read_only_database_without_leaking_details(
    migrated_database: tuple[str, Path],
    temp_directory: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    database_url, database_path = migrated_database
    raw_detail = "attempt to write a readonly database"

    def deny_write(self: object) -> None:
        raise DatabaseNotWritableError(f"数据库不可写 {raw_detail}")

    monkeypatch.setattr(preflight.Database, "verify_writable", deny_write)
    monkeypatch.chdir(temp_directory)
    _set_production_env(monkeypatch, database_url)

    assert preflight.main([]) == 1
    output = _output(capsys)
    assert "OK 数据库架构 0006" in output
    assert "FAIL 数据库不可写" in output
    assert raw_detail not in output
    assert database_path.as_posix() not in output


def test_preflight_fails_when_database_file_disappears_before_write_check(
    migrated_database: tuple[str, Path],
    temp_directory: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    database_url, database_path = migrated_database
    monkeypatch.chdir(temp_directory)
    _set_production_env(monkeypatch, database_url)
    monkeypatch.setattr(
        preflight,
        "_check_database_schema",
        lambda url: (True, "数据库架构 0006"),
    )
    database_path.unlink()

    assert preflight.main([]) == 1
    assert "FAIL 数据库不可写" in _output(capsys)


def test_preflight_rejects_mock_provider_in_production(
    migrated_database: tuple[str, Path],
    temp_directory: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    database_url, _ = migrated_database
    monkeypatch.chdir(temp_directory)
    _set_production_env(
        monkeypatch,
        database_url,
        CARD_GENERATOR_PROVIDER="mock",
    )

    assert preflight.main([]) == 1
    output = _output(capsys)
    assert "FAIL CARD_GENERATOR_PROVIDER 必须为 llm" in output


def test_preflight_rejects_disabled_feishu(
    migrated_database: tuple[str, Path],
    temp_directory: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    database_url, _ = migrated_database
    monkeypatch.chdir(temp_directory)
    _set_production_env(
        monkeypatch,
        database_url,
        FEISHU_ENABLED="false",
        FEISHU_APP_ID=None,
        FEISHU_APP_SECRET=None,
    )

    assert preflight.main([]) == 1
    output = _output(capsys)
    assert "FAIL FEISHU_ENABLED 必须为 true" in output
    assert "FAIL FEISHU_APP_ID 未配置" in output
    assert "FAIL FEISHU_APP_SECRET 未配置" in output


def test_preflight_rejects_missing_feishu_secret(
    migrated_database: tuple[str, Path],
    temp_directory: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    database_url, _ = migrated_database
    monkeypatch.chdir(temp_directory)
    _set_production_env(monkeypatch, database_url, FEISHU_APP_SECRET=None)

    assert preflight.main([]) == 1
    output = _output(capsys)
    assert "FAIL FEISHU_APP_SECRET 未配置" in output


def test_preflight_rejects_non_production_environment(
    migrated_database: tuple[str, Path],
    temp_directory: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    database_url, _ = migrated_database
    monkeypatch.chdir(temp_directory)
    _set_production_env(monkeypatch, database_url, APP_ENV="development")

    assert preflight.main([]) == 1
    assert "FAIL APP_ENV 必须为 production" in _output(capsys)


def test_preflight_fails_when_database_path_is_missing(
    temp_directory: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    database_url = f"sqlite:///{(temp_directory / 'missing.db').as_posix()}"
    monkeypatch.chdir(temp_directory)
    _set_production_env(monkeypatch, database_url)

    assert preflight.main([]) == 1
    output = _output(capsys)
    assert "FAIL 数据库不存在" in output
    assert database_url not in output


def test_preflight_fails_when_database_directory_is_unusable(
    temp_directory: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    blocker = temp_directory / "blocker"
    blocker.write_text("not a directory", encoding="utf-8")
    database_url = f"sqlite:///{(blocker / 'study.db').as_posix()}"
    monkeypatch.chdir(temp_directory)
    _set_production_env(monkeypatch, database_url)

    assert preflight.main([]) == 1
    output = _output(capsys)
    assert "FAIL 数据库目录不可写" in output
    assert str(blocker) not in output


def test_preflight_fails_when_database_is_unmigrated(
    temp_directory: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    database_path = temp_directory / "unmigrated.db"
    sqlite3.connect(database_path).close()
    database_url = f"sqlite:///{database_path.as_posix()}"
    monkeypatch.chdir(temp_directory)
    _set_production_env(monkeypatch, database_url)

    assert preflight.main([]) == 1
    output = _output(capsys)
    assert "FAIL 数据库架构与 Alembic head 不一致" in output
    assert database_path.as_posix() not in output


def test_preflight_validation_errors_do_not_leak_secrets(
    temp_directory: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    database_url = f"sqlite:///{(temp_directory / 'study.db').as_posix()}"
    monkeypatch.chdir(temp_directory)
    _set_production_env(
        monkeypatch,
        database_url,
        LLM_BASE_URL="https://user:password@llm.example.com/v1",
    )

    assert preflight.main([]) == 1
    output = _output(capsys)
    assert "FAIL 配置校验失败" in output
    assert "password" not in output
    assert _LLM_KEY not in output
    assert _FEISHU_SECRET not in output
