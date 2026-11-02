from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, String, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.base import Base
from app.db.engine import create_engine_from_url
from app.db.models import Card, ReviewLog, ReviewSession, Source, User
from app.domain.types import ReviewRating, ReviewSessionStatus


@pytest.fixture
def database_engine(migrated_database: tuple[str, Path]) -> Iterator[Engine]:
    database_url, _ = migrated_database
    engine = create_engine_from_url(database_url)
    yield engine
    engine.dispose()


def _add_user(session: Session, external_id: str = "ou_test") -> User:
    user = User(channel="feishu", external_id=external_id, chat_id="oc_test")
    session.add(user)
    session.flush()
    return user


def _add_source(session: Session, user: User) -> Source:
    source = Source(user_id=user.id, content="测试学习内容")
    session.add(source)
    session.flush()
    return source


def _add_card(session: Session, user: User, source: Source) -> Card:
    card = Card(user_id=user.id, source_id=source.id, front="问题", back="答案")
    session.add(card)
    session.flush()
    return card


def test_initial_migration_creates_expected_schema(
    migrated_database: tuple[str, Path],
    database_engine: Engine,
) -> None:
    _, database_path = migrated_database
    assert database_path.exists()

    inspector = inspect(database_engine)
    assert set(inspector.get_table_names()) == set(Base.metadata.tables) | {"alembic_version"}

    for table_name, table in Base.metadata.tables.items():
        migrated_columns = {column["name"] for column in inspector.get_columns(table_name)}
        assert migrated_columns == set(table.columns.keys())

    for table_name in Base.metadata.tables:
        id_column = next(
            column for column in inspector.get_columns(table_name) if column["name"] == "id"
        )
        assert isinstance(id_column["type"], String)
        assert id_column["type"].length == 36

    card_indexes = {index["name"]: index for index in inspector.get_indexes("cards")}
    assert card_indexes["ix_cards_user_id_status_due_at"]["column_names"] == [
        "user_id",
        "status",
        "due_at",
    ]

    source_indexes = {index["name"]: index for index in inspector.get_indexes("sources")}
    assert source_indexes["ix_sources_user_id_created_at"]["column_names"] == [
        "user_id",
        "created_at",
    ]

    session_indexes = {
        index["name"]: index for index in inspector.get_indexes("review_sessions")
    }
    assert session_indexes["uq_review_sessions_active_user"]["unique"] == 1
    assert session_indexes["uq_review_sessions_active_user"]["column_names"] == ["user_id"]

    with database_engine.connect() as connection:
        table_sql = dict(
            connection.execute(
                text("SELECT name, sql FROM sqlite_master WHERE type = 'table'")
            ).all()
        )
        index_sql = connection.execute(
            text(
                "SELECT sql FROM sqlite_master "
                "WHERE type = 'index' AND name = 'uq_review_sessions_active_user'"
            )
        ).scalar_one()
        version = connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()

    assert version == "0001"
    assert "ck_cards_status" in table_sql["cards"]
    assert "ck_review_logs_rating" in table_sql["review_logs"]
    assert "ck_review_sessions_status" in table_sql["review_sessions"]
    assert "ck_users_daily_new_card_limit" in table_sql["users"]
    assert "uq_reminders_user_date_kind" in table_sql["reminders"]
    assert "uq_processed_events_event_id" in table_sql["processed_events"]
    assert "uq_users_channel_external_id" in table_sql["users"]
    assert "WHERE status = 'active'" in index_sql


def test_migration_repeat_is_safe_and_preserves_data(
    sqlite_database: tuple[str, Path],
    alembic_config: Config,
) -> None:
    database_url, _ = sqlite_database
    command.upgrade(alembic_config, "head")
    engine = create_engine_from_url(database_url)
    try:
        with Session(engine) as session:
            session.add(User(channel="feishu", external_id="keep-me", chat_id="oc_keep"))
            session.commit()

        command.upgrade(alembic_config, "head")

        with engine.connect() as connection:
            user_count = connection.execute(text("SELECT COUNT(*) FROM users")).scalar_one()
            version = connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()

        assert user_count == 1
        assert version == "0001"
    finally:
        engine.dispose()


def test_foreign_keys_are_enforced(database_engine: Engine) -> None:
    with database_engine.connect() as connection:
        assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1

    with pytest.raises(IntegrityError), database_engine.begin() as connection:
        connection.execute(
            text("INSERT INTO sources (id, user_id, content) VALUES (:id, :user_id, :content)"),
            {
                "id": "00000000-0000-0000-0000-000000000001",
                "user_id": "00000000-0000-0000-0000-000000000099",
                "content": "孤儿来源",
            },
        )


