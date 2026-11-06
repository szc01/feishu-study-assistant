from __future__ import annotations

import logging
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from app.db.engine import create_engine_from_url
from app.db.models import Card, ReviewLog, ReviewSession, Source, User
from app.db.session import Database
from app.domain.cards import Confidence
from app.domain.types import CardStatus, ReviewSessionStatus, SourceStatus
from app.services.card_management_service import (
    CardManagementService,
    CardNotFoundError,
    CardReferenceAmbiguousError,
    InvalidCardPageError,
    InvalidCardReferenceError,
)
from app.services.review_service import ReviewService
from app.services.review_session_service import (
    ReviewPromptKind,
    ReviewSessionService,
)

NOW = datetime(2026, 11, 3, 12, 0, tzinfo=UTC)


@pytest.fixture
def database_engine(migrated_database: tuple[str, Path]) -> Iterator[Engine]:
    database_url, _ = migrated_database
    engine = create_engine_from_url(database_url)
    yield engine
    engine.dispose()


@pytest.fixture
def database(database_engine: Engine) -> Database:
    return Database(database_engine)


@pytest.fixture
def service(database: Database) -> CardManagementService:
    return CardManagementService(database=database, now=lambda: NOW)


def _user(database: Database, external_id: str = "ou_1") -> str:
    with database.session() as session:
        user = User(channel="feishu", external_id=external_id, chat_id="oc_1")
        session.add(user)
        session.commit()
        return user.id


def _source(
    database: Database,
    user_id: str,
    content: str = "来源原文保持",
) -> str:
    with database.session() as session:
        source = Source(
            user_id=user_id,
            content=content,
            status=SourceStatus.ACCEPTED,
        )
        session.add(source)
        session.commit()
        return source.id


def _active_card(
    database: Database,
    *,
    user_id: str,
    source_id: str | None = None,
    card_id: str | None = None,
    front: str = "问题",
    back: str = "答案",
    due_at: datetime | None = NOW,
    created_at: datetime | None = None,
    status: CardStatus = CardStatus.ACTIVE,
    tags: list[str] | None = None,
    source_quote: str | None = None,
    confidence: Confidence | None = None,
    fsrs: dict[str, Any] | None = None,
) -> str:
    with database.session() as session:
        card = Card(
            id=card_id or str(uuid4()),
            user_id=user_id,
            source_id=source_id or _source_id(session, user_id),
            front=front,
            back=back,
            status=status,
            tags=tags or [],
            source_quote=source_quote,
            confidence=confidence,
            fsrs=fsrs,
            due_at=due_at,
            created_at=created_at or NOW,
            updated_at=created_at or NOW,
        )
        session.add(card)
        session.commit()
        return card.id


def _source_id(session: Session, user_id: str) -> str:
    source = Source(
        user_id=user_id,
        content="来源原文保持",
        status=SourceStatus.ACCEPTED,
    )
    session.add(source)
    session.flush()
    return source.id


def _short_id(card_id: str) -> str:
    return card_id.replace("-", "").lower()[:12]


def _cards(database: Database) -> list[Card]:
    with database.session() as session:
        return list(session.scalars(select(Card).order_by(Card.id.asc())))


def _card(database: Database, card_id: str) -> Card | None:
    with database.session() as session:
        return session.scalar(select(Card).where(Card.id == card_id))


def _session(database: Database, user_id: str) -> ReviewSession | None:
    with database.session() as session:
        return session.scalar(
            select(ReviewSession).where(ReviewSession.user_id == user_id)
        )


def _log_count(database: Database) -> int:
    with database.session() as session:
        return int(session.scalar(select(func.count()).select_from(ReviewLog)) or 0)


def test_list_empty_returns_empty_page(
    database: Database,
    service: CardManagementService,
) -> None:
    user_id = _user(database)

    page = service.list_active_cards(user_id)

    assert page.page == 1
    assert page.page_size == 10
    assert page.total == 0
    assert page.total_pages == 0
    assert page.cards == ()


