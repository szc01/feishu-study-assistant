from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from sqlalchemy import and_, case, or_, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from app.channels.base import IncomingTextMessage
from app.db.models import ProcessedEvent
from app.domain.types import ProcessedEventStatus, new_uuid

LEASE_DURATION = timedelta(minutes=5)
MAX_TOTAL_ATTEMPTS = 5


@dataclass(frozen=True, slots=True)
class EventClaim:
    event_id: str
    claim_token: str


def claim_event(
    session: Session,
    message: IncomingTextMessage,
    now: datetime,
    *,
    allow_processing: bool = False,
) -> EventClaim | None:
    claim_time = _normalize_now(now)
    claim_token = new_uuid()
    session.add(
        ProcessedEvent(
            event_id=message.event_id,
            status=ProcessedEventStatus.PROCESSING,
            attempts=1,
            last_error_type=None,
            claim_token=claim_token,
            message_id=message.message_id,
            chat_id=message.chat_id,
            chat_type=message.chat_type,
            sender_open_id=message.sender_open_id,
            sender_type=message.sender_type,
            text=message.text,
            processed_at=claim_time,
            updated_at=claim_time,
        )
    )
    try:
        session.commit()
        return EventClaim(event_id=message.event_id, claim_token=claim_token)
    except IntegrityError:
        session.rollback()

    stale_before = claim_time - LEASE_DURATION
    status_condition: ColumnElement[bool]
    if allow_processing:
        status_condition = ProcessedEvent.status.in_(
            (ProcessedEventStatus.FAILED, ProcessedEventStatus.PROCESSING)
        )
    else:
        status_condition = or_(
            ProcessedEvent.status == ProcessedEventStatus.FAILED,
            and_(
                ProcessedEvent.status == ProcessedEventStatus.PROCESSING,
                ProcessedEvent.updated_at < stale_before,
            ),
        )

    result = cast(
        CursorResult[Any],
        session.execute(
            update(ProcessedEvent)
            .where(
                ProcessedEvent.event_id == message.event_id,
                ProcessedEvent.attempts < MAX_TOTAL_ATTEMPTS,
                status_condition,
            )
            .values(
                status=ProcessedEventStatus.PROCESSING,
                attempts=ProcessedEvent.attempts + 1,
                claim_token=claim_token,
                message_id=message.message_id,
                chat_id=message.chat_id,
                chat_type=message.chat_type,
                sender_open_id=message.sender_open_id,
                sender_type=message.sender_type,
                text=message.text,
                updated_at=claim_time,
                last_error_type=None,
            )
        ),
    )
    session.commit()
    if result.rowcount != 1:
        return None
    return EventClaim(event_id=message.event_id, claim_token=claim_token)


def mark_event_completed(session: Session, claim: EventClaim, now: datetime) -> bool:
    completed_at = _normalize_now(now)
    result = cast(
        CursorResult[Any],
        session.execute(
            update(ProcessedEvent)
            .where(
                ProcessedEvent.event_id == claim.event_id,
                ProcessedEvent.claim_token == claim.claim_token,
                ProcessedEvent.status == ProcessedEventStatus.PROCESSING,
            )
            .values(
                status=ProcessedEventStatus.COMPLETED,
                updated_at=completed_at,
                last_error_type=None,
                claim_token=None,
                message_id=None,
                chat_id=None,
                chat_type=None,
                sender_open_id=None,
                sender_type=None,
                text=None,
            )
        ),
    )
    session.commit()
    return result.rowcount == 1


def mark_event_failed(
    session: Session,
    claim: EventClaim,
    error_type: str,
    now: datetime,
) -> bool:
    failed_at = _normalize_now(now)
    permanent_failure = ProcessedEvent.attempts >= MAX_TOTAL_ATTEMPTS
    result = cast(
        CursorResult[Any],
        session.execute(
            update(ProcessedEvent)
            .where(
                ProcessedEvent.event_id == claim.event_id,
                ProcessedEvent.claim_token == claim.claim_token,
                ProcessedEvent.status == ProcessedEventStatus.PROCESSING,
            )
            .values(
                status=ProcessedEventStatus.FAILED,
                updated_at=failed_at,
                last_error_type=error_type[:64],
                claim_token=case(
                    (permanent_failure, None),
                    else_=ProcessedEvent.claim_token,
                ),
                message_id=case(
                    (permanent_failure, None),
                    else_=ProcessedEvent.message_id,
                ),
                chat_id=case(
                    (permanent_failure, None),
                    else_=ProcessedEvent.chat_id,
                ),
                chat_type=case(
                    (permanent_failure, None),
                    else_=ProcessedEvent.chat_type,
                ),
                sender_open_id=case(
                    (permanent_failure, None),
                    else_=ProcessedEvent.sender_open_id,
                ),
                sender_type=case(
                    (permanent_failure, None),
                    else_=ProcessedEvent.sender_type,
                ),
                text=case(
                    (permanent_failure, None),
                    else_=ProcessedEvent.text,
                ),
            )
        ),
    )
    session.commit()
    return result.rowcount == 1


def find_recoverable_messages(
    session: Session,
    *,
    limit: int,
) -> list[IncomingTextMessage]:
    if limit <= 0:
        return []
    rows = session.scalars(
        select(ProcessedEvent)
        .where(
            ProcessedEvent.status.in_(
                (ProcessedEventStatus.PROCESSING, ProcessedEventStatus.FAILED)
            ),
            ProcessedEvent.attempts < MAX_TOTAL_ATTEMPTS,
            ProcessedEvent.claim_token.is_not(None),
            ProcessedEvent.message_id.is_not(None),
            ProcessedEvent.chat_id.is_not(None),
            ProcessedEvent.chat_type.is_not(None),
            ProcessedEvent.sender_open_id.is_not(None),
            ProcessedEvent.sender_type.is_not(None),
            ProcessedEvent.text.is_not(None),
        )
        .order_by(ProcessedEvent.updated_at, ProcessedEvent.id)
        .limit(limit)
    ).all()
    return [
        IncomingTextMessage(
            event_id=row.event_id,
            message_id=cast(str, row.message_id),
            chat_id=cast(str, row.chat_id),
            chat_type=cast(str, row.chat_type),
            sender_open_id=cast(str, row.sender_open_id),
            sender_type=cast(str, row.sender_type),
            text=cast(str, row.text),
        )
        for row in rows
    ]


def _normalize_now(now: datetime) -> datetime:
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now 必须包含时区信息")
    return now.astimezone(UTC)