def test_reminder_unique_constraint(database_engine: Engine) -> None:
    with Session(database_engine) as session:
        user = _add_user(session)
        session.commit()
        user_id = user.id

    insert_sql = text(
        "INSERT INTO reminders (id, user_id, local_date, kind) "
        "VALUES (:id, :user_id, :local_date, :kind)"
    )
    with database_engine.begin() as connection:
        connection.execute(
            insert_sql,
            {
                "id": "00000000-0000-0000-0000-000000000010",
                "user_id": user_id,
                "local_date": "2026-11-02",
                "kind": "daily_review",
            },
        )

    with pytest.raises(IntegrityError), database_engine.begin() as connection:
        connection.execute(
            insert_sql,
            {
                "id": "00000000-0000-0000-0000-000000000011",
                "user_id": user_id,
                "local_date": "2026-11-02",
                "kind": "daily_review",
            },
        )

    with database_engine.begin() as connection:
        connection.execute(
            insert_sql,
            {
                "id": "00000000-0000-0000-0000-000000000012",
                "user_id": user_id,
                "local_date": "2026-11-02",
                "kind": "weekly_summary",
            },
        )


def test_card_status_and_rating_constraints(database_engine: Engine) -> None:
    with Session(database_engine) as session:
        user = _add_user(session)
        source = _add_source(session, user)
        session.commit()
        user_id = user.id
        source_id = source.id

    with pytest.raises(IntegrityError), database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO cards (id, user_id, source_id, front, back, status) "
                "VALUES (:id, :user_id, :source_id, :front, :back, :status)"
            ),
            {
                "id": "00000000-0000-0000-0000-000000000020",
                "user_id": user_id,
                "source_id": source_id,
                "front": "问题",
                "back": "答案",
                "status": "archived",
            },
        )

    card_id = "00000000-0000-0000-0000-000000000022"
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO cards (id, user_id, source_id, front, back, status) "
                "VALUES (:id, :user_id, :source_id, :front, :back, :status)"
            ),
            {
                "id": card_id,
                "user_id": user_id,
                "source_id": source_id,
                "front": "问题",
                "back": "答案",
                "status": "draft",
            },
        )

    with pytest.raises(IntegrityError), database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO review_logs "
                "(id, card_id, user_id, rating, reviewed_at, due_before, due_after) "
                "VALUES (:id, :card_id, :user_id, :rating, :reviewed_at, :due_before, :due_after)"
            ),
            {
                "id": "00000000-0000-0000-0000-000000000021",
                "card_id": card_id,
                "user_id": user_id,
                "rating": 5,
                "reviewed_at": "2026-11-02 00:00:00.000000",
                "due_before": "2026-11-02 00:00:00.000000",
                "due_after": "2026-11-03 00:00:00.000000",
            },
        )


def test_only_one_active_review_session_per_user(database_engine: Engine) -> None:
    with Session(database_engine) as session:
        user = _add_user(session)
        session.commit()
        user_id = user.id

    with Session(database_engine) as session:
        session.add(ReviewSession(user_id=user_id))
        session.commit()

    with pytest.raises(IntegrityError), Session(database_engine) as session:
        session.add(ReviewSession(user_id=user_id))
        session.commit()

    with Session(database_engine) as session:
        active_session = session.scalars(select(ReviewSession)).one()
        active_session.status = ReviewSessionStatus.COMPLETED
        session.commit()

    with Session(database_engine) as session:
        session.add(ReviewSession(user_id=user_id))
        session.commit()


def test_review_timestamps_round_trip_as_utc(database_engine: Engine) -> None:
    reviewed_at = datetime(2026, 11, 2, 1, 30, tzinfo=UTC)

    with Session(database_engine) as session:
        user = _add_user(session)
        source = _add_source(session, user)
        card = _add_card(session, user, source)
        review_log = ReviewLog(
            card_id=card.id,
            user_id=user.id,
            rating=int(ReviewRating.GOOD),
            reviewed_at=reviewed_at,
            due_before=reviewed_at,
            due_after=reviewed_at,
        )
        session.add(review_log)
        session.commit()
        review_log_id = review_log.id

    with Session(database_engine) as session:
        loaded = session.get(ReviewLog, review_log_id)

    assert loaded is not None
    assert loaded.reviewed_at == reviewed_at
    assert loaded.reviewed_at.tzinfo is UTC
