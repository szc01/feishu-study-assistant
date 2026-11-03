from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterator
from concurrent.futures import Future
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, select

from app.channels.base import (
    IncomingTextMessage,
    OutgoingContent,
    OutgoingText,
)
from app.channels.feishu.handler import FeishuMessageHandler
from app.db.engine import create_engine_from_url
from app.db.models import ProcessedEvent
from app.db.session import Database
from app.domain.types import ProcessedEventStatus
from app.repositories.processed_events import (
    MAX_TOTAL_ATTEMPTS,
    EventClaim,
    claim_event,
    find_recoverable_messages,
    mark_event_completed,
    mark_event_failed,
)

_NOW = datetime(2026, 11, 4, 12, 0, tzinfo=UTC)


class RecordingSender:
    def __init__(self) -> None:
        self.text_replies: list[tuple[str, str]] = []
        self.card_replies: list[tuple[str, dict[str, Any]]] = []

    def reply_text(self, message_id: str, text: str) -> None:
        self.text_replies.append((message_id, text))

    def reply_card(self, message_id: str, card: dict[str, Any]) -> None:
        self.card_replies.append((message_id, card))

    def send_text(self, chat_id: str, text: str) -> None:
        pass

    def send_card(self, chat_id: str, card: dict[str, Any]) -> None:
        pass


class ImmediateExecutor:
    def __init__(self) -> None:
        self.submitted = 0

    def submit(self, coro: Any) -> Future[None]:
        self.submitted += 1
        future: Future[None] = Future()
        try:
            asyncio.run(coro)
        except Exception as exc:
            future.set_exception(exc)
        else:
            future.set_result(None)
        return future

    def close(self) -> None:
        pass


class FailingExecutor:
    def __init__(self) -> None:
        self.submitted = 0

    def submit(self, coro: Any) -> Future[None]:
        self.submitted += 1
        coro.close()
        raise RuntimeError("SECRET-SUBMIT-DETAIL")

    def close(self) -> None:
        pass


class FakeWorkflow:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str, str]] = []
        self.failures: list[Exception] = []
        self.reply: OutgoingContent = OutgoingText(text="recovered-ok")

    async def handle_message(
        self,
        user_id: str,
        chat_id: str,
        message_id: str,
        text: str,
    ) -> OutgoingContent:
        self.calls.append((user_id, chat_id, message_id, text))
        if self.failures:
            raise self.failures.pop(0)
        return self.reply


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
def sender() -> RecordingSender:
    return RecordingSender()


@pytest.fixture
def workflow() -> FakeWorkflow:
    return FakeWorkflow()


@pytest.fixture
def handler(
    database: Database,
    sender: RecordingSender,
    workflow: FakeWorkflow,
) -> FeishuMessageHandler:
    return FeishuMessageHandler(
        database=database,
        sender=sender,
        workflow=workflow,
        executor=ImmediateExecutor(),
    )


def _message(
    *,
    event_id: str = "evt-1",
    message_id: str = "om_1",
    chat_id: str = "oc_1",
    text: str = "崩溃前的学习内容",
) -> IncomingTextMessage:
    return IncomingTextMessage(
        event_id=event_id,
        message_id=message_id,
        chat_id=chat_id,
        chat_type="p2p",
        sender_open_id="ou_1",
        sender_type="user",
        text=text,
    )


def _event(database: Database, event_id: str = "evt-1") -> ProcessedEvent:
    with database.session() as session:
        event = session.scalar(
            select(ProcessedEvent).where(ProcessedEvent.event_id == event_id)
        )
    assert event is not None
    return event


def _seed_processing(
    database: Database,
    message: IncomingTextMessage,
    *,
    now: datetime = _NOW,
) -> EventClaim:
    with database.session() as session:
        claim = claim_event(session, message, now)
    assert claim is not None
    return claim


def _seed_failed(
    database: Database,
    message: IncomingTextMessage,
    *,
    now: datetime = _NOW,
) -> EventClaim:
    claim = _seed_processing(database, message, now=now)
    with database.session() as session:
        assert mark_event_failed(session, claim, "RuntimeError", now) is True
    return claim


def test_recover_processing_event_after_crash(
    handler: FeishuMessageHandler,
    workflow: FakeWorkflow,
    sender: RecordingSender,
    database: Database,
) -> None:
    message = _message()
    _seed_processing(database, message)

    assert handler.recover_pending_events() == 1

    assert len(workflow.calls) == 1
    user_id, chat_id, message_id, text = workflow.calls[0]
    assert user_id
    assert (chat_id, message_id, text) == ("oc_1", "om_1", message.text)
    assert sender.text_replies == [("om_1", "recovered-ok")]
    event = _event(database)
    assert event.status is ProcessedEventStatus.COMPLETED
    assert event.attempts == 2
    _assert_payload_cleared(event)


def test_recover_failed_event(
    handler: FeishuMessageHandler,
    workflow: FakeWorkflow,
    sender: RecordingSender,
    database: Database,
) -> None:
    _seed_failed(database, _message())

    assert handler.recover_pending_events() == 1

    assert [call[3] for call in workflow.calls] == ["崩溃前的学习内容"]
    assert sender.text_replies == [("om_1", "recovered-ok")]
    event = _event(database)
    assert event.status is ProcessedEventStatus.COMPLETED
    assert event.attempts == 2


