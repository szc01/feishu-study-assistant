from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, String, func, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.base import Base
from app.db.engine import create_engine_from_url
from app.db.models import (
    Card,
    ProcessedEvent,
    Reminder,
    ReviewLog,
    ReviewSession,
    Source,
    User,
)
from app.domain.cards import Confidence
from app.domain.types import (
    ProcessedEventStatus,
    ReminderStatus,
    ReviewRating,
    ReviewSessionStatus,
    ReviewStep,
    SourceStatus,
)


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


def _database_state(database_url: str) -> tuple[str | None, dict[str, int]]:
    tables = (
        "users",
        "sources",
        "cards",
        "review_logs",
        "review_sessions",
        "reminders",
        "processed_events",
    )
    engine = create_engine_from_url(database_url)
    try:
        with engine.connect() as connection:
            revision = connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one_or_none()
            counts = {
                table: connection.execute(text(f"SELECT COUNT(*) FROM {table}")).scalar_one()
                for table in tables
            }
    finally:
        engine.dispose()
    return revision, counts


_LEGACY_USER_ID = "00000000-0000-0000-0000-000000000001"
_LEGACY_SOURCE_ID = "00000000-0000-0000-0000-000000000002"
_LEGACY_CARD_ID = "00000000-0000-0000-0000-000000000003"
_LEGACY_LOG_ID = "00000000-0000-0000-0000-000000000004"
_LEGACY_SESSION_ID = "00000000-0000-0000-0000-000000000005"
_LEGACY_REMINDER_ID = "00000000-0000-0000-0000-000000000006"
_LEGACY_EVENT_ID = "00000000-0000-0000-0000-000000000007"


def _seed_legacy_rows(engine: Engine, *, source_status: str = "accepted") -> None:
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO users (id, channel, external_id, chat_id) "
                "VALUES (:id, 'feishu', 'migrate-me', 'oc_migrate')"
            ),
            {"id": _LEGACY_USER_ID},
        )
        connection.execute(
            text(
                "INSERT INTO sources (id, user_id, content, status) "
                "VALUES (:id, :user_id, '迁移保留内容', :status)"
            ),
            {
                "id": _LEGACY_SOURCE_ID,
                "user_id": _LEGACY_USER_ID,
                "status": source_status,
            },
        )
        connection.execute(
            text(
                "INSERT INTO cards (id, user_id, source_id, front, back) "
                "VALUES (:id, :user_id, :source_id, '迁移问题', '迁移答案')"
            ),
            {
                "id": _LEGACY_CARD_ID,
                "user_id": _LEGACY_USER_ID,
                "source_id": _LEGACY_SOURCE_ID,
            },
        )
        connection.execute(
            text(
                "INSERT INTO review_logs "
                "(id, card_id, user_id, rating, reviewed_at, due_before, due_after) "
                "VALUES (:id, :card_id, :user_id, 3, "
                "'2026-11-02 01:30:00.000000', "
                "'2026-11-02 01:30:00.000000', "
                "'2026-11-03 01:30:00.000000')"
            ),
            {
                "id": _LEGACY_LOG_ID,
                "card_id": _LEGACY_CARD_ID,
                "user_id": _LEGACY_USER_ID,
            },
        )
        connection.execute(
            text(
                "INSERT INTO review_sessions (id, user_id, current_card_id) "
                "VALUES (:id, :user_id, :card_id)"
            ),
            {
                "id": _LEGACY_SESSION_ID,
                "user_id": _LEGACY_USER_ID,
                "card_id": _LEGACY_CARD_ID,
            },
        )
        connection.execute(
            text(
                "INSERT INTO reminders (id, user_id, local_date, kind) "
                "VALUES (:id, :user_id, '2026-11-02', 'daily_review')"
            ),
            {"id": _LEGACY_REMINDER_ID, "user_id": _LEGACY_USER_ID},
        )
        connection.execute(
            text(
                "INSERT INTO processed_events (id, event_id) "
                "VALUES (:id, :event_id)"
            ),
            {"id": _LEGACY_EVENT_ID, "event_id": "evt-legacy"},
        )


