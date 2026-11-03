from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any, cast

from sqlalchemy import and_, or_, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import Reminder
from app.domain.types import ReminderStatus

DELIVERY_LEASE = timedelta(minutes=5)
MAX_SEND_ATTEMPTS = 3


def claim_reminder(
    session: Session,
    user_id: str,
    local_date: date,
    kind: str,
    now: datetime,
) -> bool:
    claim_time = _normalize_now(now)
    session.add(
        Reminder(
            user_id=user_id,
            local_date=local_date,
            kind=kind,
            status=ReminderStatus.DELIVERING,
            attempts=1,
            last_error_type=None,
            updated_at=claim_time,
        )
    )
    try:
        session.commit()
        return True
    except IntegrityError:
        session.rollback()

    stale_before = claim_time - DELIVERY_LEASE
    result = cast(
        CursorResult[Any],
        session.execute(
            update(Reminder)
            .where(
                Reminder.user_id == user_id,
                Reminder.local_date == local_date,
                Reminder.kind == kind,
                Reminder.attempts < MAX_SEND_ATTEMPTS,
                or_(
                    Reminder.status == ReminderStatus.FAILED,
                    and_(
                        Reminder.status == ReminderStatus.DELIVERING,
                        Reminder.updated_at < stale_before,
                    ),
                ),
            )
            .values(
                status=ReminderStatus.DELIVERING,
                attempts=Reminder.attempts + 1,
                updated_at=claim_time,
                last_error_type=None,
            )
        ),
    )
    session.commit()
    return result.rowcount == 1


def mark_reminder_sent(
    session: Session,
    user_id: str,
    local_date: date,
    kind: str,
    now: datetime,
) -> None:
    sent_at = _normalize_now(now)
    session.execute(
        update(Reminder)
        .where(
            Reminder.user_id == user_id,
            Reminder.local_date == local_date,
            Reminder.kind == kind,
        )
        .values(
            status=ReminderStatus.SENT,
            sent_at=sent_at,
            updated_at=sent_at,
            last_error_type=None,
        )
    )
    session.commit()


def mark_reminder_failed(
    session: Session,
    user_id: str,
    local_date: date,
    kind: str,
    error_type: str,
    now: datetime,
) -> None:
    failed_at = _normalize_now(now)
    session.execute(
        update(Reminder)
        .where(
            Reminder.user_id == user_id,
            Reminder.local_date == local_date,
            Reminder.kind == kind,
        )
        .values(
            status=ReminderStatus.FAILED,
            updated_at=failed_at,
            last_error_type=error_type[:64],
        )
    )
    session.commit()


def _normalize_now(now: datetime) -> datetime:
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now 必须包含时区信息")
    return now.astimezone(UTC)
