from __future__ import annotations

import logging
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from app.channels.base import OutgoingCard, OutgoingText
from app.channels.feishu.cards import HELP_CARD_TITLE
from app.channels.feishu.commands import PONG_TEXT, UNKNOWN_COMMAND_TEXT
from app.db.engine import create_engine_from_url
from app.db.models import Card, Source, User
from app.db.session import Database
from app.domain.cards import CardDraft, Confidence, GenerateCardsRequest, GenerateCardsResult
from app.domain.types import CardStatus, SourceStatus
from app.services.review_service import ReviewService
from app.services.study_workflow import (
    ALREADY_ACCEPTED_TEXT,
    ALREADY_DISCARDED_TEXT,
    ANSWER_WRONG_STEP_TEXT,
    CARD_DELETE_FAILED_TEXT,
    CARD_DELETED_TEXT,
    CARD_NOT_FOUND_TEXT,
    CARD_REFERENCE_AMBIGUOUS_TEXT,
    CARDS_USAGE_TEXT,
    CONTENT_TOO_LONG_TEXT,
    DELETE_USAGE_TEXT,
    DISCARD_ACTIVE_CARDS_TEXT,
    DISCARDED_TEXT,
    EMPTY_CONTENT_TEXT,
    GENERATION_FAILED_TEXT,
    NO_ACCEPTABLE_DRAFT_TEXT,
    NO_ACTIVE_CARD_TEXT,
    NO_ACTIVE_REVIEW_TEXT,
    NO_DRAFT_TO_DISCARD_TEXT,
    NO_DUE_REVIEW_TEXT,
    NO_PENDING_TEXT,
    NO_RETRY_TEXT,
    PENDING_DRAFT_CONFLICT_TEXT,
    RATE_USAGE_TEXT,
    RATE_WRONG_STEP_TEXT,
    REVIEW_COMPLETED_TEXT,
    REVIEW_STOPPED_TEXT,
    StudyWorkflowService,
)

NOW = datetime(2026, 11, 3, 12, 0, tzinfo=UTC)
SOURCE_TEXT = "光合作用把光能转化为化学能，储存在有机物中。"


class FakeGenerator:
    def __init__(
        self,
        *,
        cards: list[CardDraft] | None = None,
        error: Exception | None = None,
    ) -> None:
        self.requests: list[GenerateCardsRequest] = []
        self.cards = cards if cards is not None else [_draft("光合作用的产物是什么？")]
        self.error = error
        self.closed = False

    async def generate(self, request: GenerateCardsRequest) -> GenerateCardsResult:
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        return GenerateCardsResult.from_request(
            request,
            cards=self.cards,
            provider="fake",
        )

    async def close(self) -> None:
        self.closed = True


def _draft(front: str) -> CardDraft:
    return CardDraft(
        front=front,
        back="有机物和氧气",
        tags=["生物"],
        source_quote="光能转化为化学能",
        confidence=Confidence.HIGH,
    )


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
def generator() -> FakeGenerator:
    return FakeGenerator()


@pytest.fixture
def workflow(database: Database, generator: FakeGenerator) -> StudyWorkflowService:
    return StudyWorkflowService(database=database, generator=generator, now=lambda: NOW)


def _user(database: Database, external_id: str = "ou_1") -> str:
    with database.session() as session:
        user = User(channel="feishu", external_id=external_id, chat_id="oc_1")
        session.add(user)
        session.commit()
        return user.id


def _add_source(
    database: Database,
    *,
    user_id: str,
    message_id: str | None,
    text: str = SOURCE_TEXT,
    status: SourceStatus = SourceStatus.PENDING,
) -> str:
    with database.session() as session:
        source = Source(
            user_id=user_id,
            external_message_id=message_id,
            content=text,
            status=status,
        )
        session.add(source)
        session.commit()
        return source.id


def _add_card(
    database: Database,
    *,
    user_id: str,
    source_id: str,
    front: str = "问题",
    status: CardStatus = CardStatus.DRAFT,
) -> str:
    with database.session() as session:
        card = Card(
            user_id=user_id,
            source_id=source_id,
            front=front,
            back="答案",
            status=status,
        )
        session.add(card)
        session.commit()
        return card.id


def _sources(database: Database, user_id: str | None = None) -> list[Source]:
    with database.session() as session:
        statement = select(Source).order_by(Source.created_at.asc(), Source.id.asc())
        if user_id is not None:
            statement = statement.where(Source.user_id == user_id)
        return list(session.scalars(statement))


def _cards(database: Database, user_id: str | None = None) -> list[Card]:
    with database.session() as session:
        statement = select(Card).order_by(Card.created_at.asc(), Card.id.asc())
        if user_id is not None:
            statement = statement.where(Card.user_id == user_id)
        return list(session.scalars(statement))


def _source_count(database: Database) -> int:
    with database.session() as session:
        return session.scalar(select(func.count()).select_from(Source)) or 0


async def _send(
    workflow: StudyWorkflowService,
    user_id: str,
    *,
    message_id: str = "om_1",
    text: str = SOURCE_TEXT,
) -> OutgoingText | OutgoingCard:
    return await workflow.handle_message(user_id, "oc_1", message_id, text)


def _card_texts(content: OutgoingCard) -> str:
    elements = content.card["elements"]
    return "\n".join(element["text"]["content"] for element in elements)


def _short_id(card_id: str) -> str:
    return card_id.replace("-", "").lower()[:12]


@pytest.mark.asyncio
async def test_plain_content_generates_draft_cards(
    workflow: StudyWorkflowService,
    generator: FakeGenerator,
    database: Database,
) -> None:
    user_id = _user(database)
    generator.cards = [_draft("第一张"), _draft("第二张")]

    content = await _send(workflow, user_id)

    assert isinstance(content, OutgoingCard)
    assert generator.requests == [
        GenerateCardsRequest(source_text=SOURCE_TEXT, max_cards=10)
    ]
    sources = _sources(database)
    assert len(sources) == 1
    assert sources[0].status is SourceStatus.DRAFTED
    assert sources[0].external_message_id == "om_1"
    assert sources[0].content == SOURCE_TEXT

    cards = _cards(database)
    assert {card.front for card in cards} == {"第一张", "第二张"}
    assert all(card.status is CardStatus.DRAFT for card in cards)
    assert all(card.due_at is None and card.fsrs is None for card in cards)
    assert all(card.source_quote == "光能转化为化学能" for card in cards)
    assert all(card.confidence is Confidence.HIGH for card in cards)
    assert "共 2 张卡片。" in _card_texts(content)
    assert "第一张" in _card_texts(content)
    assert "有机物和氧气" not in _card_texts(content)


