from __future__ import annotations

import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import contextmanager

from fastapi import Request
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker


class DatabaseUnavailableError(RuntimeError):
    pass


class SchemaRevisionError(RuntimeError):
    pass


class Database:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self.session_factory: sessionmaker[Session] = sessionmaker(
            bind=engine,
            autoflush=False,
            expire_on_commit=False,
        )

    @contextmanager
    def session(self) -> Iterator[Session]:
        session = self.session_factory()
        try:
            yield session
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def verify_schema(self, expected_revision: str) -> None:
        try:
            with self.engine.connect() as connection:
                connection.execute(text("SELECT 1"))
                if not inspect(connection).has_table("alembic_version"):
                    raise SchemaRevisionError("数据库架构版本表不存在")
                revisions: Sequence[object] = (
                    connection.execute(text("SELECT version_num FROM alembic_version"))
                    .scalars()
                    .all()
                )
        except (SQLAlchemyError, sqlite3.Error) as exc:
            raise DatabaseUnavailableError("数据库不可用") from exc

        if len(revisions) != 1:
            raise SchemaRevisionError("数据库架构版本缺失")
        revision = revisions[0]
        if not isinstance(revision, str):
            raise SchemaRevisionError("数据库架构版本缺失")
        if revision != expected_revision:
            raise SchemaRevisionError("数据库架构版本与 Alembic head 不一致")

    def dispose(self) -> None:
        self.engine.dispose()


def get_database(request: Request) -> Database:
    database = request.app.state.database
    if not isinstance(database, Database):
        raise RuntimeError("数据库尚未初始化")
    return database


def get_db(request: Request) -> Iterator[Session]:
    with get_database(request).session() as session:
        yield session