def test_list_paginates_and_sorts_active_cards(
    database: Database,
    service: CardManagementService,
) -> None:
    user_id = _user(database)
    other_user = _user(database, external_id="ou_other")
    source_id = _source(database, user_id)
    expected: list[str] = []
    for index in range(12):
        card_id = _active_card(
            database,
            user_id=user_id,
            source_id=source_id,
            front=f"问题 {index}",
            due_at=NOW + timedelta(minutes=index),
            created_at=NOW - timedelta(minutes=index),
        )
        expected.append(_short_id(card_id))
    _active_card(
        database,
        user_id=user_id,
        source_id=source_id,
        front="草稿卡片",
        status=CardStatus.DRAFT,
        due_at=None,
    )
    _active_card(
        database,
        user_id=other_user,
        front="别人的卡片",
    )

    first_page = service.list_active_cards(user_id)
    second_page = service.list_active_cards(user_id, page=2)

    assert first_page.total == 12
    assert first_page.total_pages == 2
    assert [card.reference for card in first_page.cards] == expected[:10]
    assert [card.reference for card in second_page.cards] == expected[10:]
    assert second_page.cards[0].front == "问题 10"


def test_list_truncates_long_fronts(
    database: Database,
    service: CardManagementService,
) -> None:
    user_id = _user(database)
    _active_card(database, user_id=user_id, front="长" * 100)
    _active_card(database, user_id=user_id, front="短问题")

    page = service.list_active_cards(user_id)

    summaries = [card.front for card in page.cards]
    long_summary = next(summary for summary in summaries if len(summary) > 3)
    assert "短问题" in summaries
    assert len(long_summary) == 60
    assert long_summary.endswith("…")


@pytest.mark.parametrize("page", [0, 101, True, 1.5])
def test_list_rejects_invalid_page(
    database: Database,
    service: CardManagementService,
    page: object,
) -> None:
    user_id = _user(database)

    with pytest.raises(InvalidCardPageError):
        service.list_active_cards(user_id, page=page)  # type: ignore[arg-type]


def test_list_rejects_page_beyond_last_page(
    database: Database,
    service: CardManagementService,
) -> None:
    user_id = _user(database)
    _active_card(database, user_id=user_id)

    with pytest.raises(InvalidCardPageError):
        service.list_active_cards(user_id, page=2)


def test_resolve_accepts_eight_twelve_and_thirty_two_characters(
    database: Database,
    service: CardManagementService,
) -> None:
    user_id = _user(database)
    card_id = "ab12cd34-ef56-7890-abcd-ef1234567890"
    _active_card(database, user_id=user_id, card_id=card_id, front="什么是 FSRS？")

    for reference in ("ab12cd34", "AB12CD34EF56", "ab12cd34ef567890abcdef1234567890"):
        card = service.resolve_active_card(user_id, reference)
        assert card.reference == "ab12cd34ef56"
        assert card.front == "什么是 FSRS？"


@pytest.mark.parametrize("reference", ["", "abc", "g" * 8, "a" * 33])
def test_resolve_rejects_invalid_reference_format(
    database: Database,
    service: CardManagementService,
    reference: str,
) -> None:
    user_id = _user(database)

    with pytest.raises(InvalidCardReferenceError):
        service.resolve_active_card(user_id, reference)


def test_resolve_reports_missing_card(
    database: Database,
    service: CardManagementService,
) -> None:
    user_id = _user(database)

    with pytest.raises(CardNotFoundError):
        service.resolve_active_card(user_id, "abcdef12")


def test_resolve_isolates_other_users_cards(
    database: Database,
    service: CardManagementService,
) -> None:
    owner_id = _user(database)
    other_id = _user(database, external_id="ou_other")
    card_id = _active_card(database, user_id=owner_id)

    with pytest.raises(CardNotFoundError):
        service.resolve_active_card(other_id, _short_id(card_id))
    with pytest.raises(CardNotFoundError):
        service.delete_active_card(other_id, _short_id(card_id), NOW)

    assert len(_cards(database)) == 1


def test_ambiguous_active_prefix_is_rejected_without_deleting(
    database: Database,
    service: CardManagementService,
) -> None:
    user_id = _user(database)
    first_id = "aaaaaaaa-0000-0000-0000-000000000001"
    second_id = "aaaaaaaa-1111-0000-0000-000000000002"
    _active_card(database, user_id=user_id, card_id=first_id)
    _active_card(database, user_id=user_id, card_id=second_id)

    with pytest.raises(CardReferenceAmbiguousError):
        service.resolve_active_card(user_id, "aaaaaaaa")
    with pytest.raises(CardReferenceAmbiguousError):
        service.delete_active_card(user_id, "aaaaaaaa", NOW)

    assert all(card.status is CardStatus.ACTIVE for card in _cards(database))


