from __future__ import annotations

from sqlalchemy import delete
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import ProcessedEvent


def claim_event(session: Session, event_id: str) -> bool:
    session.add(ProcessedEvent(event_id=event_id))
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        return False
    return True


def release_event(session: Session, event_id: str) -> None:
    session.execute(delete(ProcessedEvent).where(ProcessedEvent.event_id == event_id))
    session.commit()
