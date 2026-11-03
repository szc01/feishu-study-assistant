from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from app.channels.base import IncomingTextMessage
from app.db.engine import create_engine_from_url
from app.db.models import ProcessedEvent
from app.domain.types import ProcessedEventStatus
from app.repositories.processed_events import (
    MAX_TOTAL_ATTEMPTS,
    EventClaim,
    claim_event,
    find_recoverable_messages,
    mark_event_completed,
    mark_event_failed,
)

_NOW = datetime(2026, 11, 4, 12, 0, tzinfo=UTC)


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


def _message(
    *,
    event_id: str = "evt-1",
    message_id: str = "om_1",
    chat_id: str = "oc_1",
    text: str = "私密学习内容",
) -> IncomingTextMessage:
    return IncomingTextMessage(
        event_id=event_id,
        message_id=message_id,
        chat_id=chat_id,
        chat_type="p2p",
        sender_open_id="ou_1",
        sender_type="user",
        text=text,
    )


def _event(session: Session, event_id: str = "evt-1") -> ProcessedEvent:
    event = session.scalar(
        select(ProcessedEvent).where(ProcessedEvent.event_id == event_id)
    )
    assert event is not None
    return event


def _claim(
    session: Session,
    message: IncomingTextMessage,
    now: datetime,
    *,
    allow_processing: bool = False,
) -> EventClaim:
    claim = claim_event(session, message, now, allow_processing=allow_processing)
    assert claim is not None
    return claim


def test_claim_new_event_persists_payload_and_token(session: Session) -> None:
    message = _message(text="需要恢复的私密内容")

    claim = _claim(session, message, _NOW)

    assert claim.event_id == "evt-1"
    assert len(claim.claim_token) == 36
    event = _event(session)
    assert event.status is ProcessedEventStatus.PROCESSING
    assert event.attempts == 1
    assert event.claim_token == claim.claim_token
    assert event.message_id == "om_1"
    assert event.chat_id == "oc_1"
    assert event.chat_type == "p2p"
    assert event.sender_open_id == "ou_1"
    assert event.sender_type == "user"
    assert event.text == "需要恢复的私密内容"
    assert event.updated_at == _NOW
    assert event.processed_at == _NOW
    assert event.last_error_type is None


def test_duplicate_delivery_only_claims_once(session: Session) -> None:
    message = _message()

    first = _claim(session, message, _NOW)
    assert claim_event(session, message, _NOW) is None

    event = _event(session)
    assert event.status is ProcessedEventStatus.PROCESSING
    assert event.attempts == 1
    assert event.claim_token == first.claim_token


def test_two_sessions_cannot_claim_the_same_new_event(
    database_engine: Engine,
) -> None:
    message = _message()

    with Session(database_engine) as first, Session(database_engine) as second:
        assert claim_event(first, message, _NOW) is not None
        assert claim_event(second, message, _NOW) is None

    with Session(database_engine) as session:
        event = _event(session)
        assert event.status is ProcessedEventStatus.PROCESSING
        assert event.attempts == 1


def test_completed_event_is_not_reclaimed(session: Session) -> None:
    message = _message()
    claim = _claim(session, message, _NOW)
    assert mark_event_completed(session, claim, _NOW) is True

    assert claim_event(session, message, _NOW + timedelta(minutes=10)) is None

    event = _event(session)
    assert event.status is ProcessedEventStatus.COMPLETED
    assert event.attempts == 1


def test_failed_event_can_be_reclaimed_with_rotated_token(
    session: Session,
) -> None:
    message = _message()
    first = _claim(session, message, _NOW)
    assert mark_event_failed(session, first, "RuntimeError", _NOW) is True

    second = _claim(session, message, _NOW + timedelta(seconds=1))

    assert second.claim_token != first.claim_token
    event = _event(session)
    assert event.status is ProcessedEventStatus.PROCESSING
    assert event.attempts == 2
    assert event.claim_token == second.claim_token
    assert event.updated_at == _NOW + timedelta(seconds=1)
    assert event.last_error_type is None
    assert event.text == message.text


def test_fresh_processing_lease_is_not_reclaimed(session: Session) -> None:
    message = _message()
    _claim(session, message, _NOW)

    assert claim_event(session, message, _NOW + timedelta(minutes=4)) is None

    event = _event(session)
    assert event.status is ProcessedEventStatus.PROCESSING
    assert event.attempts == 1


def test_stale_processing_lease_is_reclaimed(session: Session) -> None:
    message = _message()
    first = _claim(session, message, _NOW)

    second = _claim(
        session,
        message,
        _NOW + timedelta(minutes=5, seconds=1),
    )

    assert second.claim_token != first.claim_token
    event = _event(session)
    assert event.status is ProcessedEventStatus.PROCESSING
    assert event.attempts == 2


def test_processing_lease_at_exactly_five_minutes_is_still_fresh(
    session: Session,
) -> None:
    message = _message()
    _claim(session, message, _NOW)

    assert claim_event(session, message, _NOW + timedelta(minutes=5)) is None


def test_recovery_claim_can_take_fresh_processing_lease(session: Session) -> None:
    message = _message()
    first = _claim(session, message, _NOW)

    second = _claim(session, message, _NOW, allow_processing=True)

    assert second.claim_token != first.claim_token
    event = _event(session)
    assert event.status is ProcessedEventStatus.PROCESSING
    assert event.attempts == 2
    assert event.claim_token == second.claim_token


