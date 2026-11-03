from __future__ import annotations

from datetime import UTC, datetime, time
from enum import IntEnum, StrEnum
from typing import Final
from uuid import uuid4

DEFAULT_TIMEZONE: Final = "Asia/Shanghai"
DEFAULT_REMINDER_TIME: Final = time(9, 0)
DEFAULT_DAILY_NEW_CARD_LIMIT: Final = 20


class CardStatus(StrEnum):
    DRAFT = "draft"
    ACTIVE = "active"
    SUSPENDED = "suspended"
    DELETED = "deleted"


class SourceStatus(StrEnum):
    PENDING = "pending"
    DRAFTED = "drafted"
    ACCEPTED = "accepted"
    DISCARDED = "discarded"
    FAILED = "failed"


class ProcessedEventStatus(StrEnum):
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


class ReviewRating(IntEnum):
    AGAIN = 1
    HARD = 2
    GOOD = 3
    EASY = 4


class ReviewStep(StrEnum):
    AWAITING_REVIEW = "awaiting_review"
    ANSWER_REVEALED = "answer_revealed"
    AWAITING_RATING = "awaiting_rating"


class ReviewSessionStatus(StrEnum):
    ACTIVE = "active"
    COMPLETED = "completed"
    ABANDONED = "abandoned"


class ReminderStatus(StrEnum):
    DELIVERING = "delivering"
    SENT = "sent"
    FAILED = "failed"


def new_uuid() -> str:
    return str(uuid4())


def utc_now() -> datetime:
    return datetime.now(UTC)