@pytest.mark.asyncio
async def test_empty_content_is_rejected(
    workflow: StudyWorkflowService,
    generator: FakeGenerator,
    database: Database,
) -> None:
    user_id = _user(database)

    content = await _send(workflow, user_id, text="   \n  ")

    assert content == OutgoingText(text=EMPTY_CONTENT_TEXT)
    assert generator.requests == []
    assert _source_count(database) == 0


@pytest.mark.asyncio
async def test_content_over_limit_is_rejected(
    workflow: StudyWorkflowService,
    generator: FakeGenerator,
    database: Database,
) -> None:
    user_id = _user(database)

    content = await _send(workflow, user_id, text="学" * 20001)

    assert content == OutgoingText(text=CONTENT_TOO_LONG_TEXT)
    assert generator.requests == []
    assert _source_count(database) == 0


@pytest.mark.asyncio
async def test_generation_failure_marks_source_failed_and_retry_succeeds(
    workflow: StudyWorkflowService,
    generator: FakeGenerator,
    database: Database,
) -> None:
    user_id = _user(database)
    generator.error = RuntimeError("PRIVATE-PROVIDER-RESPONSE")

    failed = await _send(workflow, user_id)

    assert failed == OutgoingText(text=GENERATION_FAILED_TEXT)
    sources = _sources(database)
    assert len(sources) == 1
    assert sources[0].status is SourceStatus.FAILED
    assert _cards(database) == []
    source_id = sources[0].id

    generator.error = None
    retried = await _send(workflow, user_id)

    assert isinstance(retried, OutgoingCard)
    sources = _sources(database)
    assert len(sources) == 1
    assert sources[0].id == source_id
    assert sources[0].status is SourceStatus.DRAFTED
    assert len(generator.requests) == 2
    assert len(_cards(database)) == 1


@pytest.mark.asyncio
async def test_generation_failure_log_has_no_content_or_provider_detail(
    workflow: StudyWorkflowService,
    generator: FakeGenerator,
    database: Database,
    caplog: pytest.LogCaptureFixture,
) -> None:
    user_id = _user(database)
    generator.error = RuntimeError("PRIVATE-PROVIDER-RESPONSE")

    with caplog.at_level(logging.WARNING, logger="app.services.study_workflow"):
        await _send(workflow, user_id)

    assert "RuntimeError" in caplog.text
    assert SOURCE_TEXT not in caplog.text
    assert "PRIVATE-PROVIDER-RESPONSE" not in caplog.text


@pytest.mark.asyncio
async def test_duplicate_message_with_drafts_returns_existing_summary(
    workflow: StudyWorkflowService,
    generator: FakeGenerator,
    database: Database,
) -> None:
    user_id = _user(database)

    first = await _send(workflow, user_id)
    second = await _send(workflow, user_id)

    assert isinstance(first, OutgoingCard)
    assert isinstance(second, OutgoingCard)
    assert len(generator.requests) == 1
    assert _source_count(database) == 1
    assert len(_cards(database)) == 1
    assert _card_texts(second) == _card_texts(first)


@pytest.mark.asyncio
async def test_duplicate_message_after_accept_returns_fixed_notice(
    workflow: StudyWorkflowService,
    generator: FakeGenerator,
    database: Database,
) -> None:
    user_id = _user(database)
    await _send(workflow, user_id)
    await _send(workflow, user_id, text="/accept")

    content = await _send(workflow, user_id)

    assert content == OutgoingText(text=ALREADY_ACCEPTED_TEXT)
    assert len(generator.requests) == 1


@pytest.mark.asyncio
async def test_duplicate_message_after_discard_returns_fixed_notice(
    workflow: StudyWorkflowService,
    generator: FakeGenerator,
    database: Database,
) -> None:
    user_id = _user(database)
    await _send(workflow, user_id)
    await _send(workflow, user_id, text="/discard")

    content = await _send(workflow, user_id)

    assert content == OutgoingText(text=ALREADY_DISCARDED_TEXT)
    assert len(generator.requests) == 1


@pytest.mark.asyncio
async def test_pending_message_continues_generation_without_new_source(
    workflow: StudyWorkflowService,
    generator: FakeGenerator,
    database: Database,
) -> None:
    user_id = _user(database)
    source_id = _add_source(database, user_id=user_id, message_id="om_1")

    content = await _send(workflow, user_id)

    assert isinstance(content, OutgoingCard)
    sources = _sources(database)
    assert len(sources) == 1
    assert sources[0].id == source_id
    assert sources[0].status is SourceStatus.DRAFTED
    assert len(generator.requests) == 1


@pytest.mark.asyncio
async def test_second_content_while_draft_pending_is_rejected(
    workflow: StudyWorkflowService,
    generator: FakeGenerator,
    database: Database,
) -> None:
    user_id = _user(database)
    await _send(workflow, user_id)

    conflict = await _send(workflow, user_id, message_id="om_2", text="另一段学习内容")

    assert conflict == OutgoingText(text=PENDING_DRAFT_CONFLICT_TEXT)
    assert len(generator.requests) == 1
    assert _source_count(database) == 1
    assert len(_cards(database)) == 1