def test_head_migration_creates_expected_schema(
    migrated_database: tuple[str, Path],
    database_engine: Engine,
    alembic_head: str,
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
    assert source_indexes["uq_sources_one_open_per_user"]["unique"] == 1
    assert source_indexes["uq_sources_one_open_per_user"]["column_names"] == [
        "user_id"
    ]

    source_uniques = {
        constraint["name"]: constraint
        for constraint in inspector.get_unique_constraints("sources")
    }
    assert source_uniques["uq_sources_id_user_id"]["column_names"] == ["id", "user_id"]
    assert source_uniques["uq_sources_user_id_external_message_id"]["column_names"] == [
        "user_id",
        "external_message_id",
    ]

    card_uniques = {
        constraint["name"]: constraint
        for constraint in inspector.get_unique_constraints("cards")
    }
    assert card_uniques["uq_cards_id_user_id"]["column_names"] == ["id", "user_id"]

    card_foreign_keys = {
        constraint["name"]: constraint
        for constraint in inspector.get_foreign_keys("cards")
    }
    assert card_foreign_keys["fk_cards_source_id_user_id_sources"]["constrained_columns"] == [
        "source_id",
        "user_id",
    ]
    assert card_foreign_keys["fk_cards_source_id_user_id_sources"]["referred_columns"] == [
        "id",
        "user_id",
    ]

    review_log_foreign_keys = {
        constraint["name"]: constraint
        for constraint in inspector.get_foreign_keys("review_logs")
    }
    assert review_log_foreign_keys["fk_review_logs_card_id_user_id_cards"][
        "constrained_columns"
    ] == ["card_id", "user_id"]
    assert review_log_foreign_keys["fk_review_logs_card_id_user_id_cards"][
        "referred_columns"
    ] == ["id", "user_id"]
    assert review_log_foreign_keys["fk_review_logs_session_id_review_sessions"][
        "constrained_columns"
    ] == ["session_id"]
    assert review_log_foreign_keys["fk_review_logs_session_id_review_sessions"][
        "referred_columns"
    ] == ["id"]
    review_log_columns = {
        column["name"]: column for column in inspector.get_columns("review_logs")
    }
    assert review_log_columns["session_id"]["nullable"] is True
    review_log_indexes = {
        index["name"]: index for index in inspector.get_indexes("review_logs")
    }
    assert review_log_indexes["ix_review_logs_session_id"]["column_names"] == [
        "session_id"
    ]

    processed_event_indexes = {
        index["name"]: index
        for index in inspector.get_indexes("processed_events")
    }
    assert processed_event_indexes["ix_processed_events_status_updated_at"][
        "column_names"
    ] == ["status", "updated_at"]

    session_indexes = {
        index["name"]: index for index in inspector.get_indexes("review_sessions")
    }
    assert session_indexes["uq_review_sessions_active_user"]["unique"] == 1
    assert session_indexes["uq_review_sessions_active_user"]["column_names"] == ["user_id"]

    session_foreign_keys = {
        constraint["name"]: constraint
        for constraint in inspector.get_foreign_keys("review_sessions")
    }
    current_card_foreign_key = session_foreign_keys[
        "fk_review_sessions_current_card_id_user_id_cards"
    ]
    assert current_card_foreign_key["constrained_columns"] == [
        "current_card_id",
        "user_id",
    ]
    assert current_card_foreign_key["referred_columns"] == ["id", "user_id"]

    reminder_columns = {
        column["name"]: column for column in inspector.get_columns("reminders")
    }
    assert {"status", "attempts", "last_error_type", "updated_at"} <= set(
        reminder_columns
    )
    assert reminder_columns["status"]["nullable"] is False
    assert reminder_columns["attempts"]["nullable"] is False
    assert reminder_columns["last_error_type"]["nullable"] is True
    assert reminder_columns["updated_at"]["nullable"] is False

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
        open_source_index_sql = connection.execute(
            text(
                "SELECT sql FROM sqlite_master "
                "WHERE type = 'index' AND name = 'uq_sources_one_open_per_user'"
            )
        ).scalar_one()
        version = connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()

    assert version == alembic_head
    assert "ck_cards_status" in table_sql["cards"]
    assert "ck_cards_confidence" in table_sql["cards"]
    assert "ck_review_logs_rating" in table_sql["review_logs"]
    assert "ck_review_sessions_status" in table_sql["review_sessions"]
    assert "ck_review_sessions_step" in table_sql["review_sessions"]
    assert "ck_users_daily_new_card_limit" in table_sql["users"]
    assert "ck_sources_status" in table_sql["sources"]
    assert "ck_processed_events_status" in table_sql["processed_events"]
    assert "ck_processed_events_attempts" in table_sql["processed_events"]
    assert "fk_review_sessions_current_card_id_user_id_cards" in table_sql[
        "review_sessions"
    ]
    assert "fk_review_sessions_current_card_id_cards" not in table_sql[
        "review_sessions"
    ]
    assert "ON DELETE CASCADE" in table_sql["review_sessions"]
    assert "fk_review_logs_session_id_review_sessions" in table_sql["review_logs"]
    assert "ON DELETE SET NULL" in table_sql["review_logs"]
    assert "ck_reminders_status" in table_sql["reminders"]
    assert "ck_reminders_attempts" in table_sql["reminders"]
    assert "uq_reminders_user_date_kind" in table_sql["reminders"]
    assert "uq_processed_events_event_id" in table_sql["processed_events"]
    assert "uq_users_channel_external_id" in table_sql["users"]
    assert "uq_sources_user_id_external_message_id" in table_sql["sources"]
    assert "WHERE status = 'active'" in index_sql
    assert "WHERE status IN ('pending', 'drafted')" in open_source_index_sql


def test_migration_repeat_is_safe_and_preserves_data(
    sqlite_database: tuple[str, Path],
    alembic_config: Config,
    alembic_head: str,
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
        assert version == alembic_head
    finally:
        engine.dispose()


def test_0002_upgrade_and_downgrade_preserve_data(
    sqlite_database: tuple[str, Path],
    alembic_config: Config,
) -> None:
    database_url, _ = sqlite_database
    command.upgrade(alembic_config, "0001")

    engine = create_engine_from_url(database_url)
    try:
        _seed_legacy_rows(engine)
    finally:
        engine.dispose()

    command.upgrade(alembic_config, "0002")

    revision, counts = _database_state(database_url)
    assert revision == "0002"
    assert counts == {
        "users": 1,
        "sources": 1,
        "cards": 1,
        "review_logs": 1,
        "review_sessions": 1,
        "reminders": 1,
        "processed_events": 1,
    }

    engine = create_engine_from_url(database_url)
    try:
        with engine.connect() as connection:
            table_sql = dict(
                connection.execute(
                    text("SELECT name, sql FROM sqlite_master WHERE type = 'table'")
                ).all()
            )
            source_status = connection.execute(text("SELECT status FROM sources")).scalar_one()
            session_step = connection.execute(
                text("SELECT step FROM review_sessions")
            ).scalar_one()
    finally:
        engine.dispose()

    assert "fk_cards_source_id_user_id_sources" in table_sql["cards"]
    assert "fk_review_logs_card_id_user_id_cards" in table_sql["review_logs"]
    assert "ck_sources_status" in table_sql["sources"]
    assert "ck_review_sessions_step" in table_sql["review_sessions"]
    assert source_status == "accepted"
    assert session_step == "awaiting_review"

    command.downgrade(alembic_config, "0001")

    revision, counts = _database_state(database_url)
    assert revision == "0001"
    assert counts == {
        "users": 1,
        "sources": 1,
        "cards": 1,
        "review_logs": 1,
        "review_sessions": 1,
        "reminders": 1,
        "processed_events": 1,
    }

    engine = create_engine_from_url(database_url)
    try:
        with engine.connect() as connection:
            table_sql = dict(
                connection.execute(
                    text("SELECT name, sql FROM sqlite_master WHERE type = 'table'")
                ).all()
            )
            current_card_id = connection.execute(
                text("SELECT current_card_id FROM review_sessions")
            ).scalar_one()
    finally:
        engine.dispose()

    assert "fk_cards_source_id_user_id_sources" not in table_sql["cards"]
    assert "fk_cards_source_id_sources" in table_sql["cards"]
    assert "fk_review_logs_card_id_user_id_cards" not in table_sql["review_logs"]
    assert "fk_review_logs_card_id_cards" in table_sql["review_logs"]
    assert "ck_sources_status" not in table_sql["sources"]
    assert "ck_review_sessions_step" not in table_sql["review_sessions"]
    assert "uq_sources_id_user_id" not in table_sql["sources"]
    assert "uq_cards_id_user_id" not in table_sql["cards"]
    assert current_card_id is not None

    command.upgrade(alembic_config, "0002")

    revision, counts = _database_state(database_url)
    assert revision == "0002"
    assert counts == {
        "users": 1,
        "sources": 1,
        "cards": 1,
        "review_logs": 1,
        "review_sessions": 1,
        "reminders": 1,
        "processed_events": 1,
    }


def test_0003_upgrade_and_downgrade_preserve_data(
    sqlite_database: tuple[str, Path],
    alembic_config: Config,
) -> None:
    database_url, _ = sqlite_database
    command.upgrade(alembic_config, "0002")

    engine = create_engine_from_url(database_url)
    try:
        _seed_legacy_rows(engine)
    finally:
        engine.dispose()

    command.upgrade(alembic_config, "0003")

    revision, counts = _database_state(database_url)
    assert revision == "0003"
    assert counts == {
        "users": 1,
        "sources": 1,
        "cards": 1,
        "review_logs": 1,
        "review_sessions": 1,
        "reminders": 1,
        "processed_events": 1,
    }

    engine = create_engine_from_url(database_url)
    try:
        inspector = inspect(engine)
        assert "external_message_id" in {
            column["name"] for column in inspector.get_columns("sources")
        }
        assert {"source_quote", "confidence"} <= {
            column["name"] for column in inspector.get_columns("cards")
        }
        assert {"status", "attempts", "updated_at", "last_error_type"} <= {
            column["name"] for column in inspector.get_columns("processed_events")
        }
        with engine.connect() as connection:
            source = connection.execute(
                text("SELECT content, status, external_message_id FROM sources")
            ).one()
            card = connection.execute(
                text("SELECT front, back, source_quote, confidence FROM cards")
            ).one()
            event = connection.execute(
                text(
                    "SELECT event_id, status, attempts, updated_at, last_error_type "
                    "FROM processed_events"
                )
            ).one()
    finally:
        engine.dispose()

    assert source == ("迁移保留内容", "accepted", None)
    assert card == ("迁移问题", "迁移答案", None, None)
    assert event[0] == "evt-legacy"
    assert event[1] == "completed"
    assert event[2] == 1
    assert event[3] is not None
    assert event[4] is None

    command.downgrade(alembic_config, "0002")

    revision, counts = _database_state(database_url)
    assert revision == "0002"
    assert counts == {
        "users": 1,
        "sources": 1,
        "cards": 1,
        "review_logs": 1,
        "review_sessions": 1,
        "reminders": 1,
        "processed_events": 1,
    }

    engine = create_engine_from_url(database_url)
    try:
        inspector = inspect(engine)
        assert "external_message_id" not in {
            column["name"] for column in inspector.get_columns("sources")
        }
        assert "source_quote" not in {
            column["name"] for column in inspector.get_columns("cards")
        }
        assert "status" not in {
            column["name"] for column in inspector.get_columns("processed_events")
        }
        with engine.connect() as connection:
            source = connection.execute(
                text("SELECT content, status FROM sources")
            ).one()
            event = connection.execute(
                text("SELECT event_id FROM processed_events")
            ).scalar_one()
    finally:
        engine.dispose()

    assert source == ("迁移保留内容", "accepted")
    assert event == "evt-legacy"

    command.upgrade(alembic_config, "0003")

    revision, counts = _database_state(database_url)
    assert revision == "0003"
    assert counts == {
        "users": 1,
        "sources": 1,
        "cards": 1,
        "review_logs": 1,
        "review_sessions": 1,
        "reminders": 1,
        "processed_events": 1,
    }


def test_0003_downgrade_converts_discarded_source_to_failed(
    sqlite_database: tuple[str, Path],
    alembic_config: Config,
) -> None:
    database_url, _ = sqlite_database
    command.upgrade(alembic_config, "0002")

    engine = create_engine_from_url(database_url)
    try:
        _seed_legacy_rows(engine, source_status="accepted")
    finally:
        engine.dispose()

    command.upgrade(alembic_config, "0003")

    engine = create_engine_from_url(database_url)
    try:
        with engine.begin() as connection:
            connection.execute(text("UPDATE sources SET status = 'discarded'"))
    finally:
        engine.dispose()

    command.downgrade(alembic_config, "0002")

    engine = create_engine_from_url(database_url)
    try:
        with engine.connect() as connection:
            source = connection.execute(
                text("SELECT content, status FROM sources")
            ).one()
    finally:
        engine.dispose()

    assert source == ("迁移保留内容", "failed")

    command.upgrade(alembic_config, "0003")

    engine = create_engine_from_url(database_url)
    try:
        with engine.connect() as connection:
            source = connection.execute(
                text("SELECT content, status FROM sources")
            ).one()
    finally:
        engine.dispose()

    assert source == ("迁移保留内容", "failed")


def test_0004_upgrade_and_downgrade_preserve_data(
    sqlite_database: tuple[str, Path],
    alembic_config: Config,
) -> None:
    database_url, _ = sqlite_database
    command.upgrade(alembic_config, "0003")

    engine = create_engine_from_url(database_url)
    try:
        _seed_legacy_rows(engine)
        with engine.begin() as connection:
            connection.execute(text("UPDATE sources SET status = 'pending'"))
    finally:
        engine.dispose()

    command.upgrade(alembic_config, "0004")

    revision, counts = _database_state(database_url)
    assert revision == "0004"
    assert counts == {
        "users": 1,
        "sources": 1,
        "cards": 1,
        "review_logs": 1,
        "review_sessions": 1,
        "reminders": 1,
        "processed_events": 1,
    }

    engine = create_engine_from_url(database_url)
    try:
        with engine.connect() as connection:
            index_sql = connection.execute(
                text(
                    "SELECT sql FROM sqlite_master "
                    "WHERE type = 'index' AND name = 'uq_sources_one_open_per_user'"
                )
            ).scalar_one()
            source = connection.execute(
                text("SELECT content, status FROM sources")
            ).one()
    finally:
        engine.dispose()

    assert "WHERE status IN ('pending', 'drafted')" in index_sql
    assert source == ("迁移保留内容", "pending")

    command.downgrade(alembic_config, "0003")

    revision, counts = _database_state(database_url)
    assert revision == "0003"
    assert counts["sources"] == 1

    engine = create_engine_from_url(database_url)
    try:
        with engine.connect() as connection:
            index_exists = connection.execute(
                text(
                    "SELECT COUNT(*) FROM sqlite_master "
                    "WHERE type = 'index' AND name = 'uq_sources_one_open_per_user'"
                )
            ).scalar_one()
            source = connection.execute(
                text("SELECT content, status FROM sources")
            ).one()
    finally:
        engine.dispose()

    assert index_exists == 0
    assert source == ("迁移保留内容", "pending")

    command.upgrade(alembic_config, "0004")

    revision, counts = _database_state(database_url)
    assert revision == "0004"
    assert counts["sources"] == 1


def test_0004_upgrade_fails_on_conflicting_open_sources(
    sqlite_database: tuple[str, Path],
    alembic_config: Config,
) -> None:
    database_url, _ = sqlite_database
    command.upgrade(alembic_config, "0003")

    engine = create_engine_from_url(database_url)
    try:
        _seed_legacy_rows(engine)
        with engine.begin() as connection:
            connection.execute(text("UPDATE sources SET status = 'pending'"))
            connection.execute(
                text(
                    "INSERT INTO sources (id, user_id, content, status) "
                    "VALUES (:id, :user_id, :content, 'drafted')"
                ),
                {
                    "id": "00000000-0000-0000-0000-0000000000a1",
                    "user_id": _LEGACY_USER_ID,
                    "content": "第二条未处理内容",
                },
            )
    finally:
        engine.dispose()

    with pytest.raises(IntegrityError):
        command.upgrade(alembic_config, "0004")

    revision, counts = _database_state(database_url)
    assert revision == "0003"
    assert counts["sources"] == 2

    engine = create_engine_from_url(database_url)
    try:
        with engine.connect() as connection:
            statuses = set(
                connection.execute(text("SELECT status FROM sources")).scalars().all()
            )
    finally:
        engine.dispose()

    assert statuses == {"pending", "drafted"}


def test_0005_upgrade_and_downgrade_preserve_data(
    sqlite_database: tuple[str, Path],
    alembic_config: Config,
) -> None:
    database_url, _ = sqlite_database
    command.upgrade(alembic_config, "0004")

    engine = create_engine_from_url(database_url)
    try:
        _seed_legacy_rows(engine)
    finally:
        engine.dispose()

    command.upgrade(alembic_config, "0005")

    revision, counts = _database_state(database_url)
    assert revision == "0005"
    assert counts == {
        "users": 1,
        "sources": 1,
        "cards": 1,
        "review_logs": 1,
        "review_sessions": 1,
        "reminders": 1,
        "processed_events": 1,
    }

    engine = create_engine_from_url(database_url)
    try:
        with engine.connect() as connection:
            reminder = connection.execute(
                text(
                    "SELECT status, attempts, last_error_type, updated_at "
                    "FROM reminders"
                )
            ).one()
            session_card_id = connection.execute(
                text("SELECT current_card_id FROM review_sessions")
            ).scalar_one()
            table_sql = dict(
                connection.execute(
                    text("SELECT name, sql FROM sqlite_master WHERE type = 'table'")
                ).all()
            )
    finally:
        engine.dispose()

    assert reminder[0] == "sent"
    assert reminder[1] == 1
    assert reminder[2] is None
    assert reminder[3] is not None
    assert session_card_id == _LEGACY_CARD_ID
    assert "fk_review_sessions_current_card_id_user_id_cards" in table_sql[
        "review_sessions"
    ]

    command.downgrade(alembic_config, "0004")

    revision, counts = _database_state(database_url)
    assert revision == "0004"
    assert counts == {
        "users": 1,
        "sources": 1,
        "cards": 1,
        "review_logs": 1,
        "review_sessions": 1,
        "reminders": 1,
        "processed_events": 1,
    }

    engine = create_engine_from_url(database_url)
    try:
        inspector = inspect(engine)
        reminder_columns = {
            column["name"] for column in inspector.get_columns("reminders")
        }
        with engine.connect() as connection:
            reminder = connection.execute(
                text("SELECT local_date, kind, sent_at FROM reminders")
            ).one()
            session_card_id = connection.execute(
                text("SELECT current_card_id FROM review_sessions")
            ).scalar_one()
            table_sql = dict(
                connection.execute(
                    text("SELECT name, sql FROM sqlite_master WHERE type = 'table'")
                ).all()
            )
    finally:
        engine.dispose()

    assert {"status", "attempts", "last_error_type", "updated_at"}.isdisjoint(
        reminder_columns
    )
    assert str(reminder[0]) == "2026-11-02"
    assert reminder[1] == "daily_review"
    assert reminder[2] is None
    assert session_card_id == _LEGACY_CARD_ID
    assert "fk_review_sessions_current_card_id_cards" in table_sql["review_sessions"]

    command.upgrade(alembic_config, "0005")

    revision, counts = _database_state(database_url)
    assert revision == "0005"
    assert counts == {
        "users": 1,
        "sources": 1,
        "cards": 1,
        "review_logs": 1,
        "review_sessions": 1,
        "reminders": 1,
        "processed_events": 1,
    }


def test_0006_upgrade_downgrade_reupgrade_preserves_review_logs(
    sqlite_database: tuple[str, Path],
    alembic_config: Config,
) -> None:
    database_url, _ = sqlite_database
    command.upgrade(alembic_config, "0005")

    engine = create_engine_from_url(database_url)
    try:
        _seed_legacy_rows(engine)
    finally:
        engine.dispose()

    command.upgrade(alembic_config, "0006")

    revision, counts = _database_state(database_url)
    assert revision == "0006"
    assert counts["review_logs"] == 1

    engine = create_engine_from_url(database_url)
    try:
        inspector = inspect(engine)
        columns = {
            column["name"]: column for column in inspector.get_columns("review_logs")
        }
        indexes = {index["name"] for index in inspector.get_indexes("review_logs")}
        with engine.connect() as connection:
            session_id = connection.execute(
                text("SELECT session_id FROM review_logs")
            ).scalar_one()
    finally:
        engine.dispose()

    assert columns["session_id"]["nullable"] is True
    assert "ix_review_logs_session_id" in indexes
    assert session_id is None

    command.downgrade(alembic_config, "0005")

    revision, counts = _database_state(database_url)
    assert revision == "0005"
    assert counts["review_logs"] == 1

    engine = create_engine_from_url(database_url)
    try:
        inspector = inspect(engine)
        downgraded_columns = {
            column["name"] for column in inspector.get_columns("review_logs")
        }
        downgraded_indexes = {
            index["name"] for index in inspector.get_indexes("review_logs")
        }
        with engine.connect() as connection:
            legacy_log = connection.execute(
                text("SELECT id, card_id, user_id, rating FROM review_logs")
            ).one()
    finally:
        engine.dispose()

    assert "session_id" not in downgraded_columns
    assert "ix_review_logs_session_id" not in downgraded_indexes
    assert legacy_log[0] == _LEGACY_LOG_ID
    assert legacy_log[1] == _LEGACY_CARD_ID
    assert legacy_log[2] == _LEGACY_USER_ID
    assert legacy_log[3] == 3

    command.upgrade(alembic_config, "0006")

    revision, counts = _database_state(database_url)
    assert revision == "0006"
    assert counts["review_logs"] == 1


def test_0007_upgrade_downgrade_reupgrade_preserves_processed_events(
    sqlite_database: tuple[str, Path],
    alembic_config: Config,
) -> None:
    database_url, _ = sqlite_database
    command.upgrade(alembic_config, "0006")

    event_id = "00000000-0000-0000-0000-000000000080"
    engine = create_engine_from_url(database_url)
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO processed_events "
                    "(id, event_id, status, attempts, last_error_type) "
                    "VALUES (:id, 'evt-legacy-recovery', 'failed', 2, 'RuntimeError')"
                ),
                {"id": event_id},
            )
    finally:
        engine.dispose()

    command.upgrade(alembic_config, "0007")

    revision, counts = _database_state(database_url)
    assert revision == "0007"
    assert counts["processed_events"] == 1

    engine = create_engine_from_url(database_url)
    try:
        inspector = inspect(engine)
        upgraded_columns = {
            column["name"]: column
            for column in inspector.get_columns("processed_events")
        }
        upgraded_indexes = {
            index["name"]: index
            for index in inspector.get_indexes("processed_events")
        }
        with engine.connect() as connection:
            legacy_event = connection.execute(
                text(
                    "SELECT event_id, status, attempts, last_error_type, "
                    "claim_token, message_id, chat_id, chat_type, "
                    "sender_open_id, sender_type, text "
                    "FROM processed_events"
                )
            ).one()
    finally:
        engine.dispose()

    recovery_columns = {
        "claim_token",
        "message_id",
        "chat_id",
        "chat_type",
        "sender_open_id",
        "sender_type",
        "text",
    }
    assert recovery_columns <= set(upgraded_columns)
    assert all(upgraded_columns[name]["nullable"] is True for name in recovery_columns)
    assert upgraded_indexes["ix_processed_events_status_updated_at"][
        "column_names"
    ] == ["status", "updated_at"]
    assert legacy_event[:4] == ("evt-legacy-recovery", "failed", 2, "RuntimeError")
    assert legacy_event[4:] == (None, None, None, None, None, None, None)

    command.downgrade(alembic_config, "0006")

    revision, counts = _database_state(database_url)
    assert revision == "0006"
    assert counts["processed_events"] == 1

    engine = create_engine_from_url(database_url)
    try:
        inspector = inspect(engine)
        downgraded_columns = {
            column["name"] for column in inspector.get_columns("processed_events")
        }
        downgraded_indexes = {
            index["name"] for index in inspector.get_indexes("processed_events")
        }
        with engine.connect() as connection:
            legacy_event = connection.execute(
                text(
                    "SELECT event_id, status, attempts, last_error_type "
                    "FROM processed_events"
                )
            ).one()
    finally:
        engine.dispose()

    assert not recovery_columns & downgraded_columns
    assert "ix_processed_events_status_updated_at" not in downgraded_indexes
    assert legacy_event == ("evt-legacy-recovery", "failed", 2, "RuntimeError")

    command.upgrade(alembic_config, "0007")

    revision, counts = _database_state(database_url)
    assert revision == "0007"
    assert counts["processed_events"] == 1

    engine = create_engine_from_url(database_url)
    try:
        with engine.connect() as connection:
            claim_token = connection.execute(
                text("SELECT claim_token FROM processed_events")
            ).scalar_one()
    finally:
        engine.dispose()

    assert claim_token is None


