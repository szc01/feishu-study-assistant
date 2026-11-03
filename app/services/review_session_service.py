from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import Card, ReviewLog, ReviewSession
from app.db.session import Database
from app.domain.types import CardStatus, ReviewSessionStatus, ReviewStep, utc_now
from app.scheduling.fsrs_adapter import normalize_utc
from app.scheduling.rating import normalize_review_rating
from app.services.review_service import ReviewService


class ReviewPromptKind(StrEnum):
    QUESTION = "question"
    ANSWER = "answer"
    NO_DUE = "no_due"
    NO_SESSION = "no_session"
    NO_REVIEWABLE_CARD = "no_reviewable_card"
    WRONG_STEP = "wrong_step"


@dataclass(frozen=True)
class ReviewPrompt:
    kind: ReviewPromptKind
    card_id: str | None = None
    front: str | None = None
    back: str | None = None
    reviewed_count: int = 0
    remaining_due_count: int = 0


@dataclass(frozen=True)
class ReviewSummary:
    reviewed_count: int
    remaining_due_count: int
    session_stopped: bool = False


class ReviewSessionService:
    def __init__(
        self,
        *,
        database: Database,
        review_service: ReviewService | None = None,
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        self._database = database
        self._review_service = review_service or ReviewService()
        self._now = now

    def start(
        self,
        user_id: str,
        now: datetime | None = None,
    ) -> ReviewPrompt:
        moment = self._resolve_now(now)
        with self._database.session() as session:
            active = self._active_session(session, user_id)
            if active is not None:
                prompt = self._prompt_for_session(session, active, user_id, moment)
                if prompt is not None:
                    return prompt
                self._abandon(active, moment)
                session.flush()

            card = self._next_due_card(session, user_id, moment)
            if card is None:
                self._commit(session)
                return ReviewPrompt(kind=ReviewPromptKind.NO_DUE)

            review_session = ReviewSession(
                user_id=user_id,
                current_card_id=card.id,
                step=ReviewStep.AWAITING_REVIEW,
                version=1,
                status=ReviewSessionStatus.ACTIVE,
                created_at=moment,
                updated_at=moment,
            )
            session.add(review_session)
            self._commit(session)

            return ReviewPrompt(
                kind=ReviewPromptKind.QUESTION,
                card_id=card.id,
                front=card.front,
                reviewed_count=self._reviewed_count(session, user_id, review_session),
                remaining_due_count=self._due_count(session, user_id, moment),
            )

    def reveal(
        self,
        user_id: str,
        now: datetime | None = None,
    ) -> ReviewPrompt:
        moment = self._resolve_now(now)
        with self._database.session() as session:
            active = self._active_session(session, user_id)
            if active is None:
                return ReviewPrompt(kind=ReviewPromptKind.NO_SESSION)

            card = self._current_card(session, active, user_id)
            if card is None:
                self._abandon(active, moment)
                self._commit(session)
                return ReviewPrompt(kind=ReviewPromptKind.NO_REVIEWABLE_CARD)

            if active.step != ReviewStep.AWAITING_REVIEW:
                return ReviewPrompt(kind=ReviewPromptKind.WRONG_STEP)

            active.step = ReviewStep.AWAITING_RATING
            active.version += 1
            active.updated_at = moment
            self._commit(session)

            prompt = self._prompt_for_session(session, active, user_id, moment)
            if prompt is None:
                return ReviewPrompt(kind=ReviewPromptKind.NO_REVIEWABLE_CARD)
            return prompt

    def rate(
        self,
        user_id: str,
        rating: object,
        now: datetime | None = None,
    ) -> ReviewPrompt | ReviewSummary:
        moment = self._resolve_now(now)
        rating_value = normalize_review_rating(rating)
        with self._database.session() as session:
            active = self._active_session(session, user_id)
            if active is None:
                return ReviewPrompt(kind=ReviewPromptKind.NO_SESSION)

            card = self._current_card(session, active, user_id)
            if card is None:
                self._abandon(active, moment)
                self._commit(session)
                return ReviewPrompt(kind=ReviewPromptKind.NO_REVIEWABLE_CARD)

            if active.step != ReviewStep.AWAITING_RATING:
                return ReviewPrompt(kind=ReviewPromptKind.WRONG_STEP)

            try:
                self._review_service.review_card(
                    session,
                    card_id=card.id,
                    user_id=user_id,
                    rating=rating_value,
                    reviewed_at=moment,
                    commit=False,
                )
                next_card = self._next_due_card(
                    session,
                    user_id,
                    moment,
                    exclude_card_id=card.id,
                )
                if next_card is None:
                    active.status = ReviewSessionStatus.COMPLETED
                    active.current_card_id = None
                else:
                    active.current_card_id = next_card.id
                    active.step = ReviewStep.AWAITING_REVIEW
                active.version += 1
                active.updated_at = moment
                session.commit()
            except Exception:
                session.rollback()
                raise

            if next_card is None:
                return ReviewSummary(
                    reviewed_count=self._reviewed_count(session, user_id, active),
                    remaining_due_count=self._due_count(session, user_id, moment),
                )

            prompt = self._prompt_for_session(session, active, user_id, moment)
            if prompt is None:
                return ReviewPrompt(kind=ReviewPromptKind.NO_REVIEWABLE_CARD)
            return prompt

    def stop(
        self,
        user_id: str,
        now: datetime | None = None,
    ) -> ReviewSummary:
        moment = self._resolve_now(now)
        with self._database.session() as session:
            active = self._active_session(session, user_id)
            if active is None:
                return ReviewSummary(
                    reviewed_count=0,
                    remaining_due_count=self._due_count(session, user_id, moment),
                )

            reviewed_count = self._reviewed_count(session, user_id, active)
            self._abandon(active, moment)
            self._commit(session)
            return ReviewSummary(
                reviewed_count=reviewed_count,
                remaining_due_count=self._due_count(session, user_id, moment),
                session_stopped=True,
            )

    def _resolve_now(self, now: datetime | None) -> datetime:
        return self._now() if now is None else normalize_utc(now)

    @staticmethod
    def _commit(session: Session) -> None:
        try:
            session.commit()
        except Exception:
            session.rollback()
            raise

    @staticmethod
    def _active_session(session: Session, user_id: str) -> ReviewSession | None:
        return session.scalar(
            select(ReviewSession).where(
                ReviewSession.user_id == user_id,
                ReviewSession.status == ReviewSessionStatus.ACTIVE,
            )
        )

    @staticmethod
    def _current_card(
        session: Session,
        review_session: ReviewSession,
        user_id: str,
    ) -> Card | None:
        if review_session.current_card_id is None:
            return None
        return session.scalar(
            select(Card).where(
                Card.id == review_session.current_card_id,
                Card.user_id == user_id,
                Card.status == CardStatus.ACTIVE,
            )
        )

    @staticmethod
    def _next_due_card(
        session: Session,
        user_id: str,
        moment: datetime,
        exclude_card_id: str | None = None,
    ) -> Card | None:
        statement = select(Card).where(
            Card.user_id == user_id,
            Card.status == CardStatus.ACTIVE,
            Card.due_at.is_not(None),
            Card.due_at <= moment,
        )
        if exclude_card_id is not None:
            statement = statement.where(Card.id != exclude_card_id)
        return session.scalars(
            statement.order_by(Card.due_at.asc(), Card.id.asc()).limit(1)
        ).first()

    @staticmethod
    def _reviewed_count(
        session: Session,
        user_id: str,
        review_session: ReviewSession,
    ) -> int:
        count = session.scalar(
            select(func.count())
            .select_from(ReviewLog)
            .where(
                ReviewLog.user_id == user_id,
                ReviewLog.reviewed_at >= review_session.created_at,
            )
        )
        return int(count or 0)

    @staticmethod
    def _due_count(session: Session, user_id: str, moment: datetime) -> int:
        count = session.scalar(
            select(func.count())
            .select_from(Card)
            .where(
                Card.user_id == user_id,
                Card.status == CardStatus.ACTIVE,
                Card.due_at.is_not(None),
                Card.due_at <= moment,
            )
        )
        return int(count or 0)

    def _prompt_for_session(
        self,
        session: Session,
        review_session: ReviewSession,
        user_id: str,
        moment: datetime,
    ) -> ReviewPrompt | None:
        card = self._current_card(session, review_session, user_id)
        if card is None:
            return None
        answer_stage = review_session.step != ReviewStep.AWAITING_REVIEW
        return ReviewPrompt(
            kind=ReviewPromptKind.ANSWER if answer_stage else ReviewPromptKind.QUESTION,
            card_id=card.id,
            front=card.front,
            back=card.back if answer_stage else None,
            reviewed_count=self._reviewed_count(session, user_id, review_session),
            remaining_due_count=self._due_count(session, user_id, moment),
        )

    @staticmethod
    def _abandon(review_session: ReviewSession, moment: datetime) -> None:
        review_session.status = ReviewSessionStatus.ABANDONED
        review_session.current_card_id = None
        review_session.version += 1
        review_session.updated_at = moment
