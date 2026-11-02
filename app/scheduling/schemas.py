from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from typing import Self

from fsrs import State
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    ValidationInfo,
    field_validator,
    model_validator,
)

from app.domain.types import CardStatus, ReviewRating
from app.scheduling.rating import normalize_review_rating


class FsrsCardState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    card_id: StrictInt = Field(ge=0)
    state: State
    step: StrictInt | None = Field(default=None, ge=0)
    stability: float | None = None
    difficulty: float | None = None
    due: datetime
    last_review: datetime | None = None

    @field_validator("state", mode="before")
    @classmethod
    def _parse_state(cls, value: object) -> State:
        if isinstance(value, State):
            return value
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("FSRS 状态值无效")
        try:
            return State(value)
        except ValueError:
            raise ValueError("FSRS 状态值无效") from None

    @field_validator("stability", "difficulty", mode="before")
    @classmethod
    def _validate_number(cls, value: object, info: ValidationInfo) -> float | None:
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("FSRS 数值无效")
        number = float(value)
        if not math.isfinite(number):
            raise ValueError("FSRS 数值无效")
        if info.field_name == "stability":
            if number <= 0:
                raise ValueError("FSRS stability 必须大于 0")
        elif not 1 <= number <= 10:
            raise ValueError("FSRS difficulty 必须在 1 到 10 之间")
        return number

    @field_validator("due", "last_review", mode="before")
    @classmethod
    def _validate_time_input(cls, value: object) -> object:
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, (str, datetime)):
            raise ValueError("FSRS 时间格式无效")
        return value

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
        if self.last_review is not None and self.due < self.last_review:
            raise ValueError("FSRS due 不得早于 last_review")
        return self


class FsrsReviewOutcome(BaseModel):
    model_config = ConfigDict(extra="forbid")

    state: FsrsCardState
    reviewed_at: datetime
    rating: ReviewRating
    fsrs_rating: StrictInt = Field(ge=1, le=4)

    @field_validator("rating", mode="before")
    @classmethod
    def _normalize_rating(cls, value: object) -> ReviewRating:
        return normalize_review_rating(value)

    @field_validator("reviewed_at")
    @classmethod
    def _reviewed_at_must_be_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() != timedelta(0):
            raise ValueError("reviewed_at 必须是 UTC")
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def _validate_fsrs_rating(self) -> Self:
        if self.fsrs_rating != int(self.rating):
            raise ValueError("FSRS 评分与领域评分不一致")
        return self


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