def test_0004_only_one_open_source_per_user(database_engine: Engine) -> None:
    with Session(database_engine) as session:
        first_user = _add_user(session, "ou_open_first")
        second_user = _add_user(session, "ou_open_second")
        session.commit()
        first_user_id = first_user.id
        second_user_id = second_user.id

    insert_sql = text(
        "INSERT INTO sources (id, user_id, content, status) "
        "VALUES (:id, :user_id, :content, :status)"
    )
    with database_engine.begin() as connection:
        connection.execute(
            insert_sql,
            {
                "id": "00000000-0000-0000-0000-0000000000b1",
                "user_id": first_user_id,
                "content": "第一个 pending",
                "status": "pending",
            },
        )

    with pytest.raises(IntegrityError), database_engine.begin() as connection:
        connection.execute(
            insert_sql,
            {
                "id": "00000000-0000-0000-0000-0000000000b2",
                "user_id": first_user_id,
                "content": "第二个 drafted",
                "status": "drafted",
            },
        )

    with database_engine.begin() as connection:
        for source_id, status in (
            ("00000000-0000-0000-0000-0000000000b3", "failed"),
            ("00000000-0000-0000-0000-0000000000b4", "accepted"),
            ("00000000-0000-0000-0000-0000000000b5", "discarded"),
        ):
            connection.execute(
                insert_sql,
                {
                    "id": source_id,
                    "user_id": first_user_id,
                    "content": f"非开放状态 {status}",
                    "status": status,
                },
            )
        connection.execute(
            text("UPDATE sources SET status = 'failed' WHERE id = :id"),
            {"id": "00000000-0000-0000-0000-0000000000b1"},
        )
        connection.execute(
            insert_sql,
            {
                "id": "00000000-0000-0000-0000-0000000000b6",
                "user_id": first_user_id,
                "content": "释放后可创建",
                "status": "pending",
            },
        )
        connection.execute(
            insert_sql,
            {
                "id": "00000000-0000-0000-0000-0000000000b7",
                "user_id": second_user_id,
                "content": "其他用户不受影响",
                "status": "drafted",
            },
        )

    with database_engine.connect() as connection:
        first_user_open = connection.execute(
            text(
                "SELECT COUNT(*) FROM sources "
                "WHERE user_id = :user_id AND status IN ('pending', 'drafted')"
            ),
            {"user_id": first_user_id},
        ).scalar_one()
        second_user_open = connection.execute(
            text(
                "SELECT COUNT(*) FROM sources "
                "WHERE user_id = :user_id AND status IN ('pending', 'drafted')"
            ),
            {"user_id": second_user_id},
        ).scalar_one()

    assert first_user_open == 1
    assert second_user_open == 1