def test_old_token_cannot_complete_or_fail_after_reclaim(session: Session) -> None:
    message = _message()
    old = _claim(session, message, _NOW)
    new = _claim(session, message, _NOW, allow_processing=True)

    assert mark_event_completed(session, old, _NOW) is False
    assert mark_event_failed(session, old, "RuntimeError", _NOW) is False

    event = _event(session)
    assert event.status is ProcessedEventStatus.PROCESSING
    assert event.attempts == 2
    assert event.claim_token == new.claim_token
    assert event.last_error_type is None

    assert mark_event_completed(session, new, _NOW) is True
    assert _event(session).status is ProcessedEventStatus.COMPLETED


def test_mark_failed_keeps_record_and_error_type(session: Session) -> None:
    claim = _claim(session, _message(), _NOW)

    assert mark_event_failed(session, claim, "CardGenerationProviderError", _NOW) is True

    event = _event(session)
    assert event.status is ProcessedEventStatus.FAILED
    assert event.attempts == 1
    assert event.last_error_type == "CardGenerationProviderError"
    assert event.updated_at == _NOW
    assert event.claim_token == claim.claim_token
    assert event.text is not None


def test_mark_completed_clears_payload_and_previous_error(session: Session) -> None:
    message = _message()
    first = _claim(session, message, _NOW)
    assert mark_event_failed(session, first, "RuntimeError", _NOW) is True
    second = _claim(session, message, _NOW + timedelta(seconds=1))

    assert mark_event_completed(session, second, _NOW + timedelta(seconds=2)) is True

    event = _event(session)
    assert event.status is ProcessedEventStatus.COMPLETED
    assert event.attempts == 2
    assert event.last_error_type is None
    _assert_payload_cleared(event)


def test_permanent_failure_at_attempt_cap_clears_payload(session: Session) -> None:
    message = _message()
    claim = _claim(session, message, _NOW)

    for attempt in range(1, MAX_TOTAL_ATTEMPTS):
        assert mark_event_failed(session, claim, "RuntimeError", _NOW) is True
        claim = _claim(
            session,
            message,
            _NOW + timedelta(seconds=attempt),
        )

    assert _event(session).attempts == MAX_TOTAL_ATTEMPTS
    assert mark_event_failed(session, claim, "RuntimeError", _NOW) is True

    event = _event(session)
    assert event.status is ProcessedEventStatus.FAILED
    assert event.attempts == MAX_TOTAL_ATTEMPTS
    assert event.last_error_type == "RuntimeError"
    _assert_payload_cleared(event)

    assert (
        claim_event(
            session,
            message,
            _NOW + timedelta(minutes=10),
            allow_processing=True,
        )
        is None
    )
    assert _event(session).attempts == MAX_TOTAL_ATTEMPTS


def test_recovery_claim_respects_attempt_cap(session: Session) -> None:
    message = _message()
    claim = _claim(session, message, _NOW)

    for attempt in range(1, MAX_TOTAL_ATTEMPTS):
        assert mark_event_failed(session, claim, "RuntimeError", _NOW) is True
        claim = _claim(session, message, _NOW + timedelta(seconds=attempt))

    assert _event(session).status is ProcessedEventStatus.PROCESSING
    assert (
        claim_event(session, message, _NOW, allow_processing=True) is None
    )
    assert _event(session).attempts == MAX_TOTAL_ATTEMPTS
    assert _event(session).claim_token == claim.claim_token


def test_find_recoverable_messages_filters_and_orders(session: Session) -> None:
    later = _message(event_id="evt-later", message_id="om_later")
    earlier = _message(event_id="evt-earlier", message_id="om_earlier")
    later_claim = _claim(session, later, _NOW + timedelta(seconds=3))
    earlier_claim = _claim(session, earlier, _NOW + timedelta(seconds=2))
    assert (
        mark_event_failed(
            session,
            later_claim,
            "RuntimeError",
            _NOW + timedelta(seconds=3),
        )
        is True
    )
    assert (
        mark_event_failed(
            session,
            earlier_claim,
            "RuntimeError",
            _NOW + timedelta(seconds=2),
        )
        is True
    )

    completed_message = _message(event_id="evt-completed")
    completed_claim = _claim(session, completed_message, _NOW)
    assert mark_event_completed(session, completed_claim, _NOW) is True

    session.add(
        ProcessedEvent(
            event_id="evt-legacy",
            status=ProcessedEventStatus.PROCESSING,
            attempts=1,
            processed_at=_NOW,
            updated_at=_NOW,
        )
    )
    session.commit()

    messages = find_recoverable_messages(session, limit=10)

    assert [message.event_id for message in messages] == [
        "evt-earlier",
        "evt-later",
    ]
    assert messages[0].text == earlier.text
    assert messages[1].message_id == "om_later"
    assert [message.event_id for message in find_recoverable_messages(session, limit=1)] == [
        "evt-earlier"
    ]
    assert find_recoverable_messages(session, limit=0) == []


def test_find_recoverable_messages_excludes_permanent_failures(
    session: Session,
) -> None:
    message = _message()
    claim = _claim(session, message, _NOW)
    for attempt in range(1, MAX_TOTAL_ATTEMPTS):
        assert mark_event_failed(session, claim, "RuntimeError", _NOW) is True
        claim = _claim(session, message, _NOW + timedelta(seconds=attempt))
    assert mark_event_failed(session, claim, "RuntimeError", _NOW) is True

    assert find_recoverable_messages(session, limit=10) == []


def test_claim_rejects_naive_time(session: Session) -> None:
    with pytest.raises(ValueError, match="时区"):
        claim_event(session, _message(), datetime(2026, 11, 4, 12, 0))

    assert session.scalar(select(ProcessedEvent)) is None


def _assert_payload_cleared(event: ProcessedEvent) -> None:
    assert event.claim_token is None
    assert event.message_id is None
    assert event.chat_id is None
    assert event.chat_type is None
    assert event.sender_open_id is None
    assert event.sender_type is None
    assert event.text is None
