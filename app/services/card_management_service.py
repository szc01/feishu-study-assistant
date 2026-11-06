from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from app.db.models import Card, ReviewLog, ReviewSession
from app.db.session import Database
from app.domain.types import CardStatus, ReviewSessionStatus, utc_now
from app.scheduling.fsrs_adapter import normalize_utc

DEFAULT_PAGE_SIZE = 10
MAX_CARD_PAGE = 100
SHORT_REFERENCE_LENGTH = 12
MIN_REFERENCE_LENGTH = 8
MAX_REFERENCE_LENGTH = 32
SUMMARY_MAX_LENGTH = 60
_REFERENCE_CHARACTERS = frozenset("0123456789abcdef")


class CardManagementError(Exception):
    """卡片管理领域错误基类。"""


class InvalidCardReferenceError(CardManagementError):
    pass


class CardNotFoundError(CardManagementError):
    pass


class CardReferenceAmbiguousError(CardManagementError):
    pass


class InvalidCardPageError(CardManagementError):
    pass


@dataclass(frozen=True)
class ManagedCard:
    reference: str
    front: str


@dataclass(frozen=True)
class CardPage:
    page: int
    page_size: int
    total: int
    total_pages: int
    cards: tuple[ManagedCard, ...]


@dataclass(frozen=True)
class CardDeletionResult:
    reference: str
    session_abandoned: bool
    already_deleted: bool = False