def test_0003_source_message_id_unique_per_user(database_engine: Engine) -> None:
    with Session(database_engine) as session:
        first_user = _add_user(session, "ou_unique_first")
        second_user = _add_user(session, "ou_unique_second")
        session.commit()
        first_user_id = first_user.id
        second_user_id = second_user.id

    insert_sql = text(
        "INSERT INTO sources (id, user_id, external_message_id, content, status) "
        "VALUES (:id, :user_id, :external_message_id, :content, :status)"
    )
    with database_engine.begin() as connection:
        connection.execute(
            insert_sql,
            {
                "id": "00000000-0000-0000-0000-000000000050",
                "user_id": first_user_id,
                "external_message_id": "om_shared",
                "content": "第一条",
                "status": "accepted",
            },
        )
        connection.execute(
            insert_sql,
            {
                "id": "00000000-0000-0000-0000-000000000051",
                "user_id": first_user_id,
                "external_message_id": None,
                "content": "无消息 ID 一",
                "status": "failed",
            },
        )
        connection.execute(
            insert_sql,
            {
                "id": "00000000-0000-0000-0000-000000000052",
                "user_id": first_user_id,
                "external_message_id": None,
                "content": "无消息 ID 二",
                "status": "discarded",
            },
        )
        connection.execute(
            insert_sql,
            {
                "id": "00000000-0000-0000-0000-000000000053",
                "user_id": second_user_id,
                "external_message_id": "om_shared",
                "content": "其他用户",
                "status": "accepted",
            },
        )

    with pytest.raises(IntegrityError), database_engine.begin() as connection:
        connection.execute(
            insert_sql,
            {
                "id": "00000000-0000-0000-0000-000000000054",
                "user_id": first_user_id,
                "external_message_id": "om_shared",
                "content": "重复消息",
                "status": "failed",
            },
        )

    with database_engine.connect() as connection:
        count = connection.execute(text("SELECT COUNT(*) FROM sources")).scalar_one()
    assert count == 4


