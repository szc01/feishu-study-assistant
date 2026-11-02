from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import User
from app.domain.types import utc_now

FEISHU_CHANNEL = "feishu"


def upsert_feishu_user(session: Session, *, open_id: str, chat_id: str) -> User:
    user = session.execute(
        select(User).where(
            User.channel == FEISHU_CHANNEL,
            User.external_id == open_id,
        )
    ).scalar_one_or_none()
    if user is None:
        user = User(channel=FEISHU_CHANNEL, external_id=open_id, chat_id=chat_id)
        session.add(user)
    else:
        user.chat_id = chat_id
        user.updated_at = utc_now()
    session.commit()
    return user