@pytest.mark.asyncio
async def test_failed_message_retry_conflicts_with_another_drafted_source(
    workflow: StudyWorkflowService,
    generator: FakeGenerator,
    database: Database,
) -> None:
    user_id = _user(database)
    generator.error = RuntimeError("first generation failed")
    failed = await _send(workflow, user_id, message_id="om_a", text="第一段内容")
    assert failed == OutgoingText(text=GENERATION_FAILED_TEXT)

    generator.error = None
    drafted = await _send(workflow, user_id, message_id="om_b", text=SOURCE_TEXT)
    assert isinstance(drafted, OutgoingCard)
    request_count = len(generator.requests)

    retried = await _send(workflow, user_id, message_id="om_a", text="第一段内容")

    assert retried == OutgoingText(text=PENDING_DRAFT_CONFLICT_TEXT)
    assert len(generator.requests) == request_count
    sources = _sources(database, user_id)
    assert len(sources) == 2
    first = next(source for source in sources if source.external_message_id == "om_a")
    second = next(source for source in sources if source.external_message_id == "om_b")
    assert first.status is SourceStatus.FAILED
    assert second.status is SourceStatus.DRAFTED


@pytest.mark.asyncio
async def test_new_content_is_allowed_after_accept(
    workflow: StudyWorkflowService,
    generator: FakeGenerator,
    database: Database,
) -> None:
    user_id = _user(database)
    await _send(workflow, user_id)
    await _send(workflow, user_id, text="/accept")
    generator.cards = [
        CardDraft(front="新卡片", back="新答案", confidence=Confidence.MEDIUM)
    ]

    content = await _send(workflow, user_id, message_id="om_2", text="新的学习内容")

    assert isinstance(content, OutgoingCard)
    assert len(generator.requests) == 2
    assert _source_count(database) == 2


@pytest.mark.asyncio
async def test_writes_source_quote_and_null_confidence(
    workflow: StudyWorkflowService,
    generator: FakeGenerator,
    database: Database,
) -> None:
    user_id = _user(database)
    generator.cards = [
        CardDraft(front="问题", back="答案", confidence=Confidence.LOW)
    ]

    await _send(workflow, user_id)

    cards = _cards(database)
    assert cards[0].source_quote is None
    assert cards[0].confidence is Confidence.LOW
    assert cards[0].tags == []


@pytest.mark.asyncio
async def test_pending_without_draft_returns_fixed_text(
    workflow: StudyWorkflowService,
    database: Database,
) -> None:
    user_id = _user(database)

    content = await _send(workflow, user_id, text="/pending")

    assert content == OutgoingText(text=NO_PENDING_TEXT)


@pytest.mark.asyncio
async def test_pending_shows_at_most_five_fronts_without_answers(
    workflow: StudyWorkflowService,
    generator: FakeGenerator,
    database: Database,
) -> None:
    user_id = _user(database)
    generator.cards = [_draft(f"问题 {index}") for index in range(7)]

    await _send(workflow, user_id)
    content = await _send(workflow, user_id, text="/pending")

    assert isinstance(content, OutgoingCard)
    text = _card_texts(content)
    assert "共 7 张卡片。" in text
    numbered = [
        line for line in text.splitlines() if line.split(". ", 1)[0].isdigit()
    ]
    assert len(numbered) == 5
    assert all(
        line.split(". ", 1)[1] in {f"问题 {index}" for index in range(7)}
        for line in numbered
    )
    assert "有机物和氧气" not in text
    assert SOURCE_TEXT not in text


@pytest.mark.asyncio
async def test_accept_activates_all_drafts_and_marks_source_accepted(
    workflow: StudyWorkflowService,
    generator: FakeGenerator,
    database: Database,
) -> None:
    user_id = _user(database)
    generator.cards = [_draft("第一张"), _draft("第二张")]
    await _send(workflow, user_id)

    content = await _send(workflow, user_id, text="/accept")

    assert isinstance(content, OutgoingText)
    assert "已激活 2 张卡片" in content.text
    assert "/review" in content.text
    sources = _sources(database)
    assert sources[0].status is SourceStatus.ACCEPTED
    cards = _cards(database)
    assert all(card.status is CardStatus.ACTIVE for card in cards)
    assert all(card.fsrs is not None for card in cards)
    assert all(card.due_at == NOW for card in cards)