def test_0003_card_confidence_values_are_constrained(database_engine: Engine) -> None:
    with Session(database_engine) as session:
        user = _add_user(session, "ou_confidence")
        source = _add_source(session, user)
        session.commit()
        user_id = user.id
        source_id = source.id

    insert_sql = text(
        "INSERT INTO cards (id, user_id, source_id, front, back, confidence) "
        "VALUES (:id, :user_id, :source_id, :front, :back, :confidence)"
    )
    with database_engine.begin() as connection:
        connection.execute(
            insert_sql,
            {
                "id": "00000000-0000-0000-0000-000000000060",
                "user_id": user_id,
                "source_id": source_id,
                "front": "高置信",
                "back": "答案",
                "confidence": "high",
            },
        )
        connection.execute(
            insert_sql,
            {
                "id": "00000000-0000-0000-0000-000000000061",
                "user_id": user_id,
                "source_id": source_id,
                "front": "无置信",
                "back": "答案",
                "confidence": None,
            },
        )

    with pytest.raises(IntegrityError), database_engine.begin() as connection:
        connection.execute(
            insert_sql,
            {
                "id": "00000000-0000-0000-0000-000000000062",
                "user_id": user_id,
                "source_id": source_id,
                "front": "非法置信",
                "back": "答案",
                "confidence": "certain",
            },
        )

    with Session(database_engine) as session:
        high_card = session.get(Card, "00000000-0000-0000-0000-000000000060")
        null_card = session.get(Card, "00000000-0000-0000-0000-000000000061")

    assert high_card is not None
    assert high_card.confidence is Confidence.HIGH
    assert null_card is not None
    assert null_card.confidence is None


