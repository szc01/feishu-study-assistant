from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Card, ReviewLog, ReviewSession
from app.domain.types import CardStatus, ReviewRating, utc_now
from app.scheduling.errors import (
    CardNotDueError,
    CardNotFoundError,
    CardNotReviewableError,
    InvalidFsrsStateError,
    InvalidReviewSessionError,
)
from app.scheduling.fsrs_adapter import FsrsAdapter, normalize_utc
from app.scheduling.rating import normalize_review_rating
from app.scheduling.schemas import ActivationResult, DueCard, FsrsCardState, ReviewResult

_MAX_DUE_LIMIT = 50


class ReviewService:
    def __init__(self, adapter: FsrsAdapter | None = None) -> None:
        self._adapter = adapter or FsrsAdapter()

    def activate_card(
        self,
        session: Session,
        *,
        card_id: str,
        user_id: str,
        now: datetime | None = None,
    ) -> ActivationResult:
        activation_time = utc_now() if now is None else normalize_utc(now)
        card = self._get_card(session, card_id=card_id, user_id=user_id)
        if card.status == CardStatus.ACTIVE:
            return self._existing_activation(card)
        if card.status != CardStatus.DRAFT:
            raise CardNotReviewableError("卡片当前状态不可激活")
        if card.fsrs is not None:
            raise InvalidFsrsStateError("草稿卡片已存在 FSRS 状态")

        state = self._adapter.new_card(card.id, activation_time)
        try:
            card.status = CardStatus.ACTIVE
            card.fsrs = self._adapter.serialize_state(state)
            card.due_at = state.due
            card.updated_at = activation_time
            session.commit()
        except Exception:
            session.rollback()
            raise
        return ActivationResult(
            card_id=card_id,
            status=CardStatus.ACTIVE,
            due_at=state.due,
            fsrs_state=state,
        )

    def activate_source_cards(
        self,
        session: Session,
        *,
        source_id: str,
        user_id: str,
        now: datetime | None = None,
        commit: bool = True,
    ) -> int:
        activation_time = utc_now() if now is None else normalize_utc(now)
        cards = session.scalars(
            select(Card)
            .where(
                Card.source_id == source_id,
                Card.user_id == user_id,
            )
            .order_by(Card.created_at.asc(), Card.id.asc())
        ).all()
        activated = 0
        try:
            for card in cards:
                if card.status == CardStatus.ACTIVE:
                    self._existing_activation(card)
                    continue
                if card.status != CardStatus.DRAFT:
                    raise CardNotReviewableError("卡片当前状态不可激活")
                if card.fsrs is not None:
                    raise InvalidFsrsStateError("草稿卡片已存在 FSRS 状态")
                state = self._adapter.new_card(card.id, activation_time)
                card.status = CardStatus.ACTIVE
                card.fsrs = self._adapter.serialize_state(state)
                card.due_at = state.due
                card.updated_at = activation_time
                activated += 1
            if commit:
                session.commit()
        except Exception:
            session.rollback()
            raise
        return activated

    def review_card(
        self,
        session: Session,
        *,
        card_id: str,
        user_id: str,
        rating: ReviewRating,
        reviewed_at: datetime | None = None,
        commit: bool = True,
        review_session_id: str | None = None,
    ) -> ReviewResult:
        review_time = utc_now() if reviewed_at is None else normalize_utc(reviewed_at)
        rating_value = normalize_review_rating(rating)
        if review_session_id is not None:
            self._validate_review_session(session, review_session_id, user_id)

        card = self._get_card(session, card_id=card_id, user_id=user_id)
        if card.status != CardStatus.ACTIVE:
            raise CardNotReviewableError("卡片当前状态不可复习")
        if card.fsrs is None or card.due_at is None:
            raise CardNotReviewableError("卡片 FSRS 状态缺失")

        state = self._read_state(card)
        due_before = card.due_at
        if state.due != due_before:
            raise InvalidFsrsStateError("FSRS due 与卡片 due_at 不一致")
        if review_time < due_before:
            raise CardNotDueError("卡片尚未到期")

        outcome = self._adapter.review(state, rating_value, review_time)
        due_after = outcome.state.due
        try:
            card.fsrs = self._adapter.serialize_state(outcome.state)
            card.due_at = due_after
            card.updated_at = review_time
            review_log = ReviewLog(
                card_id=card.id,
                user_id=user_id,
                session_id=review_session_id,
                rating=int(rating_value),
                reviewed_at=review_time,
                due_before=due_before,
                due_after=due_after,
            )
            session.add(review_log)
            session.flush()
            review_log_id = review_log.id
            if commit:
                session.commit()
        except Exception:
            session.rollback()
            raise
        return ReviewResult(
            card_id=card_id,
            rating=rating_value,
            reviewed_at=review_time,
            due_before=due_before,
            due_after=due_after,
            review_log_id=review_log_id,
            fsrs_state=outcome.state,
        )

    def list_due_cards(
        self,
        session: Session,
        *,
        user_id: str,
        now: datetime | None = None,
        limit: int = 20,
    ) -> list[DueCard]:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 50:
            raise ValueError(f"limit 必须是 1 到 {_MAX_DUE_LIMIT} 的整数")
        due_before = utc_now() if now is None else normalize_utc(now)
        cards = session.scalars(
            select(Card)
            .where(
                Card.user_id == user_id,
                Card.status == CardStatus.ACTIVE,
                Card.due_at.is_not(None),
                Card.due_at <= due_before,
            )
            .order_by(Card.due_at.asc(), Card.id.asc())
            .limit(limit)
        ).all()
        return [
            DueCard(
                card_id=card.id,
                due_at=card.due_at,
                front=card.front,
                back=card.back,
                tags=list(card.tags),
            )
            for card in cards
            if card.due_at is not None
        ]

    def _existing_activation(self, card: Card) -> ActivationResult:
        if card.fsrs is None or card.due_at is None:
            raise CardNotReviewableError("卡片 FSRS 状态缺失")
        due_at = card.due_at
        state = self._read_state(card)
        if state.due != due_at:
            raise InvalidFsrsStateError("FSRS due 与卡片 due_at 不一致")
        return ActivationResult(
            card_id=card.id,
            status=CardStatus.ACTIVE,
            due_at=due_at,
            fsrs_state=state,
        )

    def _read_state(self, card: Card) -> FsrsCardState:
        if card.fsrs is None:
            raise CardNotReviewableError("卡片 FSRS 状态缺失")
        state = self._adapter.deserialize_state(card.fsrs)
        if state.card_id != self._adapter.card_id_for(card.id):
            raise InvalidFsrsStateError("FSRS 状态与卡片不匹配")
        return state

    @staticmethod
    def _get_card(session: Session, *, card_id: str, user_id: str) -> Card:
        card = session.scalar(
            select(Card).where(Card.id == card_id, Card.user_id == user_id)
        )
        if card is None:
            raise CardNotFoundError("卡片不存在")
        return card

    @staticmethod
    def _validate_review_session(
        session: Session,
        review_session_id: str,
        user_id: str,
    ) -> None:
        review_session = session.scalar(
            select(ReviewSession).where(
                ReviewSession.id == review_session_id,
                ReviewSession.user_id == user_id,
            )
        )
        if review_session is None:
            raise InvalidReviewSessionError("复习会话无效")
