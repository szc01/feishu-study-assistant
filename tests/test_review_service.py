from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from app.db.engine import create_engine_from_url
from app.db.models import Card, ReviewLog, ReviewSession, Source, User
from app.domain.types import (
    CardStatus,
    ReviewRating,
    ReviewSessionStatus,
    ReviewStep,
    SourceStatus,
)
from app.scheduling.errors import (
    CardNotDueError,
    CardNotFoundError,
    CardNotReviewableError,
    FsrsSchedulingError,
    InvalidFsrsStateError,
    InvalidReviewSessionError,
)
from app.scheduling.fsrs_adapter import FsrsAdapter
from app.scheduling.schemas import ActivationResult
from app.services.review_service import ReviewService

_NOW = datetime(2026, 11, 2, 12, 0, tzinfo=UTC)


@pytest.fixture
def database_engine(migrated_database: tuple[str, Path]) -> Iterator[Engine]:
    database_url, _ = migrated_database
    engine = create_engine_from_url(database_url)
    yield engine
    engine.dispose()


@pytest.fixture
def session(database_engine: Engine) -> Iterator[Session]:
    with Session(database_engine, expire_on_commit=False) as session:
        yield session


@pytest.fixture
def service() -> ReviewService:
    return ReviewService()


@pytest.fixture
def adapter() -> FsrsAdapter:
    return FsrsAdapter()


def _create_user(session: Session, external_id: str = "ou_review_user") -> User:
    user = User(channel="feishu", external_id=external_id, chat_id="oc_review_chat")
    session.add(user)
    session.commit()
    return user


def _create_card(
    session: Session,
    user: User,
    *,
    status: CardStatus = CardStatus.DRAFT,
    front: str = "问题",
) -> Card:
    source = Source(
        user_id=user.id,
        content="FSRS 测试学习材料",
        status=SourceStatus.ACCEPTED,
    )
    session.add(source)
    session.commit()
    card = Card(
        user_id=user.id,
        source_id=source.id,
        front=front,
        back="答案",
        status=status,
    )
    session.add(card)
    session.commit()
    return card


def _activate(
    session: Session,
    service: ReviewService,
    card: Card,
    user: User,
    *,
    now: datetime = _NOW,
) -> ActivationResult:
    return service.activate_card(session, card_id=card.id, user_id=user.id, now=now)


def _make_active_card(
    session: Session,
    user: User,
    adapter: FsrsAdapter,
    due_at: datetime,
) -> Card:
    card = _create_card(session, user)
    state = adapter.new_card(card.id, due_at)
    card.status = CardStatus.ACTIVE
    card.fsrs = adapter.serialize_state(state)
    card.due_at = due_at
    session.commit()
    return card


def _review_logs(session: Session) -> list[ReviewLog]:
    return list(session.scalars(select(ReviewLog).order_by(ReviewLog.reviewed_at)))


def _create_review_session(
    session: Session,
    user: User,
    *,
    card: Card | None = None,
    status: ReviewSessionStatus = ReviewSessionStatus.ACTIVE,
) -> ReviewSession:
    review_session = ReviewSession(
        user_id=user.id,
        current_card_id=card.id if card is not None else None,
        step=ReviewStep.AWAITING_RATING,
        version=1,
        status=status,
    )
    session.add(review_session)
    session.commit()
    return review_session


def test_activate_draft_card_sets_active(session: Session, service: ReviewService) -> None:
    user = _create_user(session)
    card = _create_card(session, user)

    result = _activate(session, service, card, user)

    assert result.status is CardStatus.ACTIVE
    assert result.card_id == card.id
    assert card.status is CardStatus.ACTIVE


def test_activate_writes_fsrs_state_and_due_at(
    session: Session,
    service: ReviewService,
    adapter: FsrsAdapter,
) -> None:
    user = _create_user(session)
    card = _create_card(session, user)

    result = _activate(session, service, card, user)

    assert card.fsrs is not None
    assert card.due_at == _NOW
    assert result.due_at == _NOW
    state = adapter.deserialize_state(card.fsrs)
    assert state.due == _NOW
    assert state == result.fsrs_state


