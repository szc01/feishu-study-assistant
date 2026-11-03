from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, cast

from sqlalchemy import and_, or_, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import ProcessedEvent
from app.domain.types import ProcessedEventStatus

LEASE_DURATION = timedelta(minutes=5)


def claim_event(session: Session, event_id: str, now: datetime) -> bool:
    claim_time = _normalize_now(now)
    session.add(
        ProcessedEvent(
            event_id=event_id,
            status=ProcessedEventStatus.PROCESSING,
            attempts=1,
            last_error_type=None,
            processed_at=claim_time,
            updated_at=claim_time,
        )
    )
    try:
        session.commit()
        return True
    except IntegrityError:
        session.rollback()

    stale_before = claim_time - LEASE_DURATION
    result = cast(
        CursorResult[Any],
        session.execute(
            update(ProcessedEvent)
            .where(
                ProcessedEvent.event_id == event_id,
                or_(
                    ProcessedEvent.status == ProcessedEventStatus.FAILED,
                    and_(
                        ProcessedEvent.status == ProcessedEventStatus.PROCESSING,
                        ProcessedEvent.updated_at < stale_before,
                    ),
                ),
            )
            .values(
                status=ProcessedEventStatus.PROCESSING,
                attempts=ProcessedEvent.attempts + 1,
                updated_at=claim_time,
                last_error_type=None,
            )
        ),
    )
    session.commit()
    return result.rowcount == 1


def mark_event_completed(session: Session, event_id: str, now: datetime) -> None:
    completed_at = _normalize_now(now)
    session.execute(
        update(ProcessedEvent)
        .where(ProcessedEvent.event_id == event_id)
        .values(
            status=ProcessedEventStatus.COMPLETED,
            updated_at=completed_at,
            last_error_type=None,
        )
    )
    session.commit()


def mark_event_failed(
    session: Session,
    event_id: str,
    error_type: str,
    now: datetime,
) -> None:
    failed_at = _normalize_now(now)
    session.execute(
        update(ProcessedEvent)
        .where(ProcessedEvent.event_id == event_id)
        .values(
            status=ProcessedEventStatus.FAILED,
            updated_at=failed_at,
            last_error_type=error_type[:64],
        )
    )
    session.commit()


def _normalize_now(now: datetime) -> datetime:
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now 必须包含时区信息")
    return now.astimezone(UTC)
