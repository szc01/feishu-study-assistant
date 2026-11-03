from __future__ import annotations

from datetime import date, datetime, time
from enum import Enum as PyEnum
from typing import Any

from sqlalchemy import (
    JSON,
    CheckConstraint,
    Date,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    Time,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.types import UTCDateTime
from app.domain.cards import Confidence
from app.domain.types import (
    DEFAULT_DAILY_NEW_CARD_LIMIT,
    DEFAULT_REMINDER_TIME,
    DEFAULT_TIMEZONE,
    CardStatus,
    ProcessedEventStatus,
    ReminderStatus,
    ReviewSessionStatus,
    ReviewStep,
    SourceStatus,
    new_uuid,
    utc_now,
)


def _enum_values(enum_class: type[PyEnum]) -> list[str]:
    return [str(member.value) for member in enum_class]


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("channel", "external_id", name="uq_users_channel_external_id"),
        CheckConstraint("daily_new_card_limit >= 0", name="ck_users_daily_new_card_limit"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    channel: Mapped[str] = mapped_column(String(32), nullable=False)
    external_id: Mapped[str] = mapped_column(String(128), nullable=False)
    chat_id: Mapped[str] = mapped_column(String(128), nullable=False)
    timezone: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        default=DEFAULT_TIMEZONE,
        server_default=text(f"'{DEFAULT_TIMEZONE}'"),
    )
    reminder_time: Mapped[time] = mapped_column(
        Time(),
        nullable=False,
        default=DEFAULT_REMINDER_TIME,
        server_default=text("'09:00:00'"),
    )
    daily_new_card_limit: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=DEFAULT_DAILY_NEW_CARD_LIMIT,
        server_default=text(str(DEFAULT_DAILY_NEW_CARD_LIMIT)),
    )
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utc_now,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
        server_default=func.now(),
    )