def test_repeated_activation_is_idempotent(session: Session, service: ReviewService) -> None:
    user = _create_user(session)
    card = _create_card(session, user)
    first = _activate(session, service, card, user)
    stored_payload = dict(card.fsrs or {})
    stored_due = card.due_at

    second = _activate(
        session,
        service,
        card,
        user,
        now=_NOW + timedelta(days=3),
    )

    assert second.due_at == first.due_at == stored_due
    assert card.due_at == stored_due
    assert card.fsrs == stored_payload
    assert card.status is CardStatus.ACTIVE


@pytest.mark.parametrize("status", [CardStatus.SUSPENDED, CardStatus.DELETED])
def test_activate_rejects_suspended_or_deleted_card(
    session: Session,
    service: ReviewService,
    status: CardStatus,
) -> None:
    user = _create_user(session)
    card = _create_card(session, user, status=status)

    with pytest.raises(CardNotReviewableError):
        _activate(session, service, card, user)


def test_activate_rejects_unknown_card(session: Session, service: ReviewService) -> None:
    user = _create_user(session)

    with pytest.raises(CardNotFoundError):
        service.activate_card(
            session,
            card_id=str(uuid4()),
            user_id=user.id,
            now=_NOW,
        )


def test_activate_is_scoped_to_user(session: Session, service: ReviewService) -> None:
    owner = _create_user(session, "ou_owner")
    other = _create_user(session, "ou_other")
    card = _create_card(session, owner)

    with pytest.raises(CardNotFoundError):
        service.activate_card(session, card_id=card.id, user_id=other.id, now=_NOW)


def test_activate_rejects_draft_with_existing_fsrs_state(
    session: Session,
    service: ReviewService,
) -> None:
    user = _create_user(session)
    card = _create_card(session, user)
    damaged_payload = {"unexpected": "state"}
    card.fsrs = damaged_payload
    session.commit()

    with pytest.raises(InvalidFsrsStateError):
        _activate(session, service, card, user)

    assert card.fsrs == damaged_payload
    assert card.status is CardStatus.DRAFT


def _create_source_cards(
    session: Session,
    user: User,
    statuses: list[CardStatus],
) -> tuple[Source, list[Card]]:
    source = Source(
        user_id=user.id,
        content="批量激活测试材料",
        status=SourceStatus.DRAFTED,
    )
    session.add(source)
    session.commit()
    cards: list[Card] = []
    for index, status in enumerate(statuses):
        card = Card(
            user_id=user.id,
            source_id=source.id,
            front=f"问题 {index}",
            back="答案",
            status=status,
        )
        session.add(card)
        session.commit()
        cards.append(card)
    return source, cards


def test_activate_source_cards_activates_all_drafts(
    session: Session,
    service: ReviewService,
) -> None:
    user = _create_user(session)
    source, cards = _create_source_cards(
        session,
        user,
        [CardStatus.DRAFT, CardStatus.DRAFT],
    )

    activated = service.activate_source_cards(
        session,
        source_id=source.id,
        user_id=user.id,
        now=_NOW,
    )

    assert activated == 2
    assert all(card.status is CardStatus.ACTIVE for card in cards)
    assert all(card.fsrs is not None for card in cards)
    assert all(card.due_at == _NOW for card in cards)