class CardManagementService:
    def __init__(
        self,
        *,
        database: Database,
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        self._database = database
        self._now = now

    def list_active_cards(
        self,
        user_id: str,
        page: int = 1,
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> CardPage:
        self._validate_page(page)
        if (
            isinstance(page_size, bool)
            or not isinstance(page_size, int)
            or not 1 <= page_size <= MAX_CARD_PAGE
        ):
            raise ValueError("page_size 必须是 1 到 100 的整数")

        with self._database.session() as session:
            total = self._active_count(session, user_id)
            total_pages = (total + page_size - 1) // page_size if total else 0
            if total and page > total_pages:
                raise InvalidCardPageError("页码超出可用范围")

            cards = session.scalars(
                select(Card)
                .where(
                    Card.user_id == user_id,
                    Card.status == CardStatus.ACTIVE,
                )
                .order_by(
                    Card.due_at.asc(),
                    Card.created_at.asc(),
                    Card.id.asc(),
                )
                .offset((page - 1) * page_size)
                .limit(page_size)
            ).all()
            return CardPage(
                page=page,
                page_size=page_size,
                total=total,
                total_pages=total_pages,
                cards=tuple(_managed_card(card) for card in cards),
            )

    def resolve_active_card(self, user_id: str, reference: str) -> ManagedCard:
        normalized = _normalize_reference(reference)
        with self._database.session() as session:
            card = self._resolve_in_session(session, user_id, normalized)
            return _managed_card(card)

    def delete_active_card(
        self,
        user_id: str,
        reference: str,
        now: datetime | None = None,
    ) -> CardDeletionResult:
        normalized = _normalize_reference(reference)
        moment = self._now() if now is None else normalize_utc(now)

        with self._database.session() as session:
            card = self._resolve_for_delete_in_session(
                session,
                user_id,
                normalized,
            )
            reference_value = _short_reference(card.id)
            if card.status is CardStatus.DELETED:
                return CardDeletionResult(
                    reference=reference_value,
                    session_abandoned=False,
                    already_deleted=True,
                )

            session_abandoned = (
                session.scalar(
                    select(ReviewSession.id)
                    .where(
                        ReviewSession.user_id == user_id,
                        ReviewSession.current_card_id == card.id,
                    )
                    .limit(1)
                )
                is not None
            )
            session.execute(
                update(ReviewSession)
                .where(
                    ReviewSession.user_id == user_id,
                    ReviewSession.current_card_id == card.id,
                )
                .values(
                    status=ReviewSessionStatus.ABANDONED,
                    current_card_id=None,
                    version=ReviewSession.version + 1,
                    updated_at=moment,
                )
            )
            session.execute(
                delete(ReviewLog).where(
                    ReviewLog.card_id == card.id,
                    ReviewLog.user_id == user_id,
                )
            )

            card.status = CardStatus.DELETED
            card.front = ""
            card.back = ""
            card.tags = []
            card.source_quote = None
            card.confidence = None
            card.fsrs = None
            card.due_at = None
            card.updated_at = moment
            session.commit()
            return CardDeletionResult(
                reference=reference_value,
                session_abandoned=session_abandoned,
                already_deleted=False,
            )

    @staticmethod
    def _validate_page(page: object) -> None:
        if isinstance(page, bool) or not isinstance(page, int):
            raise InvalidCardPageError("页码必须是整数")
        if not 1 <= page <= MAX_CARD_PAGE:
            raise InvalidCardPageError("页码超出可用范围")

    @staticmethod
    def _active_count(session: Session, user_id: str) -> int:
        count = session.scalar(
            select(func.count())
            .select_from(Card)
            .where(
                Card.user_id == user_id,
                Card.status == CardStatus.ACTIVE,
            )
        )
        return int(count or 0)

    @staticmethod
    def _resolve_in_session(
        session: Session,
        user_id: str,
        reference: str,
    ) -> Card:
        normalized_id = func.lower(func.replace(Card.id, "-", ""))
        cards = session.scalars(
            select(Card)
            .where(
                Card.user_id == user_id,
                Card.status == CardStatus.ACTIVE,
                normalized_id.like(f"{reference}%"),
            )
            .limit(2)
        ).all()
        if not cards:
            raise CardNotFoundError("未找到匹配的 active 卡片")
        if len(cards) > 1:
            raise CardReferenceAmbiguousError("编号匹配多张 active 卡片")
        return cards[0]

    @staticmethod
    def _is_scrubbed_tombstone(card: Card) -> bool:
        return (
            card.status is CardStatus.DELETED
            and card.front == ""
            and card.back == ""
            and card.tags == []
            and card.source_quote is None
            and card.confidence is None
            and card.fsrs is None
            and card.due_at is None
        )

    @staticmethod
    def _resolve_for_delete_in_session(
        session: Session,
        user_id: str,
        reference: str,
    ) -> Card:
        normalized_id = func.lower(func.replace(Card.id, "-", ""))
        cards = session.scalars(
            select(Card).where(
                Card.user_id == user_id,
                Card.status.in_([CardStatus.ACTIVE, CardStatus.DELETED]),
                normalized_id.like(f"{reference}%"),
            )
        ).all()
        candidates = [
            card
            for card in cards
            if card.status is CardStatus.ACTIVE
            or CardManagementService._is_scrubbed_tombstone(card)
        ]
        if not candidates:
            raise CardNotFoundError("未找到匹配的可删除卡片")
        if len(candidates) > 1:
            raise CardReferenceAmbiguousError("编号匹配多张可删除卡片")
        return candidates[0]


def _normalize_reference(reference: object) -> str:
    if not isinstance(reference, str):
        raise InvalidCardReferenceError("编号格式无效")
    value = reference.strip().lower()
    if not MIN_REFERENCE_LENGTH <= len(value) <= MAX_REFERENCE_LENGTH:
        raise InvalidCardReferenceError("编号格式无效")
    if any(character not in _REFERENCE_CHARACTERS for character in value):
        raise InvalidCardReferenceError("编号格式无效")
    return value


def _short_reference(card_id: str) -> str:
    return card_id.replace("-", "").lower()[:SHORT_REFERENCE_LENGTH]


def _managed_card(card: Card) -> ManagedCard:
    return ManagedCard(
        reference=_short_reference(card.id),
        front=_summarize(card.front),
    )


def _summarize(front: str) -> str:
    normalized = " ".join(front.split())
    if len(normalized) <= SUMMARY_MAX_LENGTH:
        return normalized
    return normalized[: SUMMARY_MAX_LENGTH - 1].rstrip() + "…"