def test_processed_event_defaults_and_constraints(database_engine: Engine) -> None:
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO processed_events (id, event_id) "
                "VALUES (:id, :event_id)"
            ),
            {
                "id": "00000000-0000-0000-0000-000000000070",
                "event_id": "evt-default",
            },
        )

    with Session(database_engine) as session:
        event = session.get(ProcessedEvent, "00000000-0000-0000-0000-000000000070")

    assert event is not None
    assert event.status is ProcessedEventStatus.COMPLETED
    assert event.attempts == 1
    assert event.last_error_type is None
    assert event.updated_at is not None

    with pytest.raises(IntegrityError), database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO processed_events (id, event_id, status) "
                "VALUES (:id, :event_id, 'running')"
            ),
            {
                "id": "00000000-0000-0000-0000-000000000071",
                "event_id": "evt-invalid-status",
            },
        )

    with pytest.raises(IntegrityError), database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO processed_events (id, event_id, attempts) "
                "VALUES (:id, :event_id, 0)"
            ),
            {
                "id": "00000000-0000-0000-0000-000000000072",
                "event_id": "evt-invalid-attempts",
            },
        )

    with database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO processed_events "
                "(id, event_id, status, attempts, last_error_type) "
                "VALUES (:id, :event_id, 'failed', 2, 'RuntimeError')"
            ),
            {
                "id": "00000000-0000-0000-0000-000000000073",
                "event_id": "evt-failed",
            },
        )

    with Session(database_engine) as session:
        failed = session.get(ProcessedEvent, "00000000-0000-0000-0000-000000000073")

    assert failed is not None
    assert failed.status is ProcessedEventStatus.FAILED
    assert failed.attempts == 2
    assert failed.last_error_type == "RuntimeError"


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


def test_card_source_must_belong_to_same_user(database_engine: Engine) -> None:
    with Session(database_engine) as session:
        first_user = _add_user(session, "ou_first")
        second_user = _add_user(session, "ou_second")
        source = _add_source(session, first_user)
        same_user_card = _add_card(session, first_user, source)
        session.commit()
        first_user_id = first_user.id
        second_user_id = second_user.id
        source_id = source.id
        same_user_card_id = same_user_card.id

    with pytest.raises(IntegrityError), Session(database_engine) as session:
        session.add(
            Card(
                user_id=second_user_id,
                source_id=source_id,
                front="跨用户问题",
                back="跨用户答案",
            )
        )
        session.commit()

    with Session(database_engine) as session:
        cards = list(session.scalars(select(Card)))
        assert [card.id for card in cards] == [same_user_card_id]
        assert cards[0].user_id == first_user_id