def test_ambiguous_active_and_deleted_prefix_is_rejected(
    database: Database,
    service: CardManagementService,
) -> None:
    user_id = _user(database)
    active_id = "bbbbbbbb-0000-0000-0000-000000000001"
    deleted_id = "bbbbbbbb-1111-0000-0000-000000000002"
    _active_card(database, user_id=user_id, card_id=active_id, front="仍激活")
    _active_card(
        database,
        user_id=user_id,
        card_id=deleted_id,
        status=CardStatus.DELETED,
        front="",
        back="",
        due_at=None,
    )

    with pytest.raises(CardReferenceAmbiguousError):
        service.delete_active_card(user_id, "bbbbbbbb", NOW)

    active_card = _card(database, active_id)
    assert active_card is not None
    assert active_card.front == "仍激活"
    assert _card(database, deleted_id) is not None


def test_resolve_does_not_delete_card(
    database: Database,
    service: CardManagementService,
) -> None:
    user_id = _user(database)
    card_id = _active_card(database, user_id=user_id)

    service.resolve_active_card(user_id, _short_id(card_id))

    assert _card(database, card_id) is not None


def test_delete_keeps_cleared_tombstone_and_other_active_card(
    database: Database,
    service: CardManagementService,
) -> None:
    user_id = _user(database)
    source_id = _source(database, user_id)
    target_id = _active_card(
        database,
        user_id=user_id,
        source_id=source_id,
        front="待删除",
        back="SECRET-BACK",
        tags=["SECRET-TAG"],
        source_quote="SECRET-QUOTE",
        confidence=Confidence.HIGH,
        fsrs={"secret": "SECRET-FSRS"},
    )
    kept_id = _active_card(database, user_id=user_id, front="保留")
    moment = NOW + timedelta(minutes=1)

    result = service.delete_active_card(user_id, _short_id(target_id), moment)

    target = _card(database, target_id)
    kept = _card(database, kept_id)
    assert result.reference == _short_id(target_id)
    assert result.session_abandoned is False
    assert result.already_deleted is False
    assert target is not None
    assert target.status is CardStatus.DELETED
    assert target.front == ""
    assert target.back == ""
    assert target.tags == []
    assert target.source_quote is None
    assert target.confidence is None
    assert target.fsrs is None
    assert target.due_at is None
    assert target.updated_at == moment
    assert target.source_id == source_id
    assert kept is not None
    assert kept.status is CardStatus.ACTIVE
    assert kept.front == "保留"


@pytest.mark.parametrize("status", [CardStatus.DRAFT, CardStatus.SUSPENDED])
def test_delete_ignores_draft_and_suspended_cards(
    database: Database,
    service: CardManagementService,
    status: CardStatus,
) -> None:
    user_id = _user(database)
    card_id = _active_card(
        database,
        user_id=user_id,
        status=status,
        due_at=None,
        front="不可删除",
    )

    with pytest.raises(CardNotFoundError):
        service.delete_active_card(user_id, _short_id(card_id), NOW)

    card = _card(database, card_id)
    assert card is not None
    assert card.status is status
    assert card.front == "不可删除"


def test_repeated_confirm_returns_already_deleted_without_changes(
    database: Database,
    service: CardManagementService,
) -> None:
    user_id = _user(database)
    card_id = _active_card(
        database,
        user_id=user_id,
        front="待删除",
        due_at=NOW - timedelta(minutes=1),
    )

    first_moment = NOW + timedelta(minutes=1)
    first = service.delete_active_card(user_id, _short_id(card_id), first_moment)
    before = _card(database, card_id)
    second = service.delete_active_card(
        user_id,
        _short_id(card_id),
        NOW + timedelta(hours=1),
    )
    after = _card(database, card_id)

    assert first.already_deleted is False
    assert second.already_deleted is True
    assert second.session_abandoned is False
    assert after is not None
    assert after.status is CardStatus.DELETED
    assert after.front == ""
    assert after.updated_at == first_moment
    assert before is not None
    assert after.updated_at == before.updated_at