def test_completed_event_is_not_recovered(
    handler: FeishuMessageHandler,
    workflow: FakeWorkflow,
    sender: RecordingSender,
    database: Database,
) -> None:
    claim = _seed_processing(database, _message())
    with database.session() as session:
        assert mark_event_completed(session, claim, _NOW) is True

    assert handler.recover_pending_events() == 0

    assert workflow.calls == []
    assert sender.text_replies == []
    assert _event(database).status is ProcessedEventStatus.COMPLETED


def test_permanent_failure_is_not_recovered(
    handler: FeishuMessageHandler,
    workflow: FakeWorkflow,
    sender: RecordingSender,
    database: Database,
) -> None:
    message = _message()
    claim = _seed_processing(database, message)
    for attempt in range(1, MAX_TOTAL_ATTEMPTS):
        with database.session() as session:
            assert mark_event_failed(session, claim, "RuntimeError", _NOW) is True
        claim = _seed_processing(
            database,
            message,
            now=_NOW + timedelta(seconds=attempt),
        )
    with database.session() as session:
        assert mark_event_failed(session, claim, "RuntimeError", _NOW) is True

    assert handler.recover_pending_events() == 0

    assert workflow.calls == []
    assert sender.text_replies == []
    event = _event(database)
    assert event.status is ProcessedEventStatus.FAILED
    assert event.attempts == MAX_TOTAL_ATTEMPTS
    _assert_payload_cleared(event)


def test_recovery_respects_limit_and_oldest_first(
    handler: FeishuMessageHandler,
    workflow: FakeWorkflow,
    database: Database,
) -> None:
    _seed_failed(
        database,
        _message(event_id="evt-first", message_id="om_first"),
        now=_NOW,
    )
    _seed_failed(
        database,
        _message(event_id="evt-second", message_id="om_second"),
        now=_NOW + timedelta(seconds=1),
    )

    assert handler.recover_pending_events(limit=1) == 1
    assert [call[2] for call in workflow.calls] == ["om_first"]
    assert _event(database, "evt-first").status is ProcessedEventStatus.COMPLETED
    assert _event(database, "evt-second").status is ProcessedEventStatus.FAILED

    assert handler.recover_pending_events(limit=1) == 1
    assert [call[2] for call in workflow.calls] == ["om_first", "om_second"]
    assert _event(database, "evt-second").status is ProcessedEventStatus.COMPLETED


def test_recovery_submit_failure_keeps_event_recoverable(
    database: Database,
    sender: RecordingSender,
    workflow: FakeWorkflow,
    caplog: pytest.LogCaptureFixture,
) -> None:
    message = _message(text="SECRET-MESSAGE-BODY")
    _seed_failed(database, message)
    failing_handler = FeishuMessageHandler(
        database=database,
        sender=sender,
        workflow=workflow,
        executor=FailingExecutor(),
    )

    with pytest.raises(RuntimeError, match="SECRET-SUBMIT-DETAIL"):
        failing_handler.recover_pending_events()

    assert "SECRET-MESSAGE-BODY" not in caplog.text
    assert "SECRET-SUBMIT-DETAIL" not in caplog.text
    event = _event(database)
    assert event.event_id == message.event_id
    assert event.status is ProcessedEventStatus.PROCESSING
    assert event.attempts == 2
    assert event.claim_token is not None
    assert event.text == message.text
    with database.session() as session:
        assert [item.event_id for item in find_recoverable_messages(session, limit=10)] == [
            message.event_id
        ]
    assert workflow.calls == []
    assert sender.text_replies == []

    recovered_handler = FeishuMessageHandler(
        database=database,
        sender=sender,
        workflow=workflow,
        executor=ImmediateExecutor(),
    )
    assert recovered_handler.recover_pending_events() == 1

    event = _event(database)
    assert event.status is ProcessedEventStatus.COMPLETED
    assert event.attempts == 3
    assert sender.text_replies == [("om_1", "recovered-ok")]


def test_recovered_event_uses_normal_local_retry_path(
    handler: FeishuMessageHandler,
    workflow: FakeWorkflow,
    sender: RecordingSender,
    database: Database,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _seed_failed(database, _message(text="SECRET-MESSAGE-BODY"))
    workflow.failures = [RuntimeError("SECRET-FAILURE-DETAIL")]

    with caplog.at_level(
        logging.WARNING,
        logger="app.channels.feishu.handler",
    ):
        assert handler.recover_pending_events() == 1

    assert len(workflow.calls) == 2
    assert sender.text_replies == [("om_1", "recovered-ok")]
    event = _event(database)
    assert event.status is ProcessedEventStatus.COMPLETED
    assert event.attempts == 3
    assert event.last_error_type is None
    assert "RuntimeError" in caplog.text
    assert "SECRET-MESSAGE-BODY" not in caplog.text
    assert "SECRET-FAILURE-DETAIL" not in caplog.text
    _assert_payload_cleared(event)


def _assert_payload_cleared(event: ProcessedEvent) -> None:
    assert event.claim_token is None
    assert event.message_id is None
    assert event.chat_id is None
    assert event.chat_type is None
    assert event.sender_open_id is None
    assert event.sender_type is None
    assert event.text is None