def test_review_log_card_must_belong_to_same_user(database_engine: Engine) -> None:
    with Session(database_engine) as session:
        first_user = _add_user(session, "ou_log_first")
        second_user = _add_user(session, "ou_log_second")
        source = _add_source(session, first_user)
        card = _add_card(session, first_user, source)
        session.commit()
        card_id = card.id
        second_user_id = second_user.id

    reviewed_at = datetime(2026, 11, 2, 1, 30, tzinfo=UTC)
    with pytest.raises(IntegrityError), Session(database_engine) as session:
        session.add(
            ReviewLog(
                card_id=card_id,
                user_id=second_user_id,
                rating=int(ReviewRating.GOOD),
                reviewed_at=reviewed_at,
                due_before=reviewed_at,
                due_after=reviewed_at,
            )
        )
        session.commit()

    with Session(database_engine) as session:
        assert session.scalar(select(func.count()).select_from(ReviewLog)) == 0


def test_deleting_source_cascades_cards_review_logs_and_sessions(
    database_engine: Engine,
) -> None:
    with Session(database_engine) as session:
        user = _add_user(session, "ou_source_cascade")
        source = _add_source(session, user)
        card = _add_card(session, user, source)
        reviewed_at = datetime(2026, 11, 2, 1, 30, tzinfo=UTC)
        session.add(
            ReviewLog(
                card_id=card.id,
                user_id=user.id,
                rating=int(ReviewRating.GOOD),
                reviewed_at=reviewed_at,
                due_before=reviewed_at,
                due_after=reviewed_at,
            )
        )
        review_session = ReviewSession(user_id=user.id, current_card_id=card.id)
        session.add(review_session)
        session.commit()
        source_id = source.id
        card_id = card.id
        review_session_id = review_session.id

    with Session(database_engine) as session:
        stored_source = session.get(Source, source_id)
        assert stored_source is not None
        session.delete(stored_source)
        session.commit()

    with Session(database_engine) as session:
        assert session.get(Card, card_id) is None
        assert session.scalar(select(func.count()).select_from(ReviewLog)) == 0
        assert session.get(ReviewSession, review_session_id) is None


def test_review_log_session_foreign_key_keeps_log_on_session_delete(
    database_engine: Engine,
) -> None:
    reviewed_at = datetime(2026, 11, 2, 1, 30, tzinfo=UTC)
    with Session(database_engine) as session:
        user = _add_user(session, "ou_log_session")
        source = _add_source(session, user)
        card = _add_card(session, user, source)
        review_session = ReviewSession(user_id=user.id, current_card_id=card.id)
        session.add(review_session)
        session.flush()
        log = ReviewLog(
            card_id=card.id,
            user_id=user.id,
            session_id=review_session.id,
            rating=int(ReviewRating.GOOD),
            reviewed_at=reviewed_at,
            due_before=reviewed_at,
            due_after=reviewed_at,
        )
        session.add(log)
        session.commit()
        log_id = log.id
        card_id = card.id
        user_id = user.id
        review_session_id = review_session.id

    with Session(database_engine) as session:
        stored_log = session.get(ReviewLog, log_id)
        assert stored_log is not None
        assert stored_log.session_id == review_session_id

    with pytest.raises(IntegrityError), Session(database_engine) as session:
        session.add(
            ReviewLog(
                card_id=card_id,
                user_id=user_id,
                session_id="00000000-0000-0000-0000-0000000000ff",
                rating=int(ReviewRating.GOOD),
                reviewed_at=reviewed_at,
                due_before=reviewed_at,
                due_after=reviewed_at,
            )
        )
        session.commit()

    with Session(database_engine) as session:
        stored_session = session.get(ReviewSession, review_session_id)
        assert stored_session is not None
        session.delete(stored_session)
        session.commit()

    with Session(database_engine) as session:
        stored_log = session.get(ReviewLog, log_id)
        assert stored_log is not None
        assert stored_log.session_id is None
        assert stored_log.card_id == card_id


def test_review_session_current_card_must_belong_to_same_user(
    database_engine: Engine,
) -> None:
    with Session(database_engine) as session:
        first_user = _add_user(session, "ou_session_first")
        second_user = _add_user(session, "ou_session_second")
        source = _add_source(session, first_user)
        card = _add_card(session, first_user, source)
        session.commit()
        first_user_id = first_user.id
        second_user_id = second_user.id
        card_id = card.id

    with pytest.raises(IntegrityError), Session(database_engine) as session:
        session.add(
            ReviewSession(user_id=second_user_id, current_card_id=card_id)
        )
        session.commit()

    with Session(database_engine) as session:
        session.add(ReviewSession(user_id=first_user_id, current_card_id=card_id))
        session.commit()

    with Session(database_engine) as session:
        stored = session.scalars(select(ReviewSession)).one()
        assert stored.user_id == first_user_id
        assert stored.current_card_id == card_id


def test_deleting_current_card_cascades_review_session(
    database_engine: Engine,
) -> None:
    with Session(database_engine) as session:
        user = _add_user(session, "ou_session_cascade")
        source = _add_source(session, user)
        card = _add_card(session, user, source)
        review_session = ReviewSession(user_id=user.id, current_card_id=card.id)
        session.add(review_session)
        session.commit()
        card_id = card.id
        review_session_id = review_session.id

    with Session(database_engine) as session:
        stored_card = session.get(Card, card_id)
        assert stored_card is not None
        session.delete(stored_card)
        session.commit()

    with Session(database_engine) as session:
        assert session.get(ReviewSession, review_session_id) is None


def test_deleting_user_cascades_all_user_scoped_rows(database_engine: Engine) -> None:
    with Session(database_engine) as session:
        user = _add_user(session, "ou_user_cascade")
        source = _add_source(session, user)
        card = _add_card(session, user, source)
        reviewed_at = datetime(2026, 11, 2, 1, 30, tzinfo=UTC)
        session.add(
            ReviewLog(
                card_id=card.id,
                user_id=user.id,
                rating=int(ReviewRating.GOOD),
                reviewed_at=reviewed_at,
                due_before=reviewed_at,
                due_after=reviewed_at,
            )
        )
        session.add(ReviewSession(user_id=user.id, current_card_id=card.id))
        session.add(
            Reminder(
                user_id=user.id,
                local_date=date(2026, 11, 2),
                kind="daily_review",
            )
        )
        session.commit()
        user_id = user.id

    with Session(database_engine) as session:
        stored_user = session.get(User, user_id)
        assert stored_user is not None
        session.delete(stored_user)
        session.commit()

    with Session(database_engine) as session:
        assert session.scalar(select(func.count()).select_from(User)) == 0
        assert session.scalar(select(func.count()).select_from(Source)) == 0
        assert session.scalar(select(func.count()).select_from(Card)) == 0
        assert session.scalar(select(func.count()).select_from(ReviewLog)) == 0
        assert session.scalar(select(func.count()).select_from(ReviewSession)) == 0
        assert session.scalar(select(func.count()).select_from(Reminder)) == 0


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


