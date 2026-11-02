from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Self

from fsrs import State
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.domain.types import CardStatus, ReviewRating


class FsrsCardState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    card_id: int = Field(ge=0)
    state: State
    step: int | None = Field(default=None, ge=0)
    stability: float | None = None
    difficulty: float | None = None
    due: datetime
    last_review: datetime | None = None

    @field_validator("due", "last_review")
    @classmethod
    def _must_be_utc(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() != timedelta(0):
            raise ValueError("FSRS 时间必须是 UTC")
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def _validate_state_shape(self) -> Self:
        if self.state is State.Review:
            if self.step is not None or self.stability is None or self.difficulty is None:
                raise ValueError("FSRS Review 状态字段不完整")
        elif self.state is State.Learning:
            if self.step is None:
                raise ValueError("FSRS Learning 状态缺少 step")
        elif self.state is State.Relearning and (
            self.step is None or self.stability is None or self.difficulty is None
        ):
            raise ValueError("FSRS Relearning 状态字段不完整")
        return self


class FsrsReviewOutcome(BaseModel):
    model_config = ConfigDict(extra="forbid")

    state: FsrsCardState
    reviewed_at: datetime
    rating: ReviewRating
    fsrs_rating: int = Field(ge=1, le=4)

    @field_validator("reviewed_at")
    @classmethod
    def _reviewed_at_must_be_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() != timedelta(0):
            raise ValueError("reviewed_at 必须是 UTC")
        return value.astimezone(UTC)


class ActivationResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    card_id: str
    status: CardStatus
    due_at: datetime
    fsrs_state: FsrsCardState


class ReviewResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    card_id: str
    rating: ReviewRating
    reviewed_at: datetime
    due_before: datetime
    due_after: datetime
    review_log_id: str
    fsrs_state: FsrsCardState


class DueCard(BaseModel):
    model_config = ConfigDict(extra="forbid")

    card_id: str
    due_at: datetime
    front: str
    back: str
    tags: list[str]