def test_delete_removes_review_logs_and_keeps_source(
    database: Database,
    service: CardManagementService,
) -> None:
    user_id = _user(database)
    source_id = _source(database, user_id)
    card_id = _active_card(database, user_id=user_id, source_id=source_id)
    with database.session() as session:
        session.add(
            ReviewLog(
                card_id=card_id,
                user_id=user_id,
                rating=3,
                reviewed_at=NOW - timedelta(days=1),
                due_before=NOW - timedelta(days=1),
                due_after=NOW,
            )
        )
        session.commit()
    assert _log_count(database) == 1

    service.delete_active_card(user_id, _short_id(card_id), NOW)

    assert _log_count(database) == 0
    assert _card(database, card_id) is not None
    with database.session() as session:
        source = session.scalar(select(Source).where(Source.id == source_id))
        assert source is not None
        assert source.content == "来源原文保持"


def test_delete_current_card_abandons_active_session(
    database: Database,
    service: CardManagementService,
) -> None:
    user_id = _user(database)
    card_id = _active_card(
        database,
        user_id=user_id,
        due_at=NOW - timedelta(minutes=1),
    )
    review = ReviewSessionService(database=database, now=lambda: NOW)
    prompt = review.start(user_id)
    assert prompt.kind is ReviewPromptKind.QUESTION
    moment = NOW + timedelta(minutes=5)

    result = service.delete_active_card(user_id, _short_id(card_id), moment)

    session_row = _session(database, user_id)
    assert result.session_abandoned is True
    assert session_row is not None
    assert session_row.status is ReviewSessionStatus.ABANDONED
    assert session_row.current_card_id is None
    assert session_row.version == 2
    assert session_row.updated_at == moment
    tombstone = _card(database, card_id)
    assert tombstone is not None
    assert tombstone.status is CardStatus.DELETED


def test_delete_non_current_card_keeps_session(
    database: Database,
    service: CardManagementService,
) -> None:
    user_id = _user(database)
    first_id = _active_card(
        database,
        user_id=user_id,
        due_at=NOW - timedelta(minutes=2),
    )
    second_id = _active_card(
        database,
        user_id=user_id,
        due_at=NOW - timedelta(minutes=1),
    )
    review = ReviewSessionService(database=database, now=lambda: NOW)
    review.start(user_id)
    before = _session(database, user_id)
    assert before is not None
    assert before.current_card_id == first_id

    result = service.delete_active_card(user_id, _short_id(second_id), NOW)

    after = _session(database, user_id)
    assert result.session_abandoned is False
    assert after is not None
    assert after.status is ReviewSessionStatus.ACTIVE
    assert after.current_card_id == first_id
    assert after.version == 1
    tombstone = _card(database, second_id)
    assert tombstone is not None
    assert tombstone.status is CardStatus.DELETED


def test_deleted_card_is_not_due_or_reviewable(
    database: Database,
    service: CardManagementService,
) -> None:
    user_id = _user(database)
    card_id = _active_card(
        database,
        user_id=user_id,
        due_at=NOW - timedelta(minutes=1),
    )
    review = ReviewSessionService(database=database, now=lambda: NOW)

    service.delete_active_card(user_id, _short_id(card_id), NOW)

    with database.session() as session:
        due_cards = ReviewService().list_due_cards(session, user_id=user_id, now=NOW)
    assert due_cards == []
    prompt = review.start(user_id)
    assert prompt.kind is ReviewPromptKind.NO_DUE
    tombstone = _card(database, card_id)
    assert tombstone is not None
    assert tombstone.status is CardStatus.DELETED