@pytest.mark.asyncio
async def test_accept_commit_failure_rolls_back_cards_and_source(
    workflow: StudyWorkflowService,
    generator: FakeGenerator,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = _user(database)
    generator.cards = [_draft("第一张"), _draft("第二张")]
    await _send(workflow, user_id)

    def failing_commit(session: Session) -> None:
        raise RuntimeError("forced accept commit failure")

    monkeypatch.setattr(Session, "commit", failing_commit)

    content = await _send(workflow, user_id, text="/accept")

    assert content == OutgoingText(text="草稿激活失败，请稍后重试。")
    sources = _sources(database, user_id)
    assert sources[0].status is SourceStatus.DRAFTED
    cards = _cards(database, user_id)
    assert all(card.status is CardStatus.DRAFT for card in cards)
    assert all(card.fsrs is None for card in cards)
    assert all(card.due_at is None for card in cards)


@pytest.mark.asyncio
async def test_accept_commits_active_cards_and_source_together(
    workflow: StudyWorkflowService,
    generator: FakeGenerator,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = _user(database)
    generator.cards = [_draft("第一张"), _draft("第二张")]
    await _send(workflow, user_id)
    commit_calls: list[bool] = []
    original_commit = Session.commit

    def recording_commit(session: Session) -> None:
        commit_calls.append(True)
        original_commit(session)

    monkeypatch.setattr(Session, "commit", recording_commit)

    content = await _send(workflow, user_id, text="/accept")

    assert isinstance(content, OutgoingText)
    assert "已激活 2 张卡片" in content.text
    assert commit_calls == [True]
    assert _sources(database, user_id)[0].status is SourceStatus.ACCEPTED
    assert all(
        card.status is CardStatus.ACTIVE for card in _cards(database, user_id)
    )


@pytest.mark.asyncio
async def test_accept_rejects_source_with_only_deleted_cards(
    workflow: StudyWorkflowService,
    database: Database,
) -> None:
    user_id = _user(database)
    source_id = _add_source(
        database,
        user_id=user_id,
        message_id="om_deleted",
        status=SourceStatus.DRAFTED,
    )
    _add_card(
        database,
        user_id=user_id,
        source_id=source_id,
        status=CardStatus.DELETED,
    )

    content = await _send(workflow, user_id, text="/accept")

    assert content == OutgoingText(text=NO_ACCEPTABLE_DRAFT_TEXT)
    assert _sources(database, user_id)[0].status is SourceStatus.DRAFTED


@pytest.mark.asyncio
async def test_accept_is_idempotent(
    workflow: StudyWorkflowService,
    generator: FakeGenerator,
    database: Database,
) -> None:
    user_id = _user(database)
    await _send(workflow, user_id)
    await _send(workflow, user_id, text="/accept")
    due_at = _cards(database)[0].due_at

    second = await _send(workflow, user_id, text="/accept")

    assert second == OutgoingText(text=NO_ACCEPTABLE_DRAFT_TEXT)
    assert _cards(database)[0].due_at == due_at
    assert _sources(database)[0].status is SourceStatus.ACCEPTED


@pytest.mark.asyncio
async def test_accept_activates_only_remaining_drafts(
    workflow: StudyWorkflowService,
    generator: FakeGenerator,
    database: Database,
) -> None:
    user_id = _user(database)
    generator.cards = [_draft("第一张"), _draft("第二张")]
    await _send(workflow, user_id)
    cards = _cards(database)
    source_id = cards[0].source_id
    active_card_id = cards[0].id
    review_service = ReviewService()
    with database.session() as session:
        review_service.activate_card(session, card_id=active_card_id, user_id=user_id)
    active_due_at = next(
        card for card in _cards(database) if card.id == active_card_id
    ).due_at

    content = await _send(workflow, user_id, text="/accept")

    assert isinstance(content, OutgoingText)
    assert "已激活 1 张卡片" in content.text
    stored = _cards(database)
    assert all(card.status is CardStatus.ACTIVE for card in stored)
    active_card = next(card for card in stored if card.id == active_card_id)
    assert active_card.due_at == active_due_at
    assert len(stored) == 2
    assert _sources(database, user_id)[0].id == source_id
    assert _sources(database, user_id)[0].status is SourceStatus.ACCEPTED


@pytest.mark.asyncio
async def test_accept_without_draft_returns_fixed_text(
    workflow: StudyWorkflowService,
    database: Database,
) -> None:
    user_id = _user(database)

    content = await _send(workflow, user_id, text="/accept")

    assert content == OutgoingText(text=NO_ACCEPTABLE_DRAFT_TEXT)


@pytest.mark.asyncio
async def test_discard_deletes_drafts_and_marks_source_discarded(
    workflow: StudyWorkflowService,
    generator: FakeGenerator,
    database: Database,
) -> None:
    user_id = _user(database)
    generator.cards = [_draft("第一张"), _draft("第二张")]
    await _send(workflow, user_id)

    content = await _send(workflow, user_id, text="/discard")

    assert content == OutgoingText(text=DISCARDED_TEXT)
    sources = _sources(database)
    assert sources[0].status is SourceStatus.DISCARDED
    cards = _cards(database)
    assert all(card.status is CardStatus.DELETED for card in cards)
    assert all(card.fsrs is None for card in cards)
    assert all(card.due_at is None for card in cards)


@pytest.mark.asyncio
async def test_discard_rejects_source_with_active_cards(
    workflow: StudyWorkflowService,
    generator: FakeGenerator,
    database: Database,
) -> None:
    user_id = _user(database)
    generator.cards = [_draft("第一张"), _draft("第二张")]
    await _send(workflow, user_id)
    cards = _cards(database, user_id)
    active_card_id = cards[0].id
    review_service = ReviewService()
    with database.session() as session:
        review_service.activate_card(session, card_id=active_card_id, user_id=user_id)

    content = await _send(workflow, user_id, text="/discard")

    assert content == OutgoingText(text=DISCARD_ACTIVE_CARDS_TEXT)
    stored_source = _sources(database, user_id)[0]
    assert stored_source.status is SourceStatus.DRAFTED
    stored_cards = _cards(database, user_id)
    active_card = next(card for card in stored_cards if card.id == active_card_id)
    draft_card = next(card for card in stored_cards if card.id != active_card_id)
    assert active_card.status is CardStatus.ACTIVE
    assert active_card.fsrs is not None
    assert active_card.due_at is not None
    assert draft_card.status is CardStatus.DRAFT


@pytest.mark.asyncio
async def test_discard_is_idempotent(
    workflow: StudyWorkflowService,
    generator: FakeGenerator,
    database: Database,
) -> None:
    user_id = _user(database)
    await _send(workflow, user_id)
    await _send(workflow, user_id, text="/discard")

    second = await _send(workflow, user_id, text="/discard")

    assert second == OutgoingText(text=NO_DRAFT_TO_DISCARD_TEXT)
    assert _sources(database)[0].status is SourceStatus.DISCARDED
    assert _cards(database)[0].status is CardStatus.DELETED


@pytest.mark.asyncio
async def test_unknown_command_does_not_echo_input(
    workflow: StudyWorkflowService,
    database: Database,
) -> None:
    user_id = _user(database)

    content = await _send(workflow, user_id, text="/secret-command")

    assert content == OutgoingText(text=UNKNOWN_COMMAND_TEXT)
    assert "secret-command" not in content.text


@pytest.mark.asyncio
async def test_ping_and_help_commands(
    workflow: StudyWorkflowService,
    database: Database,
) -> None:
    user_id = _user(database)

    ping = await _send(workflow, user_id, text="  /PING  ")
    help_content = await _send(workflow, user_id, text="\\help")

    assert ping == OutgoingText(text=PONG_TEXT)
    assert isinstance(help_content, OutgoingCard)
    assert help_content.card["header"]["title"]["content"] == HELP_CARD_TITLE


@pytest.mark.asyncio
async def test_user_isolation_for_content_and_commands(
    workflow: StudyWorkflowService,
    generator: FakeGenerator,
    database: Database,
) -> None:
    first_user = _user(database, "ou_first")
    second_user = _user(database, "ou_second")
    await _send(workflow, first_user)
    first_cards = _cards(database, first_user)
    assert len(first_cards) == 1

    pending = await _send(workflow, second_user, text="/pending")
    accepted = await _send(workflow, second_user, text="/accept")
    discarded = await _send(workflow, second_user, text="/discard")

    assert pending == OutgoingText(text=NO_PENDING_TEXT)
    assert accepted == OutgoingText(text=NO_ACCEPTABLE_DRAFT_TEXT)
    assert discarded == OutgoingText(text=NO_DRAFT_TO_DISCARD_TEXT)
    assert _cards(database, first_user)[0].status is CardStatus.DRAFT
    assert _sources(database, first_user)[0].status is SourceStatus.DRAFTED
    assert _sources(database, second_user) == []


@pytest.mark.asyncio
async def test_same_message_id_for_different_users_creates_separate_sources(
    workflow: StudyWorkflowService,
    generator: FakeGenerator,
    database: Database,
) -> None:
    first_user = _user(database, "ou_first")
    second_user = _user(database, "ou_second")
    await _send(workflow, first_user, message_id="om_shared")
    await _send(workflow, second_user, message_id="om_shared", text="另一份内容")

    assert _source_count(database) == 2
    assert len(generator.requests) == 2


def test_card_draft_confidence_values() -> None:
    assert Confidence.HIGH.value == "high"
    assert Confidence.MEDIUM.value == "medium"
    assert Confidence.LOW.value == "low"


def _activate_card(
    database: Database,
    *,
    user_id: str,
    front: str = "问题",
    back: str = "答案",
    activated_at: datetime = NOW - timedelta(hours=1),
    card_id: str | None = None,
) -> str:
    with database.session() as session:
        source = Source(
            user_id=user_id,
            content="来源",
            status=SourceStatus.ACCEPTED,
        )
        session.add(source)
        session.flush()
        card = Card(
            id=card_id or str(uuid4()),
            user_id=user_id,
            source_id=source.id,
            front=front,
            back=back,
        )
        session.add(card)
        session.flush()
        card_id = card.id
        ReviewService().activate_card(
            session,
            card_id=card_id,
            user_id=user_id,
            now=activated_at,
        )
        return card_id


@pytest.mark.asyncio
async def test_review_with_no_due_returns_fixed_text(
    workflow: StudyWorkflowService,
    database: Database,
) -> None:
    user_id = _user(database)

    content = await _send(workflow, user_id, text="/review")

    assert content == OutgoingText(text=NO_DUE_REVIEW_TEXT)


@pytest.mark.asyncio
async def test_review_returns_question_with_progress(
    workflow: StudyWorkflowService,
    database: Database,
) -> None:
    user_id = _user(database)
    _activate_card(database, user_id=user_id, front="光合作用是什么？")

    content = await _send(workflow, user_id, text="/review")

    assert isinstance(content, OutgoingText)
    assert "光合作用是什么？" in content.text
    assert "进度：已复习 0 张，剩余到期 1 张。" in content.text
    assert "发送 /answer 查看答案" in content.text


@pytest.mark.asyncio
async def test_answer_returns_back_with_rating_hint(
    workflow: StudyWorkflowService,
    database: Database,
) -> None:
    user_id = _user(database)
    _activate_card(database, user_id=user_id, front="问题", back="答案")
    await _send(workflow, user_id, text="/review")

    content = await _send(workflow, user_id, text="/answer")

    assert isinstance(content, OutgoingText)
    assert "问题" in content.text
    assert "答案：答案" in content.text
    assert "发送 /1 到 /4 进行评分" in content.text


@pytest.mark.asyncio
async def test_answer_without_session_returns_fixed_text(
    workflow: StudyWorkflowService,
    database: Database,
) -> None:
    user_id = _user(database)

    content = await _send(workflow, user_id, text="/answer")

    assert content == OutgoingText(text=NO_ACTIVE_REVIEW_TEXT)


@pytest.mark.asyncio
async def test_answer_wrong_step_returns_fixed_text(
    workflow: StudyWorkflowService,
    database: Database,
) -> None:
    user_id = _user(database)
    _activate_card(database, user_id=user_id)
    await _send(workflow, user_id, text="/review")
    await _send(workflow, user_id, text="/answer")

    content = await _send(workflow, user_id, text="/answer")

    assert content == OutgoingText(text=ANSWER_WRONG_STEP_TEXT)


@pytest.mark.asyncio
async def test_rate_advances_to_next_card(
    workflow: StudyWorkflowService,
    database: Database,
) -> None:
    user_id = _user(database)
    _activate_card(
        database,
        user_id=user_id,
        front="第一张",
        activated_at=NOW - timedelta(hours=2),
    )
    _activate_card(
        database,
        user_id=user_id,
        front="第二张",
        activated_at=NOW - timedelta(hours=1),
    )
    await _send(workflow, user_id, text="/review")
    await _send(workflow, user_id, text="/answer")

    content = await _send(workflow, user_id, text="/3")

    assert isinstance(content, OutgoingText)
    assert "第二张" in content.text
    assert "进度：已复习 1 张，剩余到期 1 张。" in content.text


@pytest.mark.asyncio
async def test_rate_completes_session(
    workflow: StudyWorkflowService,
    database: Database,
) -> None:
    user_id = _user(database)
    _activate_card(database, user_id=user_id)
    await _send(workflow, user_id, text="/review")
    await _send(workflow, user_id, text="/answer")

    content = await _send(workflow, user_id, text="/3")

    expected = REVIEW_COMPLETED_TEXT.format(reviewed=1, remaining=0)
    assert content == OutgoingText(text=expected)


@pytest.mark.asyncio
async def test_rate_shortcuts_one_to_four(
    workflow: StudyWorkflowService,
    database: Database,
) -> None:
    for rating in (1, 2, 3, 4):
        user_id = _user(database, external_id=f"ou_{rating}")
        _activate_card(database, user_id=user_id)
        await _send(workflow, user_id, text="/review")
        await _send(workflow, user_id, text="/answer")

        content = await _send(workflow, user_id, text=f"/{rating}")

        expected = REVIEW_COMPLETED_TEXT.format(reviewed=1, remaining=0)
        assert content == OutgoingText(text=expected)


@pytest.mark.asyncio
async def test_rate_usage_without_argument(
    workflow: StudyWorkflowService,
    database: Database,
) -> None:
    user_id = _user(database)

    content = await _send(workflow, user_id, text="/rate")

    assert content == OutgoingText(text=RATE_USAGE_TEXT)


@pytest.mark.asyncio
async def test_rate_invalid_argument(
    workflow: StudyWorkflowService,
    database: Database,
) -> None:
    user_id = _user(database)

    content = await _send(workflow, user_id, text="/rate 5")

    assert content == OutgoingText(text=RATE_USAGE_TEXT)


@pytest.mark.asyncio
async def test_rate_wrong_step_returns_fixed_text(
    workflow: StudyWorkflowService,
    database: Database,
) -> None:
    user_id = _user(database)
    _activate_card(database, user_id=user_id)
    await _send(workflow, user_id, text="/review")

    content = await _send(workflow, user_id, text="/3")

    assert content == OutgoingText(text=RATE_WRONG_STEP_TEXT)


@pytest.mark.asyncio
async def test_repeated_rate_does_not_add_log(
    workflow: StudyWorkflowService,
    database: Database,
) -> None:
    user_id = _user(database)
    _activate_card(database, user_id=user_id)
    await _send(workflow, user_id, text="/review")
    await _send(workflow, user_id, text="/answer")
    await _send(workflow, user_id, text="/3")

    content = await _send(workflow, user_id, text="/3")

    assert content == OutgoingText(text=NO_ACTIVE_REVIEW_TEXT)
    with database.session() as session:
        from app.db.models import ReviewLog
        assert session.scalar(select(func.count()).select_from(ReviewLog)) == 1


@pytest.mark.asyncio
async def test_stop_abandons_session(
    workflow: StudyWorkflowService,
    database: Database,
) -> None:
    user_id = _user(database)
    _activate_card(database, user_id=user_id)
    await _send(workflow, user_id, text="/review")

    content = await _send(workflow, user_id, text="/stop")

    expected = REVIEW_STOPPED_TEXT.format(reviewed=0, remaining=1)
    assert content == OutgoingText(text=expected)


@pytest.mark.asyncio
async def test_stop_without_session_returns_fixed_text(
    workflow: StudyWorkflowService,
    database: Database,
) -> None:
    user_id = _user(database)

    content = await _send(workflow, user_id, text="/stop")

    assert content == OutgoingText(text=NO_ACTIVE_REVIEW_TEXT)


@pytest.mark.asyncio
async def test_stop_is_idempotent(
    workflow: StudyWorkflowService,
    database: Database,
) -> None:
    user_id = _user(database)
    _activate_card(database, user_id=user_id)
    await _send(workflow, user_id, text="/review")
    await _send(workflow, user_id, text="/stop")

    content = await _send(workflow, user_id, text="/stop")

    assert content == OutgoingText(text=NO_ACTIVE_REVIEW_TEXT)


@pytest.mark.asyncio
async def test_review_resumes_awaiting_review_session(
    workflow: StudyWorkflowService,
    database: Database,
) -> None:
    user_id = _user(database)
    _activate_card(database, user_id=user_id, front="问题")
    first = await _send(workflow, user_id, text="/review")

    second = await _send(workflow, user_id, text="/review")

    assert first == second


@pytest.mark.asyncio
async def test_review_resumes_awaiting_rating_session(
    workflow: StudyWorkflowService,
    database: Database,
) -> None:
    user_id = _user(database)
    _activate_card(database, user_id=user_id, front="问题", back="答案")
    await _send(workflow, user_id, text="/review")
    await _send(workflow, user_id, text="/answer")

    content = await _send(workflow, user_id, text="/review")

    assert isinstance(content, OutgoingText)
    assert "答案：答案" in content.text
    assert "发送 /1 到 /4 进行评分" in content.text


@pytest.mark.asyncio
async def test_retry_with_no_source(
    workflow: StudyWorkflowService,
    database: Database,
) -> None:
    user_id = _user(database)

    content = await _send(workflow, user_id, text="/retry")

    assert content == OutgoingText(text=NO_RETRY_TEXT)


@pytest.mark.asyncio
async def test_retry_retries_failed_source(
    workflow: StudyWorkflowService,
    generator: FakeGenerator,
    database: Database,
) -> None:
    user_id = _user(database)
    generator.error = RuntimeError("first failed")
    await _send(workflow, user_id)
    generator.error = None
    generator.cards = [_draft("重试卡片")]

    content = await _send(workflow, user_id, text="/retry")

    assert isinstance(content, OutgoingCard)
    sources = _sources(database)
    assert len(sources) == 1
    assert sources[0].status is SourceStatus.DRAFTED


@pytest.mark.asyncio
async def test_retry_retries_pending_source(
    workflow: StudyWorkflowService,
    generator: FakeGenerator,
    database: Database,
) -> None:
    user_id = _user(database)
    source_id = _add_source(database, user_id=user_id, message_id="om_pending")

    content = await _send(workflow, user_id, text="/retry")

    assert isinstance(content, OutgoingCard)
    with database.session() as session:
        source = session.get(Source, source_id)
        assert source.status is SourceStatus.DRAFTED


@pytest.mark.asyncio
async def test_discard_pending_source(
    workflow: StudyWorkflowService,
    database: Database,
) -> None:
    user_id = _user(database)
    source_id = _add_source(database, user_id=user_id, message_id="om_pending")

    content = await _send(workflow, user_id, text="/discard")

    assert content == OutgoingText(text=DISCARDED_TEXT)
    with database.session() as session:
        source = session.get(Source, source_id)
        assert source.status is SourceStatus.DISCARDED


@pytest.mark.asyncio
async def test_discard_is_idempotent_for_pending(
    workflow: StudyWorkflowService,
    database: Database,
) -> None:
    user_id = _user(database)
    _add_source(database, user_id=user_id, message_id="om_pending")
    await _send(workflow, user_id, text="/discard")

    content = await _send(workflow, user_id, text="/discard")

    assert content == OutgoingText(text=NO_DRAFT_TO_DISCARD_TEXT)


@pytest.mark.asyncio
async def test_help_card_includes_review_commands(
    workflow: StudyWorkflowService,
    database: Database,
) -> None:
    user_id = _user(database)

    content = await _send(workflow, user_id, text="/help")

    assert isinstance(content, OutgoingCard)
    text = _card_texts(content)
    assert "/review" in text
    assert "/answer" in text
    assert "/rate 1-4" in text
    assert "/stop" in text
    assert "/retry" in text
    assert "/cards" in text
    assert "/delete <编号>" in text
    assert "/delete <编号> confirm" in text


@pytest.mark.asyncio
async def test_cards_lists_only_active_cards_without_answers(
    workflow: StudyWorkflowService,
    database: Database,
) -> None:
    user_id = _user(database)
    first_id = _activate_card(
        database,
        user_id=user_id,
        front="什么是 FSRS？",
        back="SECRET-BACK-ONE",
    )
    second_id = _activate_card(
        database,
        user_id=user_id,
        front="主动回忆是什么？",
        back="SECRET-BACK-TWO",
    )
    source_id = _add_source(
        database,
        user_id=user_id,
        message_id=None,
        status=SourceStatus.ACCEPTED,
    )
    draft_id = _add_card(
        database,
        user_id=user_id,
        source_id=source_id,
        front="草稿问题",
    )

    content = await _send(workflow, user_id, text="/cards")

    assert isinstance(content, OutgoingText)
    assert "第 1/1 页，共 2 张 active 卡片" in content.text
    assert _short_id(first_id) in content.text
    assert _short_id(second_id) in content.text
    assert "什么是 FSRS？" in content.text
    assert "主动回忆是什么？" in content.text
    assert _short_id(draft_id) not in content.text
    assert "草稿问题" not in content.text
    assert "SECRET-BACK-ONE" not in content.text
    assert "SECRET-BACK-TWO" not in content.text
    assert "/delete" in content.text


@pytest.mark.asyncio
async def test_cards_paginates_fixed_ten_per_page(
    workflow: StudyWorkflowService,
    database: Database,
) -> None:
    user_id = _user(database)
    card_ids = [
        _activate_card(
            database,
            user_id=user_id,
            front=f"问题 {index}",
            activated_at=NOW - timedelta(minutes=12 - index),
        )
        for index in range(12)
    ]

    first = await _send(workflow, user_id, text="/cards")
    second = await _send(workflow, user_id, text="/cards 2")

    assert isinstance(first, OutgoingText)
    assert isinstance(second, OutgoingText)
    assert "第 1/2 页，共 12 张 active 卡片" in first.text
    assert "第 2/2 页，共 12 张 active 卡片" in second.text
    assert _short_id(card_ids[10]) in second.text
    assert _short_id(card_ids[11]) in second.text
    assert _short_id(card_ids[0]) not in second.text


@pytest.mark.asyncio
async def test_cards_returns_fixed_text_for_empty_and_invalid_pages(
    workflow: StudyWorkflowService,
    database: Database,
) -> None:
    empty_user = _user(database, external_id="ou_empty")
    user_id = _user(database)
    _activate_card(database, user_id=user_id)

    assert (
        await _send(workflow, empty_user, text="/cards")
    ) == OutgoingText(text=NO_ACTIVE_CARD_TEXT)
    assert (
        await _send(workflow, user_id, text="/cards 0")
    ) == OutgoingText(text=CARDS_USAGE_TEXT)
    assert (
        await _send(workflow, user_id, text="/cards 101")
    ) == OutgoingText(text=CARDS_USAGE_TEXT)
    assert (
        await _send(workflow, user_id, text="/cards abc")
    ) == OutgoingText(text=CARDS_USAGE_TEXT)
    assert (
        await _send(workflow, user_id, text="/cards 2")
    ) == OutgoingText(text=CARDS_USAGE_TEXT)


@pytest.mark.asyncio
async def test_delete_preview_does_not_modify_database(
    workflow: StudyWorkflowService,
    database: Database,
) -> None:
    user_id = _user(database)
    card_id = _activate_card(
        database,
        user_id=user_id,
        front="什么是 FSRS？",
        back="SECRET-BACK",
    )

    content = await _send(workflow, user_id, text=f"/delete {_short_id(card_id)}")

    assert isinstance(content, OutgoingText)
    assert "即将删除卡片" in content.text
    assert _short_id(card_id) in content.text
    assert "问题：什么是 FSRS？" in content.text
    assert "confirm 确认删除" in content.text
    assert "SECRET-BACK" not in content.text
    assert len(_cards(database, user_id)) == 1


@pytest.mark.asyncio
async def test_delete_confirm_removes_card_and_keeps_source(
    workflow: StudyWorkflowService,
    database: Database,
) -> None:
    user_id = _user(database)
    card_id = _activate_card(
        database,
        user_id=user_id,
        front="要删除的卡片",
    )
    source_count = _source_count(database)

    content = await _send(
        workflow,
        user_id,
        text=f"/delete {_short_id(card_id)} confirm",
    )

    assert content == OutgoingText(text=CARD_DELETED_TEXT)
    cards = _cards(database, user_id)
    assert len(cards) == 1
    assert cards[0].status is CardStatus.DELETED
    assert cards[0].front == ""
    assert cards[0].back == ""
    assert _source_count(database) == source_count
    assert (
        await _send(workflow, user_id, text="/cards")
    ) == OutgoingText(text=NO_ACTIVE_CARD_TEXT)
    assert (
        await _send(workflow, user_id, text="/review")
    ) == OutgoingText(text=NO_DUE_REVIEW_TEXT)


@pytest.mark.asyncio
async def test_delete_confirm_is_idempotent_for_retried_event(
    workflow: StudyWorkflowService,
    database: Database,
) -> None:
    user_id = _user(database)
    card_id = _activate_card(database, user_id=user_id, front="幂等删除")
    command = f"/delete {_short_id(card_id)} confirm"

    first = await _send(workflow, user_id, text=command)
    second = await _send(
        workflow,
        user_id,
        message_id="om_retry",
        text=command,
    )

    assert first == OutgoingText(text=CARD_DELETED_TEXT)
    assert second == OutgoingText(text=CARD_DELETED_TEXT)
    cards = _cards(database, user_id)
    assert len(cards) == 1
    assert cards[0].status is CardStatus.DELETED
    assert cards[0].front == ""


@pytest.mark.asyncio
async def test_delete_returns_fixed_usage_and_not_found_texts(
    workflow: StudyWorkflowService,
    database: Database,
) -> None:
    user_id = _user(database)
    card_id = _activate_card(database, user_id=user_id)

    assert (
        await _send(workflow, user_id, text="/delete")
    ) == OutgoingText(text=DELETE_USAGE_TEXT)
    assert (
        await _send(workflow, user_id, text=f"/delete {_short_id(card_id)} maybe")
    ) == OutgoingText(text=DELETE_USAGE_TEXT)
    assert (
        await _send(workflow, user_id, text="/delete zzzzzzzz")
    ) == OutgoingText(text=DELETE_USAGE_TEXT)
    assert (
        await _send(workflow, user_id, text="/delete abcdef12")
    ) == OutgoingText(text=CARD_NOT_FOUND_TEXT)
    assert len(_cards(database, user_id)) == 1


@pytest.mark.asyncio
async def test_delete_rejects_ambiguous_prefix_without_deleting(
    workflow: StudyWorkflowService,
    database: Database,
) -> None:
    user_id = _user(database)
    _activate_card(
        database,
        user_id=user_id,
        card_id="aaaaaaaa-0000-0000-0000-000000000001",
    )
    _activate_card(
        database,
        user_id=user_id,
        card_id="aaaaaaaa-1111-0000-0000-000000000002",
    )

    preview = await _send(workflow, user_id, text="/delete aaaaaaaa")
    confirmed = await _send(workflow, user_id, text="/delete aaaaaaaa confirm")

    assert preview == OutgoingText(text=CARD_REFERENCE_AMBIGUOUS_TEXT)
    assert confirmed == OutgoingText(text=CARD_REFERENCE_AMBIGUOUS_TEXT)
    assert len(_cards(database, user_id)) == 2


@pytest.mark.asyncio
async def test_delete_cannot_cross_user_boundary(
    workflow: StudyWorkflowService,
    database: Database,
) -> None:
    owner_id = _user(database)
    other_id = _user(database, external_id="ou_other")
    card_id = _activate_card(database, user_id=owner_id)
    reference = _short_id(card_id)

    assert (
        await _send(workflow, other_id, text=f"/delete {reference} confirm")
    ) == OutgoingText(text=CARD_NOT_FOUND_TEXT)
    other_cards = await _send(workflow, other_id, text="/cards")

    assert other_cards == OutgoingText(text=NO_ACTIVE_CARD_TEXT)
    assert len(_cards(database, owner_id)) == 1


@pytest.mark.asyncio
async def test_cards_and_delete_support_backslash_and_case(
    workflow: StudyWorkflowService,
    database: Database,
) -> None:
    user_id = _user(database)
    card_id = _activate_card(database, user_id=user_id, front="大小写测试")
    reference = _short_id(card_id)

    listing = await _send(workflow, user_id, text=r"\CARDS 1")
    preview = await _send(workflow, user_id, text=rf"\DELETE {reference.upper()}")
    confirmed = await _send(
        workflow,
        user_id,
        text=rf"\DELETE {reference.upper()} CONFIRM",
    )

    assert isinstance(listing, OutgoingText)
    assert reference in listing.text
    assert isinstance(preview, OutgoingText)
    assert "即将删除卡片" in preview.text
    assert confirmed == OutgoingText(text=CARD_DELETED_TEXT)
    cards = _cards(database, user_id)
    assert len(cards) == 1
    assert cards[0].status is CardStatus.DELETED
    assert cards[0].front == ""


@pytest.mark.asyncio
async def test_delete_commit_failure_rolls_back_and_hides_card_content(
    workflow: StudyWorkflowService,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    user_id = _user(database)
    card_id = _activate_card(
        database,
        user_id=user_id,
        front="SECRET-QUESTION",
        back="SECRET-ANSWER",
    )

    def failing_commit(session: Session) -> None:
        raise RuntimeError("forced delete commit failure")

    monkeypatch.setattr(Session, "commit", failing_commit)

    with caplog.at_level(logging.ERROR, logger="app.services.study_workflow"):
        content = await _send(
            workflow,
            user_id,
            text=f"/delete {_short_id(card_id)} confirm",
        )

    assert content == OutgoingText(text=CARD_DELETE_FAILED_TEXT)
    monkeypatch.undo()
    assert len(_cards(database, user_id)) == 1
    assert "SECRET-QUESTION" not in caplog.text
    assert "SECRET-ANSWER" not in caplog.text
    assert "forced delete commit failure" not in caplog.text


@pytest.mark.asyncio
async def test_delete_confirm_rejects_historical_discarded_draft(
    workflow: StudyWorkflowService,
    database: Database,
    caplog: pytest.LogCaptureFixture,
) -> None:
    user_id = _user(database)
    source_id = _add_source(
        database,
        user_id=user_id,
        message_id=None,
        text="SECRET-SOURCE",
        status=SourceStatus.DRAFTED,
    )
    card_id = _add_card(
        database,
        user_id=user_id,
        source_id=source_id,
        front="SECRET-OLD-QUESTION",
    )
    with database.session() as session:
        card = session.get(Card, card_id)
        assert card is not None
        card.back = "SECRET-OLD-ANSWER"
        card.tags = ["SECRET-OLD-TAG"]
        session.commit()

    discarded = await _send(workflow, user_id, text="/discard")
    assert discarded == OutgoingText(text=DISCARDED_TEXT)

    with caplog.at_level(logging.DEBUG):
        content = await _send(
            workflow,
            user_id,
            text=f"/delete {_short_id(card_id)} confirm",
        )

    assert content == OutgoingText(text=CARD_NOT_FOUND_TEXT)
    draft = next(card for card in _cards(database, user_id) if card.id == card_id)
    assert draft.status is CardStatus.DELETED
    assert draft.front == "SECRET-OLD-QUESTION"
    assert draft.back == "SECRET-OLD-ANSWER"
    assert draft.tags == ["SECRET-OLD-TAG"]
    for secret in (
        "SECRET-OLD-QUESTION",
        "SECRET-OLD-ANSWER",
        "SECRET-OLD-TAG",
        "SECRET-SOURCE",
    ):
        assert secret not in caplog.text
