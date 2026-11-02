from __future__ import annotations

from datetime import UTC, datetime
from typing import cast
from uuid import UUID

from fsrs import Card, Rating, Scheduler
from fsrs.card import CardDict
from pydantic import ValidationError

from app.domain.types import ReviewRating
from app.scheduling.errors import FsrsSchedulingError, InvalidFsrsStateError
from app.scheduling.schemas import FsrsCardState, FsrsReviewOutcome

_RATING_MAP: dict[ReviewRating, Rating] = {
    ReviewRating.AGAIN: Rating.Again,
    ReviewRating.HARD: Rating.Hard,
    ReviewRating.GOOD: Rating.Good,
    ReviewRating.EASY: Rating.Easy,
}


def normalize_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise FsrsSchedulingError("时间必须包含时区信息")
    return value.astimezone(UTC)


def _stable_card_id(card_uuid: str) -> int:
    try:
        return UUID(card_uuid).int
    except (AttributeError, TypeError, ValueError):
        raise FsrsSchedulingError("卡片 ID 必须是合法的 UUID") from None


def _state_from_card(card: Card) -> FsrsCardState:
    try:
        return FsrsCardState(
            card_id=card.card_id,
            state=card.state,
            step=card.step,
            stability=card.stability,
            difficulty=card.difficulty,
            due=card.due,
            last_review=card.last_review,
        )
    except ValidationError:
        raise InvalidFsrsStateError("FSRS 状态格式无效") from None


def _card_from_state(state: FsrsCardState) -> Card:
    return Card.from_dict(cast(CardDict, state.model_dump(mode="json")))


class FsrsAdapter:
    def __init__(self) -> None:
        self._scheduler = Scheduler(enable_fuzzing=False)

    def card_id_for(self, card_uuid: str) -> int:
        return _stable_card_id(card_uuid)

    def new_card(self, card_uuid: str, now: datetime) -> FsrsCardState:
        card = Card(card_id=_stable_card_id(card_uuid), due=normalize_utc(now))
        return _state_from_card(card)

    def review(
        self,
        card_state: FsrsCardState,
        rating: ReviewRating,
        reviewed_at: datetime,
    ) -> FsrsReviewOutcome:
        reviewed_at_utc = normalize_utc(reviewed_at)
        try:
            domain_rating = ReviewRating(rating)
        except (TypeError, ValueError):
            raise FsrsSchedulingError("评分必须在 1 到 4 之间") from None
        try:
            new_card, review_log = self._scheduler.review_card(
                _card_from_state(card_state),
                _RATING_MAP[domain_rating],
                review_datetime=reviewed_at_utc,
            )
        except (AssertionError, ValueError):
            raise InvalidFsrsStateError("FSRS 状态无法复习") from None
        return FsrsReviewOutcome(
            state=_state_from_card(new_card),
            reviewed_at=review_log.review_datetime,
            rating=domain_rating,
            fsrs_rating=int(review_log.rating),
        )

    def deserialize_state(self, payload: dict[str, object]) -> FsrsCardState:
        try:
            FsrsCardState.model_validate(payload)
            card = Card.from_dict(cast(CardDict, payload))
        except (KeyError, TypeError, ValueError):
            raise InvalidFsrsStateError("FSRS 状态格式无效") from None
        return _state_from_card(card)

    def serialize_state(self, state: FsrsCardState) -> dict[str, object]:
        return cast(dict[str, object], _card_from_state(state).to_dict())
