from __future__ import annotations

import argparse
import tempfile
from collections.abc import Sequence
from pathlib import Path

from pydantic import ValidationError, model_validator
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

from app.config import Settings
from app.db.engine import create_engine_from_url
from app.db.migrations import get_alembic_head
from app.db.session import (
    Database,
    DatabaseNotWritableError,
    DatabaseUnavailableError,
    SchemaRevisionError,
)


class _PreflightSettings(Settings):
    """只做字段级校验，生产必填项由 preflight 逐项检查并输出结果。"""

    @model_validator(mode="after")
    def _require_llm_configuration(self) -> _PreflightSettings:
        return self

    @model_validator(mode="after")
    def _require_feishu_configuration(self) -> _PreflightSettings:
        return self


def _report(ok: bool, ok_label: str, fail_label: str) -> int:
    print(f"{'OK' if ok else 'FAIL'} {ok_label if ok else fail_label}")
    return 0 if ok else 1


def _sqlite_path(database_url: str) -> Path | None:
    try:
        url = make_url(database_url)
    except ArgumentError:
        return None
    if url.get_backend_name() != "sqlite":
        return None
    database = url.database
    if not database or database == ":memory:":
        return None
    return Path(database).expanduser()


def _check_database_directory(database_url: str) -> tuple[bool, str]:
    database_path = _sqlite_path(database_url)
    if database_path is None:
        return False, "DATABASE_URL 必须指向磁盘 SQLite 文件"
    try:
        parent = database_path.parent
        parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=parent, prefix=".preflight-", delete=True):
            pass
    except OSError:
        return False, "数据库目录不可写"
    return True, "数据库目录可写"


def _check_database_schema(database_url: str) -> tuple[bool, str]:
    database_path = _sqlite_path(database_url)
    if database_path is None:
        return False, "DATABASE_URL 必须指向磁盘 SQLite 文件"
    if not database_path.is_file():
        return False, "数据库不存在"
    try:
        expected_revision = get_alembic_head()
    except Exception:
        return False, "Alembic head 不可读"
    database = Database(create_engine_from_url(database_url))
    try:
        database.verify_schema(expected_revision)
    except DatabaseUnavailableError:
        return False, "数据库不可用"
    except SchemaRevisionError:
        return False, "数据库架构与 Alembic head 不一致"
    finally:
        database.dispose()
    return True, f"数据库架构 {expected_revision}"


def _check_database_writable(database_url: str) -> tuple[bool, str]:
    database_path = _sqlite_path(database_url)
    if database_path is None or not database_path.is_file():
        return False, "数据库不可写"
    database = Database(create_engine_from_url(database_url))
    try:
        database.verify_writable()
    except (DatabaseNotWritableError, DatabaseUnavailableError):
        return False, "数据库不可写"
    finally:
        database.dispose()
    return True, "数据库可写"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.preflight",
        description="生产部署预检：配置、数据库目录、架构版本与写权限。",
    )
    parser.parse_args(argv)

    try:
        settings = _PreflightSettings(_env_file=".env")
    except ValidationError as exc:
        fields = sorted(
            {str(part) for error in exc.errors() for part in error.get("loc", ())}
        )
        detail = f"（字段：{', '.join(fields)}）" if fields else ""
        print(f"FAIL 配置校验失败{detail}")
        return 1

    failures = 0
    failures += _report(
        settings.app_env == "production",
        "APP_ENV=production",
        "APP_ENV 必须为 production",
    )
    failures += _report(
        bool(settings.database_url.strip()),
        "DATABASE_URL 已配置",
        "DATABASE_URL 不能为空",
    )
    failures += _report(
        settings.card_generator_provider == "llm",
        "CARD_GENERATOR_PROVIDER=llm",
        "CARD_GENERATOR_PROVIDER 必须为 llm",
    )
    for name, value in (
        ("LLM_BASE_URL", settings.llm_base_url),
        ("LLM_API_KEY", settings.llm_api_key),
        ("LLM_MODEL", settings.llm_model),
    ):
        failures += _report(
            value is not None,
            f"{name} 已配置",
            f"{name} 未配置",
        )

    failures += _report(
        settings.feishu_enabled,
        "FEISHU_ENABLED=true",
        "FEISHU_ENABLED 必须为 true",
    )
    for name, value in (
        ("FEISHU_APP_ID", settings.feishu_app_id),
        ("FEISHU_APP_SECRET", settings.feishu_app_secret),
    ):
        failures += _report(
            value is not None,
            f"{name} 已配置",
            f"{name} 未配置",
        )

    directory_ok, directory_label = _check_database_directory(
        settings.database_url
    )
    failures += _report(directory_ok, directory_label, directory_label)

    schema_ok, schema_label = _check_database_schema(settings.database_url)
    failures += _report(schema_ok, schema_label, schema_label)

    writable_ok, writable_label = _check_database_writable(settings.database_url)
    failures += _report(writable_ok, writable_label, writable_label)

    if failures:
        return 1
    print("OK 预检通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