def test_activate_source_cards_commit_false_defers_commit(
    session: Session,
    service: ReviewService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user = _create_user(session)
    source, cards = _create_source_cards(
        session,
        user,
        [CardStatus.DRAFT, CardStatus.DRAFT],
    )
    commit_calls: list[bool] = []
    original_commit = session.commit

    def recording_commit() -> None:
        commit_calls.append(True)
        original_commit()

    monkeypatch.setattr(session, "commit", recording_commit)

    activated = service.activate_source_cards(
        session,
        source_id=source.id,
        user_id=user.id,
        now=_NOW,
        commit=False,
    )

    assert activated == 2
    assert commit_calls == []
    assert all(card.status is CardStatus.ACTIVE for card in cards)

    session.commit()
    assert commit_calls == [True]


def test_activate_source_cards_commit_false_rolls_back_on_invalid_card(
    session: Session,
    service: ReviewService,
) -> None:
    user = _create_user(session)
    source, cards = _create_source_cards(
        session,
        user,
        [CardStatus.DRAFT, CardStatus.DELETED],
    )

    with pytest.raises(CardNotReviewableError):
        service.activate_source_cards(
            session,
            source_id=source.id,
            user_id=user.id,
            now=_NOW,
            commit=False,
        )

    session.expire_all()
    assert cards[0].status is CardStatus.DRAFT
    assert cards[0].fsrs is None
    assert cards[1].status is CardStatus.DELETED


def test_activate_source_cards_only_activates_remaining_drafts(
    session: Session,
    service: ReviewService,
) -> None:
    user = _create_user(session)
    source, cards = _create_source_cards(
        session,
        user,
        [CardStatus.ACTIVE, CardStatus.DRAFT],
    )
    first_due_at = _NOW - timedelta(days=1)
    state = FsrsAdapter().new_card(cards[0].id, first_due_at)
    cards[0].fsrs = FsrsAdapter().serialize_state(state)
    cards[0].due_at = first_due_at
    session.commit()

    activated = service.activate_source_cards(
        session,
        source_id=source.id,
        user_id=user.id,
        now=_NOW,
    )

    assert activated == 1
    assert cards[0].due_at == first_due_at
    assert cards[1].status is CardStatus.ACTIVE
    assert cards[1].due_at == _NOW


def test_activate_source_cards_is_scoped_to_user(
    session: Session,
    service: ReviewService,
) -> None:
    owner = _create_user(session, "ou_batch_owner")
    other = _create_user(session, "ou_batch_other")
    source, cards = _create_source_cards(
        session,
        owner,
        [CardStatus.DRAFT],
    )

    activated = service.activate_source_cards(
        session,
        source_id=source.id,
        user_id=other.id,
        now=_NOW,
    )

    assert activated == 0
    assert cards[0].status is CardStatus.DRAFT
    assert cards[0].fsrs is None


def test_activate_source_cards_rolls_back_on_invalid_card(
    session: Session,
    service: ReviewService,
) -> None:
    user = _create_user(session)
    source, cards = _create_source_cards(
        session,
        user,
        [CardStatus.DRAFT, CardStatus.DELETED],
    )

    with pytest.raises(CardNotReviewableError):
        service.activate_source_cards(
            session,
            source_id=source.id,
            user_id=user.id,
            now=_NOW,
        )

    session.expire_all()
    assert cards[0].status is CardStatus.DRAFT
    assert cards[0].fsrs is None
    assert cards[0].due_at is None
    assert cards[1].status is CardStatus.DELETED


def test_activate_source_cards_rolls_back_on_corrupt_draft_fsrs(
    session: Session,
    service: ReviewService,
) -> None:
    user = _create_user(session)
    source, cards = _create_source_cards(
        session,
        user,
        [CardStatus.DRAFT, CardStatus.DRAFT],
    )
    cards[1].fsrs = {"unexpected": "state"}
    session.commit()

    with pytest.raises(InvalidFsrsStateError):
        service.activate_source_cards(
            session,
            source_id=source.id,
            user_id=user.id,
            now=_NOW,
        )

    session.expire_all()
    assert cards[0].status is CardStatus.DRAFT
    assert cards[0].fsrs is None
    assert cards[1].fsrs == {"unexpected": "state"}


def test_review_active_card_writes_review_log(
    session: Session,
    service: ReviewService,
) -> None:
    user = _create_user(session)
    card = _create_card(session, user)
    _activate(session, service, card, user)

    result = service.review_card(
        session,
        card_id=card.id,
        user_id=user.id,
        rating=ReviewRating.GOOD,
        reviewed_at=_NOW,
    )

    logs = _review_logs(session)
    assert len(logs) == 1
    assert result.review_log_id == logs[0].id
    assert logs[0].card_id == card.id
    assert logs[0].user_id == user.id
    assert logs[0].rating == int(ReviewRating.GOOD)
    assert logs[0].reviewed_at == _NOW


@pytest.mark.parametrize("rating", list(ReviewRating))
def test_all_ratings_write_valid_review_log(
    session: Session,
    service: ReviewService,
    rating: ReviewRating,
) -> None:
    user = _create_user(session)
    card = _create_card(session, user)
    _activate(session, service, card, user)

    result = service.review_card(
        session,
        card_id=card.id,
        user_id=user.id,
        rating=rating,
        reviewed_at=_NOW,
    )

    log = _review_logs(session)[0]
    assert log.rating == int(rating)
    assert result.rating is rating
    assert result.fsrs_state.last_review == _NOW


@pytest.mark.parametrize("rating", [True, False, 0, 5, -1, "1", "GOOD", 1.0])
def test_review_rejects_invalid_rating_without_writes(
    session: Session,
    service: ReviewService,
    rating: object,
) -> None:
    user = _create_user(session)
    card = _create_card(session, user)
    _activate(session, service, card, user)
    stored_payload = dict(card.fsrs or {})
    stored_due = card.due_at
    stored_updated_at = card.updated_at

    with pytest.raises(FsrsSchedulingError):
        service.review_card(
            session,
            card_id=card.id,
            user_id=user.id,
            rating=rating,
            reviewed_at=_NOW,
        )

    assert _review_logs(session) == []
    assert card.fsrs == stored_payload
    assert card.due_at == stored_due
    assert card.updated_at == stored_updated_at


@pytest.mark.parametrize("rating", [1, 2, 3, 4])
def test_review_accepts_integer_ratings(
    session: Session,
    service: ReviewService,
    rating: int,
) -> None:
    user = _create_user(session)
    card = _create_card(session, user)
    _activate(session, service, card, user)

    result = service.review_card(
        session,
        card_id=card.id,
        user_id=user.id,
        rating=rating,
        reviewed_at=_NOW,
    )

    log = _review_logs(session)[0]
    assert result.rating is ReviewRating(rating)
    assert log.rating == rating


def test_review_log_due_before_equals_previous_due(
    session: Session,
    service: ReviewService,
) -> None:
    user = _create_user(session)
    card = _create_card(session, user)
    activation = _activate(session, service, card, user)

    service.review_card(
        session,
        card_id=card.id,
        user_id=user.id,
        rating=ReviewRating.GOOD,
        reviewed_at=_NOW,
    )

    log = _review_logs(session)[0]
    assert log.due_before == activation.due_at == _NOW


def test_review_log_due_after_equals_new_fsrs_due(
    session: Session,
    service: ReviewService,
) -> None:
    user = _create_user(session)
    card = _create_card(session, user)
    _activate(session, service, card, user)

    result = service.review_card(
        session,
        card_id=card.id,
        user_id=user.id,
        rating=ReviewRating.EASY,
        reviewed_at=_NOW,
    )

    log = _review_logs(session)[0]
    assert log.due_after == result.due_after == result.fsrs_state.due
    assert log.due_after > _NOW


def test_card_due_at_matches_fsrs_json(
    session: Session,
    service: ReviewService,
    adapter: FsrsAdapter,
) -> None:
    user = _create_user(session)
    card = _create_card(session, user)
    _activate(session, service, card, user)

    result = service.review_card(
        session,
        card_id=card.id,
        user_id=user.id,
        rating=ReviewRating.GOOD,
        reviewed_at=_NOW,
    )

    assert card.fsrs is not None
    state = adapter.deserialize_state(card.fsrs)
    assert state.due == card.due_at == result.due_after


def test_review_rejects_draft_card(session: Session, service: ReviewService) -> None:
    user = _create_user(session)
    card = _create_card(session, user)

    with pytest.raises(CardNotReviewableError):
        service.review_card(
            session,
            card_id=card.id,
            user_id=user.id,
            rating=ReviewRating.GOOD,
            reviewed_at=_NOW,
        )

    assert _review_logs(session) == []


def test_review_rejects_card_before_due(session: Session, service: ReviewService) -> None:
    user = _create_user(session)
    card = _create_card(session, user)
    _activate(session, service, card, user)
    stored_payload = dict(card.fsrs or {})

    with pytest.raises(CardNotDueError):
        service.review_card(
            session,
            card_id=card.id,
            user_id=user.id,
            rating=ReviewRating.GOOD,
            reviewed_at=_NOW - timedelta(seconds=1),
        )

    assert card.due_at == _NOW
    assert card.fsrs == stored_payload
    assert _review_logs(session) == []


def test_review_is_scoped_to_user(session: Session, service: ReviewService) -> None:
    owner = _create_user(session, "ou_review_owner")
    other = _create_user(session, "ou_review_other")
    card = _create_card(session, owner)
    _activate(session, service, card, owner)

    with pytest.raises(CardNotFoundError):
        service.review_card(
            session,
            card_id=card.id,
            user_id=other.id,
            rating=ReviewRating.GOOD,
            reviewed_at=_NOW,
        )

    assert _review_logs(session) == []


def test_review_writes_session_id_when_provided(
    session: Session,
    service: ReviewService,
) -> None:
    user = _create_user(session)
    card = _create_card(session, user)
    _activate(session, service, card, user)
    review_session = _create_review_session(session, user, card=card)

    service.review_card(
        session,
        card_id=card.id,
        user_id=user.id,
        rating=ReviewRating.GOOD,
        reviewed_at=_NOW,
        review_session_id=review_session.id,
    )

    log = _review_logs(session)[0]
    assert log.session_id == review_session.id


def test_review_without_session_id_writes_null(
    session: Session,
    service: ReviewService,
) -> None:
    user = _create_user(session)
    card = _create_card(session, user)
    _activate(session, service, card, user)

    service.review_card(
        session,
        card_id=card.id,
        user_id=user.id,
        rating=ReviewRating.GOOD,
        reviewed_at=_NOW,
    )

    log = _review_logs(session)[0]
    assert log.session_id is None


def test_review_rejects_session_of_other_user(
    session: Session,
    service: ReviewService,
) -> None:
    owner = _create_user(session, "ou_session_owner")
    other = _create_user(session, "ou_session_other")
    card = _create_card(session, owner)
    _activate(session, service, card, owner)
    foreign_session = _create_review_session(session, other)
    stored_payload = dict(card.fsrs or {})

    with pytest.raises(InvalidReviewSessionError, match="复习会话无效"):
        service.review_card(
            session,
            card_id=card.id,
            user_id=owner.id,
            rating=ReviewRating.GOOD,
            reviewed_at=_NOW,
            review_session_id=foreign_session.id,
        )

    assert _review_logs(session) == []
    assert card.fsrs == stored_payload
    assert card.due_at == _NOW


def test_review_rejects_missing_session(
    session: Session,
    service: ReviewService,
) -> None:
    user = _create_user(session)
    card = _create_card(session, user)
    _activate(session, service, card, user)

    with pytest.raises(InvalidReviewSessionError, match="复习会话无效"):
        service.review_card(
            session,
            card_id=card.id,
            user_id=user.id,
            rating=ReviewRating.GOOD,
            reviewed_at=_NOW,
            review_session_id=str(uuid4()),
        )

    assert _review_logs(session) == []


def test_review_commit_false_rolls_back_session_linked_log(
    session: Session,
    database_engine: Engine,
    service: ReviewService,
) -> None:
    user = _create_user(session)
    card = _create_card(session, user)
    _activate(session, service, card, user)
    review_session = _create_review_session(session, user, card=card)

    service.review_card(
        session,
        card_id=card.id,
        user_id=user.id,
        rating=ReviewRating.GOOD,
        reviewed_at=_NOW,
        commit=False,
        review_session_id=review_session.id,
    )
    session.rollback()

    with Session(database_engine) as fresh_session:
        assert fresh_session.scalar(select(func.count()).select_from(ReviewLog)) == 0
        stored_card = fresh_session.get(Card, card.id)
        assert stored_card is not None
        assert stored_card.due_at == _NOW


def test_review_rejects_missing_fsrs_state(session: Session, service: ReviewService) -> None:
    user = _create_user(session)
    card = _create_card(session, user)
    _activate(session, service, card, user)
    card.fsrs = None
    session.commit()

    with pytest.raises(CardNotReviewableError):
        service.review_card(
            session,
            card_id=card.id,
            user_id=user.id,
            rating=ReviewRating.GOOD,
            reviewed_at=_NOW,
        )


def test_review_rejects_missing_due_at(session: Session, service: ReviewService) -> None:
    user = _create_user(session)
    card = _create_card(session, user)
    _activate(session, service, card, user)
    card.due_at = None
    session.commit()

    with pytest.raises(CardNotReviewableError):
        service.review_card(
            session,
            card_id=card.id,
            user_id=user.id,
            rating=ReviewRating.GOOD,
            reviewed_at=_NOW,
        )


def test_review_rejects_corrupt_fsrs_state(session: Session, service: ReviewService) -> None:
    user = _create_user(session)
    card = _create_card(session, user)
    _activate(session, service, card, user)
    card.fsrs = {"card_id": 1}
    session.commit()

    with pytest.raises(InvalidFsrsStateError):
        service.review_card(
            session,
            card_id=card.id,
            user_id=user.id,
            rating=ReviewRating.GOOD,
            reviewed_at=_NOW,
        )


def test_review_rejects_inconsistent_due(session: Session, service: ReviewService) -> None:
    user = _create_user(session)
    card = _create_card(session, user)
    _activate(session, service, card, user)
    card.due_at = _NOW + timedelta(minutes=5)
    session.commit()

    with pytest.raises(InvalidFsrsStateError):
        service.review_card(
            session,
            card_id=card.id,
            user_id=user.id,
            rating=ReviewRating.GOOD,
            reviewed_at=_NOW + timedelta(minutes=10),
        )


def test_review_rejects_naive_reviewed_at(session: Session, service: ReviewService) -> None:
    user = _create_user(session)
    card = _create_card(session, user)
    _activate(session, service, card, user)

    with pytest.raises(FsrsSchedulingError):
        service.review_card(
            session,
            card_id=card.id,
            user_id=user.id,
            rating=ReviewRating.GOOD,
            reviewed_at=datetime(2026, 11, 2, 12, 0),
        )

    assert _review_logs(session) == []


def test_review_converts_non_utc_aware_time(
    session: Session,
    service: ReviewService,
) -> None:
    user = _create_user(session)
    card = _create_card(session, user)
    _activate(session, service, card, user)
    reviewed_at = _NOW.astimezone(timezone(timedelta(hours=8)))

    result = service.review_card(
        session,
        card_id=card.id,
        user_id=user.id,
        rating=ReviewRating.GOOD,
        reviewed_at=reviewed_at,
    )

    log = _review_logs(session)[0]
    assert result.reviewed_at == _NOW
    assert log.reviewed_at == _NOW
    assert log.reviewed_at.tzinfo is UTC


def test_review_commit_failure_rolls_back_card_and_log(
    session: Session,
    database_engine: Engine,
    service: ReviewService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user = _create_user(session)
    card = _create_card(session, user)
    _activate(session, service, card, user)
    stored_payload = dict(card.fsrs or {})
    stored_due = card.due_at
    card_id = card.id

    def _fail_commit() -> None:
        raise RuntimeError("forced commit failure")

    monkeypatch.setattr(session, "commit", _fail_commit)

    with pytest.raises(RuntimeError):
        service.review_card(
            session,
            card_id=card_id,
            user_id=user.id,
            rating=ReviewRating.GOOD,
            reviewed_at=_NOW,
        )

    with Session(database_engine) as fresh_session:
        stored_card = fresh_session.get(Card, card_id)
        assert stored_card is not None
        assert stored_card.fsrs == stored_payload
        assert stored_card.due_at == stored_due
        assert fresh_session.scalar(select(func.count()).select_from(ReviewLog)) == 0


def test_review_commit_false_defers_commit_until_caller_commits(
    session: Session,
    database_engine: Engine,
    service: ReviewService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user = _create_user(session)
    card = _create_card(session, user)
    _activate(session, service, card, user)
    commit_calls: list[bool] = []
    original_commit = session.commit

    def recording_commit() -> None:
        commit_calls.append(True)
        original_commit()

    monkeypatch.setattr(session, "commit", recording_commit)

    result = service.review_card(
        session,
        card_id=card.id,
        user_id=user.id,
        rating=ReviewRating.GOOD,
        reviewed_at=_NOW,
        commit=False,
    )

    assert commit_calls == []
    with Session(database_engine) as fresh_session:
        stored_card = fresh_session.get(Card, card.id)
        assert stored_card is not None
        assert stored_card.due_at == _NOW
        assert fresh_session.scalar(select(func.count()).select_from(ReviewLog)) == 0

    session.commit()

    assert commit_calls == [True]
    with Session(database_engine) as fresh_session:
        stored_card = fresh_session.get(Card, card.id)
        stored_log = fresh_session.scalar(select(ReviewLog))
        assert stored_card is not None
        assert stored_card.due_at == result.due_after
        assert stored_log is not None
        assert stored_log.id == result.review_log_id


def test_review_commit_false_rolls_back_on_flush_failure(
    session: Session,
    database_engine: Engine,
    service: ReviewService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user = _create_user(session)
    card = _create_card(session, user)
    activation = _activate(session, service, card, user)
    stored_payload = dict(card.fsrs or {})

    def _fail_flush() -> None:
        raise RuntimeError("forced flush failure")

    monkeypatch.setattr(session, "flush", _fail_flush)

    with pytest.raises(RuntimeError):
        service.review_card(
            session,
            card_id=card.id,
            user_id=user.id,
            rating=ReviewRating.GOOD,
            reviewed_at=_NOW,
            commit=False,
        )

    with Session(database_engine) as fresh_session:
        stored_card = fresh_session.get(Card, card.id)
        assert stored_card is not None
        assert stored_card.fsrs == stored_payload
        assert stored_card.due_at == activation.due_at
        assert fresh_session.scalar(select(func.count()).select_from(ReviewLog)) == 0


def test_list_due_cards_filters_status_and_due(
    session: Session,
    service: ReviewService,
    adapter: FsrsAdapter,
) -> None:
    user = _create_user(session)
    active_due = _make_active_card(session, user, adapter, _NOW)
    _make_active_card(session, user, adapter, _NOW + timedelta(hours=1))
    draft = _create_card(session, user)
    draft.due_at = _NOW
    session.commit()
    suspended = _make_active_card(session, user, adapter, _NOW)
    suspended.status = CardStatus.SUSPENDED
    session.commit()
    deleted = _make_active_card(session, user, adapter, _NOW)
    deleted.status = CardStatus.DELETED
    session.commit()
    active_without_due = _make_active_card(session, user, adapter, _NOW)
    active_without_due.due_at = None
    session.commit()

    due_cards = service.list_due_cards(session, user_id=user.id, now=_NOW)

    assert [card.card_id for card in due_cards] == [active_due.id]
    assert due_cards[0].due_at == _NOW
    assert due_cards[0].front == active_due.front


def test_list_due_cards_orders_by_due_then_id(
    session: Session,
    service: ReviewService,
    adapter: FsrsAdapter,
) -> None:
    user = _create_user(session)
    later = _make_active_card(session, user, adapter, _NOW + timedelta(hours=1))
    first = _make_active_card(session, user, adapter, _NOW)
    second = _make_active_card(session, user, adapter, _NOW)
    tied_ids = sorted([first.id, second.id])

    due_cards = service.list_due_cards(
        session,
        user_id=user.id,
        now=_NOW + timedelta(hours=2),
    )

    assert [card.card_id for card in due_cards] == [*tied_ids, later.id]


def test_list_due_cards_limit_boundaries(
    session: Session,
    service: ReviewService,
    adapter: FsrsAdapter,
) -> None:
    user = _create_user(session)
    for index in range(3):
        _make_active_card(session, user, adapter, _NOW - timedelta(minutes=index))

    assert len(service.list_due_cards(session, user_id=user.id, now=_NOW, limit=1)) == 1
    assert len(service.list_due_cards(session, user_id=user.id, now=_NOW, limit=50)) == 3


@pytest.mark.parametrize("limit", [0, -1, 51, True, False])
def test_list_due_cards_rejects_invalid_limit(
    session: Session,
    service: ReviewService,
    limit: int,
) -> None:
    with pytest.raises(ValueError):
        service.list_due_cards(session, user_id="missing", limit=limit)