def test_reminder_delivery_state_defaults_and_constraints(
    database_engine: Engine,
) -> None:
    with Session(database_engine) as session:
        user = _add_user(session, "ou_reminder_state")
        session.commit()
        user_id = user.id

    with database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO reminders (id, user_id, local_date, kind, sent_at) "
                "VALUES (:id, :user_id, '2026-11-02', 'daily', "
                "'2026-11-02 01:00:00.000000')"
            ),
            {
                "id": "00000000-0000-0000-0000-000000000013",
                "user_id": user_id,
            },
        )

    with Session(database_engine) as session:
        reminder = session.get(Reminder, "00000000-0000-0000-0000-000000000013")

    assert reminder is not None
    assert reminder.status is ReminderStatus.SENT
    assert reminder.attempts == 1
    assert reminder.last_error_type is None
    assert reminder.updated_at is not None
    assert reminder.sent_at == datetime(2026, 11, 2, 1, 0, tzinfo=UTC)

    with pytest.raises(IntegrityError), database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO reminders (id, user_id, local_date, kind, status) "
                "VALUES (:id, :user_id, '2026-11-03', 'daily', 'pending')"
            ),
            {
                "id": "00000000-0000-0000-0000-000000000014",
                "user_id": user_id,
            },
        )

    with pytest.raises(IntegrityError), database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO reminders (id, user_id, local_date, kind, attempts) "
                "VALUES (:id, :user_id, '2026-11-03', 'daily', 0)"
            ),
            {
                "id": "00000000-0000-0000-0000-000000000015",
                "user_id": user_id,
            },
        )

    with database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO reminders "
                "(id, user_id, local_date, kind, status, attempts, last_error_type) "
                "VALUES (:id, :user_id, '2026-11-03', 'daily', 'failed', 2, "
                "'RuntimeError')"
            ),
            {
                "id": "00000000-0000-0000-0000-000000000016",
                "user_id": user_id,
            },
        )

    with Session(database_engine) as session:
        failed = session.get(Reminder, "00000000-0000-0000-0000-000000000016")

    assert failed is not None
    assert failed.status is ReminderStatus.FAILED
    assert failed.attempts == 2
    assert failed.last_error_type == "RuntimeError"
    assert failed.sent_at is None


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


def test_source_status_values_are_constrained(database_engine: Engine) -> None:
    with Session(database_engine) as session:
        user = _add_user(session, "ou_source_status")
        session.commit()
        user_id = user.id

    insert_sql = text(
        "INSERT INTO sources (id, user_id, content, status) "
        "VALUES (:id, :user_id, :content, :status)"
    )
    with pytest.raises(IntegrityError), database_engine.begin() as connection:
        connection.execute(
            insert_sql,
            {
                "id": "00000000-0000-0000-0000-000000000030",
                "user_id": user_id,
                "content": "非法状态",
                "status": "processing",
            },
        )

    default_source_id = "00000000-0000-0000-0000-000000000031"
    accepted_source_id = "00000000-0000-0000-0000-000000000032"
    discarded_source_id = "00000000-0000-0000-0000-000000000033"
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO sources (id, user_id, content) "
                "VALUES (:id, :user_id, :content)"
            ),
            {
                "id": default_source_id,
                "user_id": user_id,
                "content": "默认状态",
            },
        )
        connection.execute(
            insert_sql,
            {
                "id": accepted_source_id,
                "user_id": user_id,
                "content": "已接受",
                "status": "accepted",
            },
        )
        connection.execute(
            insert_sql,
            {
                "id": discarded_source_id,
                "user_id": user_id,
                "content": "已丢弃",
                "status": "discarded",
            },
        )

    with Session(database_engine) as session:
        default_source = session.get(Source, default_source_id)
        accepted_source = session.get(Source, accepted_source_id)
        discarded_source = session.get(Source, discarded_source_id)

    assert default_source is not None
    assert accepted_source is not None
    assert discarded_source is not None
    assert default_source.status is SourceStatus.PENDING
    assert accepted_source.status is SourceStatus.ACCEPTED
    assert discarded_source.status is SourceStatus.DISCARDED


def test_review_step_values_are_constrained(database_engine: Engine) -> None:
    with Session(database_engine) as session:
        default_user = _add_user(session, "ou_step_default")
        invalid_user = _add_user(session, "ou_step_invalid")
        revealed_user = _add_user(session, "ou_step_revealed")
        session.commit()
        default_user_id = default_user.id
        invalid_user_id = invalid_user.id
        revealed_user_id = revealed_user.id

    with pytest.raises(IntegrityError), database_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO review_sessions (id, user_id, step) "
                "VALUES (:id, :user_id, :step)"
            ),
            {
                "id": "00000000-0000-0000-0000-000000000040",
                "user_id": invalid_user_id,
                "step": "presenting",
            },
        )

    default_session_id = "00000000-0000-0000-0000-000000000041"
    revealed_session_id = "00000000-0000-0000-0000-000000000042"
    with database_engine.begin() as connection:
        connection.execute(
            text("INSERT INTO review_sessions (id, user_id) VALUES (:id, :user_id)"),
            {"id": default_session_id, "user_id": default_user_id},
        )
        connection.execute(
            text(
                "INSERT INTO review_sessions (id, user_id, step) "
                "VALUES (:id, :user_id, :step)"
            ),
            {
                "id": revealed_session_id,
                "user_id": revealed_user_id,
                "step": "answer_revealed",
            },
        )

    with Session(database_engine) as session:
        default_session = session.get(ReviewSession, default_session_id)
        revealed_session = session.get(ReviewSession, revealed_session_id)

    assert default_session is not None
    assert revealed_session is not None
    assert default_session.step is ReviewStep.AWAITING_REVIEW
    assert revealed_session.step is ReviewStep.ANSWER_REVEALED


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