class Source(Base):
    __tablename__ = "sources"
    __table_args__ = (
        UniqueConstraint("id", "user_id", name="uq_sources_id_user_id"),
        UniqueConstraint(
            "user_id",
            "external_message_id",
            name="uq_sources_user_id_external_message_id",
        ),
        CheckConstraint(
            "status IN ('pending', 'drafted', 'accepted', 'discarded', 'failed')",
            name="ck_sources_status",
        ),
        Index(
            "uq_sources_one_open_per_user",
            "user_id",
            unique=True,
            sqlite_where=text("status IN ('pending', 'drafted')"),
            postgresql_where=text("status IN ('pending', 'drafted')"),
        ),
        Index("ix_sources_user_id_created_at", "user_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    external_message_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    content: Mapped[str] = mapped_column(Text(), nullable=False)
    status: Mapped[SourceStatus] = mapped_column(
        SAEnum(
            SourceStatus,
            native_enum=False,
            length=16,
            values_callable=_enum_values,
            create_constraint=False,
            validate_strings=True,
        ),
        nullable=False,
        default=SourceStatus.PENDING,
        server_default=text("'pending'"),
    )
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utc_now,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
        server_default=func.now(),
    )


class Card(Base):
    __tablename__ = "cards"
    __table_args__ = (
        UniqueConstraint("id", "user_id", name="uq_cards_id_user_id"),
        CheckConstraint(
            "status IN ('draft', 'active', 'suspended', 'deleted')",
            name="ck_cards_status",
        ),
        CheckConstraint(
            "confidence IS NULL OR confidence IN ('high', 'medium', 'low')",
            name="ck_cards_confidence",
        ),
        ForeignKeyConstraint(
            ["source_id", "user_id"],
            ["sources.id", "sources.user_id"],
            name="fk_cards_source_id_user_id_sources",
            ondelete="CASCADE",
        ),
        Index("ix_cards_user_id_status_due_at", "user_id", "status", "due_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    source_id: Mapped[str] = mapped_column(String(36), nullable=False)
    front: Mapped[str] = mapped_column(Text(), nullable=False)
    back: Mapped[str] = mapped_column(Text(), nullable=False)
    tags: Mapped[list[str]] = mapped_column(
        JSON,
        nullable=False,
        default=list,
        server_default=text("'[]'"),
    )
    source_quote: Mapped[str | None] = mapped_column(Text(), nullable=True)
    confidence: Mapped[Confidence | None] = mapped_column(
        SAEnum(
            Confidence,
            native_enum=False,
            length=16,
            values_callable=_enum_values,
            create_constraint=False,
            validate_strings=True,
        ),
        nullable=True,
    )
    status: Mapped[CardStatus] = mapped_column(
        SAEnum(
            CardStatus,
            native_enum=False,
            length=16,
            values_callable=_enum_values,
            create_constraint=False,
            validate_strings=True,
        ),
        nullable=False,
        default=CardStatus.DRAFT,
        server_default=text("'draft'"),
    )
    fsrs: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    due_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utc_now,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
        server_default=func.now(),
    )


class ReviewLog(Base):
    __tablename__ = "review_logs"
    __table_args__ = (
        CheckConstraint("rating IN (1, 2, 3, 4)", name="ck_review_logs_rating"),
        ForeignKeyConstraint(
            ["card_id", "user_id"],
            ["cards.id", "cards.user_id"],
            name="fk_review_logs_card_id_user_id_cards",
            ondelete="CASCADE",
        ),
        Index("ix_review_logs_user_id_reviewed_at", "user_id", "reviewed_at"),
        Index("ix_review_logs_card_id", "card_id"),
        Index("ix_review_logs_session_id", "session_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    card_id: Mapped[str] = mapped_column(String(36), nullable=False)
    user_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    session_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey(
            "review_sessions.id",
            ondelete="SET NULL",
            name="fk_review_logs_session_id_review_sessions",
        ),
        nullable=True,
    )
    rating: Mapped[int] = mapped_column(Integer, nullable=False)
    reviewed_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    due_before: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    due_after: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)


class ReviewSession(Base):
    __tablename__ = "review_sessions"
    __table_args__ = (
        CheckConstraint(
            "status IN ('active', 'completed', 'abandoned')",
            name="ck_review_sessions_status",
        ),
        CheckConstraint(
            "step IN ('awaiting_review', 'answer_revealed', 'awaiting_rating')",
            name="ck_review_sessions_step",
        ),
        CheckConstraint("version >= 1", name="ck_review_sessions_version_positive"),
        ForeignKeyConstraint(
            ["current_card_id", "user_id"],
            ["cards.id", "cards.user_id"],
            name="fk_review_sessions_current_card_id_user_id_cards",
            ondelete="CASCADE",
        ),
        Index(
            "uq_review_sessions_active_user",
            "user_id",
            unique=True,
            sqlite_where=text("status = 'active'"),
            postgresql_where=text("status = 'active'"),
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    current_card_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    step: Mapped[ReviewStep] = mapped_column(
        SAEnum(
            ReviewStep,
            native_enum=False,
            length=32,
            values_callable=_enum_values,
            create_constraint=False,
            validate_strings=True,
        ),
        nullable=False,
        default=ReviewStep.AWAITING_REVIEW,
        server_default=text("'awaiting_review'"),
    )
    version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        server_default=text("1"),
    )
    status: Mapped[ReviewSessionStatus] = mapped_column(
        SAEnum(
            ReviewSessionStatus,
            native_enum=False,
            length=16,
            values_callable=_enum_values,
            create_constraint=False,
            validate_strings=True,
        ),
        nullable=False,
        default=ReviewSessionStatus.ACTIVE,
        server_default=text("'active'"),
    )
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utc_now,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
        server_default=func.now(),
    )


class ProcessedEvent(Base):
    __tablename__ = "processed_events"
    __table_args__ = (
        UniqueConstraint("event_id", name="uq_processed_events_event_id"),
        CheckConstraint(
            "status IN ('processing', 'completed', 'failed')",
            name="ck_processed_events_status",
        ),
        CheckConstraint("attempts >= 1", name="ck_processed_events_attempts"),
        Index("ix_processed_events_status_updated_at", "status", "updated_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    event_id: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[ProcessedEventStatus] = mapped_column(
        SAEnum(
            ProcessedEventStatus,
            native_enum=False,
            length=16,
            values_callable=_enum_values,
            create_constraint=False,
            validate_strings=True,
        ),
        nullable=False,
        default=ProcessedEventStatus.COMPLETED,
        server_default=text("'completed'"),
    )
    attempts: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        server_default=text("1"),
    )
    last_error_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    claim_token: Mapped[str | None] = mapped_column(String(36), nullable=True)
    message_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    chat_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    chat_type: Mapped[str | None] = mapped_column(String(16), nullable=True)
    sender_open_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    sender_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    text: Mapped[str | None] = mapped_column(Text(), nullable=True)
    processed_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utc_now,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
        server_default=func.now(),
    )


class Reminder(Base):
    __tablename__ = "reminders"
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "local_date",
            "kind",
            name="uq_reminders_user_date_kind",
        ),
        CheckConstraint(
            "status IN ('delivering', 'sent', 'failed')",
            name="ck_reminders_status",
        ),
        CheckConstraint("attempts >= 1", name="ck_reminders_attempts"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    local_date: Mapped[date] = mapped_column(Date(), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[ReminderStatus] = mapped_column(
        SAEnum(
            ReminderStatus,
            native_enum=False,
            length=16,
            values_callable=_enum_values,
            create_constraint=False,
            validate_strings=True,
        ),
        nullable=False,
        default=ReminderStatus.SENT,
        server_default=text("'sent'"),
    )
    attempts: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        server_default=text("1"),
    )
    last_error_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utc_now,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
        server_default=func.now(),
    )
