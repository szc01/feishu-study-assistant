from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from app.db.engine import create_engine_from_url
from app.db.models import ProcessedEvent
from app.domain.types import ProcessedEventStatus
from app.repositories.processed_events import (
    claim_event,
    mark_event_completed,
    mark_event_failed,
)

_NOW = datetime(2026, 11, 3, 12, 0, tzinfo=UTC)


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


def _event(session: Session, event_id: str = "evt-1") -> ProcessedEvent:
    event = session.scalar(
        select(ProcessedEvent).where(ProcessedEvent.event_id == event_id)
    )
    assert event is not None
    return event


def test_claim_new_event_creates_processing_lease(session: Session) -> None:
    assert claim_event(session, "evt-1", _NOW) is True

    event = _event(session)
    assert event.status is ProcessedEventStatus.PROCESSING
    assert event.attempts == 1
    assert event.updated_at == _NOW
    assert event.processed_at == _NOW
    assert event.last_error_type is None


def test_completed_event_is_not_reclaimed(session: Session) -> None:
    assert claim_event(session, "evt-1", _NOW) is True
    mark_event_completed(session, "evt-1", _NOW)

    assert claim_event(session, "evt-1", _NOW + timedelta(minutes=10)) is False

    event = _event(session)
    assert event.status is ProcessedEventStatus.COMPLETED
    assert event.attempts == 1


def test_failed_event_can_be_reclaimed_with_incremented_attempts(
    session: Session,
) -> None:
    assert claim_event(session, "evt-1", _NOW) is True
    mark_event_failed(session, "evt-1", "RuntimeError", _NOW)

    assert claim_event(session, "evt-1", _NOW + timedelta(seconds=1)) is True

    event = _event(session)
    assert event.status is ProcessedEventStatus.PROCESSING
    assert event.attempts == 2
    assert event.updated_at == _NOW + timedelta(seconds=1)
    assert event.last_error_type is None


def test_fresh_processing_lease_is_not_reclaimed(session: Session) -> None:
    assert claim_event(session, "evt-1", _NOW) is True

    assert claim_event(session, "evt-1", _NOW + timedelta(minutes=4)) is False

    event = _event(session)
    assert event.status is ProcessedEventStatus.PROCESSING
    assert event.attempts == 1


def test_stale_processing_lease_is_reclaimed(session: Session) -> None:
    assert claim_event(session, "evt-1", _NOW) is True

    assert claim_event(session, "evt-1", _NOW + timedelta(minutes=5, seconds=1)) is True

    event = _event(session)
    assert event.status is ProcessedEventStatus.PROCESSING
    assert event.attempts == 2


def test_processing_lease_at_exactly_five_minutes_is_still_fresh(
    session: Session,
) -> None:
    assert claim_event(session, "evt-1", _NOW) is True

    assert claim_event(session, "evt-1", _NOW + timedelta(minutes=5)) is False


def test_mark_failed_keeps_record_and_error_type(session: Session) -> None:
    assert claim_event(session, "evt-1", _NOW) is True

    mark_event_failed(session, "evt-1", "CardGenerationProviderError", _NOW)

    event = _event(session)
    assert event.status is ProcessedEventStatus.FAILED
    assert event.attempts == 1
    assert event.last_error_type == "CardGenerationProviderError"
    assert event.updated_at == _NOW


def test_mark_completed_clears_previous_error_type(session: Session) -> None:
    assert claim_event(session, "evt-1", _NOW) is True
    mark_event_failed(session, "evt-1", "RuntimeError", _NOW)
    assert claim_event(session, "evt-1", _NOW + timedelta(seconds=1)) is True

    mark_event_completed(session, "evt-1", _NOW + timedelta(seconds=2))

    event = _event(session)
    assert event.status is ProcessedEventStatus.COMPLETED
    assert event.attempts == 2
    assert event.last_error_type is None


def test_claim_rejects_naive_time(session: Session) -> None:
    with pytest.raises(ValueError, match="时区"):
        claim_event(session, "evt-1", datetime(2026, 11, 3, 12, 0))

    assert session.scalar(select(ProcessedEvent)) is None


def test_two_sessions_cannot_claim_the_same_new_event(
    database_engine: Engine,
) -> None:
    with Session(database_engine) as first, Session(database_engine) as second:
        assert claim_event(first, "evt-1", _NOW) is True
        assert claim_event(second, "evt-1", _NOW) is False

    with Session(database_engine) as session:
        assert _event(session).attempts == 1
