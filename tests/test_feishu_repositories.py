from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from app.db.engine import create_engine_from_url
from app.db.models import ProcessedEvent, User
from app.repositories.processed_events import claim_event, release_event
from app.repositories.users import upsert_feishu_user


@pytest.fixture
def database_engine(migrated_database: tuple[str, Path]) -> Iterator[Engine]:
    database_url, _ = migrated_database
    engine = create_engine_from_url(database_url)
    yield engine
    engine.dispose()


@pytest.fixture
def session(database_engine: Engine) -> Iterator[Session]:
    with Session(database_engine, expire_on_commit=False) as session:
        yield session


def test_upsert_creates_feishu_user(session: Session) -> None:
    user = upsert_feishu_user(session, open_id="ou_1", chat_id="oc_1")

    assert user.channel == "feishu"
    assert user.external_id == "ou_1"
    assert user.chat_id == "oc_1"
    assert user.id
    assert user.created_at is not None
    assert user.updated_at is not None


def test_upsert_updates_existing_user_chat_id(session: Session) -> None:
    user = upsert_feishu_user(session, open_id="ou_1", chat_id="oc_1")
    user_id = user.id
    user.updated_at = datetime.now(UTC) - timedelta(days=1)
    session.commit()

    updated = upsert_feishu_user(session, open_id="ou_1", chat_id="oc_2")

    assert updated.id == user_id
    assert updated.chat_id == "oc_2"
    assert updated.updated_at > datetime.now(UTC) - timedelta(minutes=1)
    user_count = session.scalar(select(func.count()).select_from(User))
    assert user_count == 1


def test_upsert_keeps_users_with_different_open_ids_separate(session: Session) -> None:
    first = upsert_feishu_user(session, open_id="ou_1", chat_id="oc_1")
    second = upsert_feishu_user(session, open_id="ou_2", chat_id="oc_2")

    assert first.id != second.id
    user_count = session.scalar(select(func.count()).select_from(User))
    assert user_count == 2


def test_claim_event_returns_true_once(session: Session) -> None:
    assert claim_event(session, "evt-1") is True
    assert claim_event(session, "evt-1") is False

    events = session.scalars(select(ProcessedEvent)).all()
    assert [event.event_id for event in events] == ["evt-1"]
    assert events[0].processed_at is not None


def test_claim_event_rolls_back_after_conflict(session: Session) -> None:
    assert claim_event(session, "evt-1") is True
    assert claim_event(session, "evt-1") is False

    assert claim_event(session, "evt-2") is True
    event_ids = set(session.scalars(select(ProcessedEvent.event_id)).all())
    assert event_ids == {"evt-1", "evt-2"}


def test_release_event_allows_reclaim(session: Session) -> None:
    assert claim_event(session, "evt-1") is True

    release_event(session, "evt-1")

    assert session.scalar(select(ProcessedEvent).where(ProcessedEvent.event_id == "evt-1")) is None
    assert claim_event(session, "evt-1") is True


def test_release_unknown_event_is_noop(session: Session) -> None:
    release_event(session, "evt-missing")

    event_count = session.scalar(select(func.count()).select_from(ProcessedEvent))
    assert event_count == 0