def test_delete_rolls_back_content_logs_and_session(
    database: Database,
    service: CardManagementService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = _user(database)
    card_id = _active_card(
        database,
        user_id=user_id,
        front="SECRET-QUESTION",
        back="SECRET-ANSWER",
        tags=["SECRET-TAG"],
        source_quote="SECRET-QUOTE",
        confidence=Confidence.HIGH,
        fsrs={"secret": "SECRET-FSRS"},
        due_at=NOW - timedelta(minutes=1),
    )
    review = ReviewSessionService(database=database, now=lambda: NOW)
    review.start(user_id)
    session_row = _session(database, user_id)
    assert session_row is not None
    with database.session() as session:
        session.add(
            ReviewLog(
                card_id=card_id,
                user_id=user_id,
                session_id=session_row.id,
                rating=3,
                reviewed_at=NOW - timedelta(days=1),
                due_before=NOW - timedelta(days=1),
                due_after=NOW,
            )
        )
        session.commit()

    def failing_commit(session: Session) -> None:
        raise RuntimeError("forced delete commit failure")

    monkeypatch.setattr(Session, "commit", failing_commit)

    with pytest.raises(RuntimeError):
        service.delete_active_card(user_id, _short_id(card_id), NOW)

    monkeypatch.undo()
    card = _card(database, card_id)
    assert card is not None
    assert card.status is CardStatus.ACTIVE
    assert card.front == "SECRET-QUESTION"
    assert card.back == "SECRET-ANSWER"
    assert card.tags == ["SECRET-TAG"]
    assert card.source_quote == "SECRET-QUOTE"
    assert card.confidence is Confidence.HIGH
    assert card.fsrs == {"secret": "SECRET-FSRS"}
    assert card.due_at == NOW - timedelta(minutes=1)
    assert _log_count(database) == 1
    after = _session(database, user_id)
    assert after is not None
    assert after.status is ReviewSessionStatus.ACTIVE
    assert after.current_card_id == card_id
    assert after.version == 1


def test_other_user_cannot_match_tombstone(
    database: Database,
    service: CardManagementService,
) -> None:
    owner_id = _user(database)
    other_id = _user(database, external_id="ou_other")
    card_id = _active_card(database, user_id=owner_id)
    reference = _short_id(card_id)
    service.delete_active_card(owner_id, reference, NOW)

    with pytest.raises(CardNotFoundError):
        service.delete_active_card(other_id, reference, NOW + timedelta(hours=1))

    tombstone = _card(database, card_id)
    assert tombstone is not None
    assert tombstone.status is CardStatus.DELETED
    assert tombstone.front == ""


def test_operations_do_not_log_card_or_source_content(
    database: Database,
    service: CardManagementService,
    caplog: pytest.LogCaptureFixture,
) -> None:
    user_id = _user(database)
    source_id = _source(database, user_id, content="SECRET-SOURCE")
    card_id = _active_card(
        database,
        user_id=user_id,
        source_id=source_id,
        front="SECRET-QUESTION",
        back="SECRET-ANSWER",
        tags=["SECRET-TAG"],
    )

    with caplog.at_level(logging.DEBUG):
        page = service.list_active_cards(user_id)
        service.resolve_active_card(user_id, _short_id(card_id))
        service.delete_active_card(user_id, _short_id(card_id), NOW)

    assert page.total == 1
    for secret in (
        "SECRET-QUESTION",
        "SECRET-ANSWER",
        "SECRET-TAG",
        "SECRET-SOURCE",
    ):
        assert secret not in caplog.text


def test_contentful_deleted_draft_is_not_a_tombstone(
    database: Database,
    service: CardManagementService,
) -> None:
    user_id = _user(database)
    card_id = _active_card(
        database,
        user_id=user_id,
        status=CardStatus.DELETED,
        front="历史草稿问题",
        back="历史草稿答案",
        tags=["历史标签"],
        source_quote="历史引用",
        confidence=Confidence.LOW,
        due_at=None,
    )

    with pytest.raises(CardNotFoundError):
        service.delete_active_card(user_id, _short_id(card_id), NOW)

    card = _card(database, card_id)
    assert card is not None
    assert card.status is CardStatus.DELETED
    assert card.front == "历史草稿问题"
    assert card.back == "历史草稿答案"
    assert card.tags == ["历史标签"]
    assert card.source_quote == "历史引用"
    assert card.confidence is Confidence.LOW


def test_active_card_wins_over_two_contentful_deleted_drafts(
    database: Database,
    service: CardManagementService,
) -> None:
    user_id = _user(database)
    active_id = "cccccccc-0000-0000-0000-000000000001"
    first_draft_id = "cccccccc-1111-0000-0000-000000000002"
    second_draft_id = "cccccccc-2222-0000-0000-000000000003"
    _active_card(database, user_id=user_id, card_id=active_id, front="活跃卡片")
    _active_card(
        database,
        user_id=user_id,
        card_id=first_draft_id,
        status=CardStatus.DELETED,
        front="旧草稿一",
        back="旧答案一",
        tags=["旧标签一"],
        due_at=None,
    )
    _active_card(
        database,
        user_id=user_id,
        card_id=second_draft_id,
        status=CardStatus.DELETED,
        front="旧草稿二",
        back="旧答案二",
        tags=["旧标签二"],
        due_at=None,
    )

    result = service.delete_active_card(user_id, "cccccccc", NOW + timedelta(minutes=1))

    active = _card(database, active_id)
    first_draft = _card(database, first_draft_id)
    second_draft = _card(database, second_draft_id)
    assert result.already_deleted is False
    assert active is not None
    assert active.status is CardStatus.DELETED
    assert active.front == ""
    assert first_draft is not None
    assert first_draft.status is CardStatus.DELETED
    assert first_draft.front == "旧草稿一"
    assert first_draft.tags == ["旧标签一"]
    assert second_draft is not None
    assert second_draft.front == "旧草稿二"
    assert second_draft.tags == ["旧标签二"]


def test_active_and_real_tombstone_same_prefix_is_ambiguous(
    database: Database,
    service: CardManagementService,
) -> None:
    user_id = _user(database)
    active_id = "dddddddd-0000-0000-0000-000000000001"
    tombstone_id = "dddddddd-1111-0000-0000-000000000002"
    _active_card(database, user_id=user_id, card_id=active_id, front="活跃卡片")
    _active_card(database, user_id=user_id, card_id=tombstone_id)
    first_moment = NOW + timedelta(minutes=1)
    service.delete_active_card(
        user_id,
        _short_id(tombstone_id),
        first_moment,
    )
    tombstone_before = _card(database, tombstone_id)

    with pytest.raises(CardReferenceAmbiguousError):
        service.delete_active_card(
            user_id,
            "dddddddd",
            NOW + timedelta(hours=1),
        )

    active = _card(database, active_id)
    tombstone_after = _card(database, tombstone_id)
    assert active is not None
    assert active.status is CardStatus.ACTIVE
    assert tombstone_before is not None
    assert tombstone_after is not None
    assert tombstone_after.status is CardStatus.DELETED
    assert tombstone_after.updated_at == tombstone_before.updated_at


@pytest.mark.parametrize(
    "leftover",
    [
        {"back": "SECRET-OLD-ANSWER"},
        {"tags": ["SECRET-OLD-TAG"]},
        {"source_quote": "SECRET-OLD-QUOTE"},
        {"confidence": Confidence.HIGH},
        {"fsrs": {"secret": "SECRET-OLD-FSRS"}},
        {"due_at": NOW - timedelta(minutes=1)},
    ],
)
def test_partially_cleared_deleted_card_is_not_a_tombstone(
    database: Database,
    service: CardManagementService,
    leftover: dict[str, Any],
) -> None:
    user_id = _user(database)
    values: dict[str, Any] = {
        "back": "",
        "tags": [],
        "source_quote": None,
        "confidence": None,
        "fsrs": None,
        "due_at": None,
    }
    values.update(leftover)
    card_id = _active_card(
        database,
        user_id=user_id,
        status=CardStatus.DELETED,
        front="",
        **values,
    )

    with pytest.raises(CardNotFoundError):
        service.delete_active_card(user_id, _short_id(card_id), NOW)

    card = _card(database, card_id)
    assert card is not None
    assert card.status is CardStatus.DELETED
    assert card.front == ""


def test_other_user_cannot_probe_deleted_draft_or_tombstone(
    database: Database,
    service: CardManagementService,
) -> None:
    owner_id = _user(database)
    other_id = _user(database, external_id="ou_other")
    draft_id = "eeeeeeee-0000-0000-0000-000000000001"
    tombstone_id = "ffffffff-0000-0000-0000-000000000002"
    _active_card(
        database,
        user_id=owner_id,
        card_id=draft_id,
        status=CardStatus.DELETED,
        front="旧草稿问题",
        back="旧草稿答案",
        tags=["旧标签"],
        due_at=None,
    )
    _active_card(database, user_id=owner_id, card_id=tombstone_id)
    service.delete_active_card(
        owner_id,
        _short_id(tombstone_id),
        NOW + timedelta(minutes=1),
    )

    for reference in (_short_id(draft_id), _short_id(tombstone_id)):
        with pytest.raises(CardNotFoundError):
            service.delete_active_card(
                other_id,
                reference,
                NOW + timedelta(hours=1),
            )

    draft = _card(database, draft_id)
    tombstone = _card(database, tombstone_id)
    assert draft is not None
    assert draft.front == "旧草稿问题"
    assert draft.tags == ["旧标签"]
    assert tombstone is not None
    assert tombstone.status is CardStatus.DELETED
    assert tombstone.front == ""
