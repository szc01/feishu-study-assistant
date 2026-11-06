from __future__ import annotations

import asyncio
import inspect
import logging
from collections.abc import Iterator
from concurrent.futures import Future
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, func, select

from app.channels.base import (
    IncomingTextMessage,
    OutgoingCard,
    OutgoingContent,
    OutgoingText,
)
from app.channels.feishu import handler as handler_module
from app.channels.feishu.cards import build_help_card
from app.channels.feishu.commands import PONG_TEXT
from app.channels.feishu.errors import FeishuDeliveryError
from app.channels.feishu.handler import MAX_EVENT_ATTEMPTS, FeishuMessageHandler
from app.db.engine import create_engine_from_url
from app.db.models import Card, ProcessedEvent, Source, User
from app.db.session import Database
from app.domain.types import CardStatus, ProcessedEventStatus, SourceStatus
from app.services.study_workflow import CARD_DELETED_TEXT, StudyWorkflowService


class RecordingSender:
    def __init__(self) -> None:
        self.text_replies: list[tuple[str, str]] = []
        self.card_replies: list[tuple[str, dict[str, Any]]] = []
        self.failures_remaining = 0

    def reply_text(self, message_id: str, text: str) -> None:
        self._maybe_fail()
        self.text_replies.append((message_id, text))

    def reply_card(self, message_id: str, card: dict[str, Any]) -> None:
        self._maybe_fail()
        self.card_replies.append((message_id, card))

    def send_text(self, chat_id: str, text: str) -> None:
        pass

    def send_card(self, chat_id: str, card: dict[str, Any]) -> None:
        pass

    def _maybe_fail(self) -> None:
        if self.failures_remaining > 0:
            self.failures_remaining -= 1
            raise FeishuDeliveryError("飞书消息发送失败")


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


class DeferredExecutor:
    def __init__(self) -> None:
        self.coroutines: list[Any] = []
        self.submitted = 0

    def submit(self, coro: Any) -> Future[None]:
        self.submitted += 1
        self.coroutines.append(coro)
        return Future()

    def close(self) -> None:
        for coro in self.coroutines:
            coro.close()
        self.coroutines.clear()


class RejectingExecutor:
    def __init__(self) -> None:
        self.coroutines: list[Any] = []
        self.submitted = 0

    def submit(self, coro: Any) -> Future[None]:
        self.submitted += 1
        self.coroutines.append(coro)
        raise RuntimeError("SECRET-SUBMIT-DETAIL")

    def close(self) -> None:
        pass


class FakeWorkflow:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str, str]] = []
        self.failures: list[Exception] = []
        self.reply: OutgoingContent = OutgoingText(text="workflow-ok")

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


class InspectingSender(RecordingSender):
    def __init__(self, database: Database) -> None:
        super().__init__()
        self._database = database
        self.states: list[tuple[ProcessedEventStatus, int]] = []

    def reply_text(self, message_id: str, text: str) -> None:
        event = _event(self._database)
        assert event is not None
        self.states.append((event.status, event.attempts))
        super().reply_text(message_id, text)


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
def executor() -> ImmediateExecutor:
    return ImmediateExecutor()


@pytest.fixture
def handler(
    database: Database,
    sender: RecordingSender,
    workflow: FakeWorkflow,
    executor: ImmediateExecutor,
) -> FeishuMessageHandler:
    return FeishuMessageHandler(
        database=database,
        sender=sender,
        workflow=workflow,
        executor=executor,
    )


def _message(
    *,
    event_id: str = "evt-1",
    message_id: str = "om_1",
    chat_id: str = "oc_1",
    open_id: str = "ou_1",
    text: str = "学习内容",
) -> IncomingTextMessage:
    return IncomingTextMessage(
        event_id=event_id,
        message_id=message_id,
        chat_id=chat_id,
        chat_type="p2p",
        sender_open_id=open_id,
        sender_type="user",
        text=text,
    )


def _user(database: Database) -> User | None:
    with database.session() as session:
        return session.scalar(select(User))


def _user_count(database: Database) -> int:
    with database.session() as session:
        return session.scalar(select(func.count()).select_from(User)) or 0


def _event(database: Database, event_id: str = "evt-1") -> ProcessedEvent | None:
    with database.session() as session:
        return session.scalar(
            select(ProcessedEvent).where(ProcessedEvent.event_id == event_id)
        )


def _event_count(database: Database) -> int:
    with database.session() as session:
        return session.scalar(select(func.count()).select_from(ProcessedEvent)) or 0


def test_ping_replies_and_persists_user_and_completed_event(
    handler: FeishuMessageHandler,
    sender: RecordingSender,
    executor: ImmediateExecutor,
    database: Database,
    workflow: FakeWorkflow,
) -> None:
    workflow.reply = OutgoingText(text=PONG_TEXT)

    handler.handle(_message(text="/ping"))

    assert executor.submitted == 1
    assert sender.text_replies == [("om_1", PONG_TEXT)]
    assert sender.card_replies == []
    user = _user(database)
    assert user is not None
    assert user.channel == "feishu"
    assert user.external_id == "ou_1"
    assert user.chat_id == "oc_1"
    assert workflow.calls == [(user.id, "oc_1", "om_1", "/ping")]
    event = _event(database)
    assert event is not None
    assert event.status is ProcessedEventStatus.COMPLETED
    assert event.attempts == 1
    assert event.last_error_type is None


def test_completion_logged_after_event_is_marked_completed(
    handler: FeishuMessageHandler,
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.INFO, logger="app.channels.feishu.handler"):
        handler.handle(_message(text="/ping"))

    assert "飞书事件处理完成" in caplog.text
    assert "evt-1" in caplog.text


def test_help_replies_with_card(
    handler: FeishuMessageHandler,
    sender: RecordingSender,
    workflow: FakeWorkflow,
) -> None:
    workflow.reply = OutgoingCard(card=build_help_card())

    handler.handle(_message(text="/help"))

    assert sender.text_replies == []
    assert len(sender.card_replies) == 1
    message_id, card = sender.card_replies[0]
    assert message_id == "om_1"
    assert card == build_help_card()


def test_plain_content_is_forwarded_to_workflow(
    handler: FeishuMessageHandler,
    sender: RecordingSender,
    workflow: FakeWorkflow,
    database: Database,
) -> None:
    handler.handle(_message(text="私密学习内容"))

    user = _user(database)
    assert user is not None
    assert workflow.calls == [(user.id, "oc_1", "om_1", "私密学习内容")]
    assert sender.text_replies == [("om_1", "workflow-ok")]


def test_handle_returns_before_workflow_runs(
    database: Database,
    sender: RecordingSender,
    workflow: FakeWorkflow,
) -> None:
    executor = DeferredExecutor()
    handler = FeishuMessageHandler(
        database=database,
        sender=sender,
        workflow=workflow,
        executor=executor,
    )

    assert handler.handle(_message(text="私密学习内容")) is True

    assert executor.submitted == 1
    assert workflow.calls == []
    assert sender.text_replies == []
    event = _event(database)
    assert event is not None
    assert event.status is ProcessedEventStatus.PROCESSING
    assert event.attempts == 1
    assert event.claim_token is not None
    assert len(event.claim_token) == 36
    assert event.message_id == "om_1"
    assert event.chat_id == "oc_1"
    assert event.chat_type == "p2p"
    assert event.sender_open_id == "ou_1"
    assert event.sender_type == "user"
    assert event.text == "私密学习内容"
    executor.close()


def test_duplicate_handle_does_not_submit_second_coroutine(
    database: Database,
    sender: RecordingSender,
    workflow: FakeWorkflow,
) -> None:
    executor = DeferredExecutor()
    handler = FeishuMessageHandler(
        database=database,
        sender=sender,
        workflow=workflow,
        executor=executor,
    )
    message = _message()

    assert handler.handle(message) is True
    assert handler.handle(message) is False

    assert executor.submitted == 1
    assert workflow.calls == []
    event = _event(database)
    assert event is not None
    assert event.status is ProcessedEventStatus.PROCESSING
    assert event.attempts == 1
    assert event.claim_token is not None
    assert event.text == "学习内容"
    executor.close()


def test_unstarted_claimed_event_is_recovered_after_executor_close(
    database: Database,
    sender: RecordingSender,
    workflow: FakeWorkflow,
) -> None:
    deferred_executor = DeferredExecutor()
    first_handler = FeishuMessageHandler(
        database=database,
        sender=sender,
        workflow=workflow,
        executor=deferred_executor,
    )
    first_handler.handle(_message(text="崩溃前已 claim"))

    unstarted_event = _event(database)
    assert unstarted_event is not None
    assert unstarted_event.status is ProcessedEventStatus.PROCESSING
    assert unstarted_event.text == "崩溃前已 claim"
    deferred_executor.close()

    recovered_handler = FeishuMessageHandler(
        database=database,
        sender=sender,
        workflow=workflow,
        executor=ImmediateExecutor(),
    )

    assert recovered_handler.recover_pending_events() == 1

    assert workflow.calls[0][3] == "崩溃前已 claim"
    assert sender.text_replies == [("om_1", "workflow-ok")]
    event = _event(database)
    assert event is not None
    assert event.status is ProcessedEventStatus.COMPLETED
    assert event.attempts == 2
    assert event.claim_token is None
    assert event.text is None


def test_submit_failure_marks_event_failed_and_logs_safely(
    database: Database,
    sender: RecordingSender,
    workflow: FakeWorkflow,
    caplog: pytest.LogCaptureFixture,
) -> None:
    executor = RejectingExecutor()
    handler = FeishuMessageHandler(
        database=database,
        sender=sender,
        workflow=workflow,
        executor=executor,
    )
    message = _message(text="SECRET-MESSAGE-BODY")

    with caplog.at_level(logging.ERROR, logger="app.channels.feishu.handler"):
        submitted = handler.handle(message)

    assert submitted is False
    assert executor.submitted == 1
    assert inspect.getcoroutinestate(executor.coroutines[0]) == inspect.CORO_CLOSED
    event = _event(database)
    assert event is not None
    assert event.status is ProcessedEventStatus.FAILED
    assert event.attempts == 1
    assert event.claim_token is not None
    assert event.text == "SECRET-MESSAGE-BODY"
    assert event.message_id == "om_1"
    assert workflow.calls == []
    assert sender.text_replies == []
    assert "飞书事件提交失败" in caplog.text
    assert message.event_id in caplog.text
    assert "RuntimeError" in caplog.text
    assert "SECRET-MESSAGE-BODY" not in caplog.text
    assert "SECRET-SUBMIT-DETAIL" not in caplog.text


def test_submit_failure_event_is_recovered_by_new_handler(
    database: Database,
    sender: RecordingSender,
    workflow: FakeWorkflow,
) -> None:
    first_handler = FeishuMessageHandler(
        database=database,
        sender=sender,
        workflow=workflow,
        executor=RejectingExecutor(),
    )
    first_handler.handle(_message(text="submit 失败后恢复"))

    recovered_handler = FeishuMessageHandler(
        database=database,
        sender=sender,
        workflow=workflow,
        executor=ImmediateExecutor(),
    )

    assert recovered_handler.recover_pending_events() == 1

    assert workflow.calls[0][3] == "submit 失败后恢复"
    assert sender.text_replies == [("om_1", "workflow-ok")]
    event = _event(database)
    assert event is not None
    assert event.status is ProcessedEventStatus.COMPLETED
    assert event.attempts == 2
    assert event.claim_token is None
    assert event.text is None


def test_mark_failed_error_leaves_processing_event_recoverable(
    database: Database,
    sender: RecordingSender,
    workflow: FakeWorkflow,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def failing_mark(*args: Any, **kwargs: Any) -> bool:
        raise RuntimeError("SECRET-MARK-DETAIL")

    monkeypatch.setattr(handler_module, "mark_event_failed", failing_mark)
    handler = FeishuMessageHandler(
        database=database,
        sender=sender,
        workflow=workflow,
        executor=RejectingExecutor(),
    )
    message = _message(text="SECRET-MESSAGE-BODY")

    with caplog.at_level(logging.ERROR, logger="app.channels.feishu.handler"):
        submitted = handler.handle(message)

    assert submitted is False
    event = _event(database)
    assert event is not None
    assert event.status is ProcessedEventStatus.PROCESSING
    assert event.attempts == 1
    assert event.claim_token is not None
    assert event.text == "SECRET-MESSAGE-BODY"
    assert "飞书事件失败状态写入失败" in caplog.text
    assert "SECRET-MESSAGE-BODY" not in caplog.text
    assert "SECRET-SUBMIT-DETAIL" not in caplog.text
    assert "SECRET-MARK-DETAIL" not in caplog.text

    recovered_handler = FeishuMessageHandler(
        database=database,
        sender=sender,
        workflow=workflow,
        executor=ImmediateExecutor(),
    )

    assert recovered_handler.recover_pending_events() == 1

    assert workflow.calls[0][3] == "SECRET-MESSAGE-BODY"
    assert sender.text_replies == [("om_1", "workflow-ok")]
    event = _event(database)
    assert event is not None
    assert event.status is ProcessedEventStatus.COMPLETED
    assert event.attempts == 2
    assert event.claim_token is None
    assert event.text is None


def test_duplicate_event_is_not_processed_twice(
    handler: FeishuMessageHandler,
    sender: RecordingSender,
    workflow: FakeWorkflow,
    database: Database,
) -> None:
    message = _message()

    handler.handle(message)
    handler.handle(message)

    assert len(workflow.calls) == 1
    assert sender.text_replies == [("om_1", "workflow-ok")]
    assert _user_count(database) == 1
    assert _event_count(database) == 1


def test_completed_event_is_not_reclaimed(
    handler: FeishuMessageHandler,
    sender: RecordingSender,
    workflow: FakeWorkflow,
    database: Database,
) -> None:
    handler.handle(_message())
    with database.session() as session:
        event = session.scalar(select(ProcessedEvent))
        assert event is not None
        event.status = ProcessedEventStatus.COMPLETED
        session.commit()

    handler.handle(_message())

    assert len(workflow.calls) == 1
    assert len(sender.text_replies) == 1


def test_first_failure_is_retried_and_completes(
    handler: FeishuMessageHandler,
    sender: RecordingSender,
    workflow: FakeWorkflow,
    database: Database,
) -> None:
    workflow.failures = [RuntimeError("SECRET-FAILURE-DETAIL")]

    handler.handle(_message())

    assert len(workflow.calls) == 2
    assert sender.text_replies == [("om_1", "workflow-ok")]
    event = _event(database)
    assert event is not None
    assert event.status is ProcessedEventStatus.COMPLETED
    assert event.attempts == 2
    assert event.last_error_type is None
    assert _user_count(database) == 1


def test_two_failures_leave_failed_event_without_infinite_retry(
    handler: FeishuMessageHandler,
    sender: RecordingSender,
    workflow: FakeWorkflow,
    database: Database,
    caplog: pytest.LogCaptureFixture,
) -> None:
    workflow.failures = [
        RuntimeError("SECRET-FAILURE-DETAIL"),
        ValueError("SECOND-SECRET-DETAIL"),
    ]

    with caplog.at_level(logging.WARNING, logger="app.channels.feishu.handler"):
        handler.handle(_message())

    assert len(workflow.calls) == MAX_EVENT_ATTEMPTS
    assert sender.text_replies == []
    event = _event(database)
    assert event is not None
    assert event.status is ProcessedEventStatus.FAILED
    assert event.attempts == 2
    assert event.last_error_type == "ValueError"
    assert "SECRET-FAILURE-DETAIL" not in caplog.text
    assert "SECOND-SECRET-DETAIL" not in caplog.text


def test_failed_event_is_reclaimed_on_next_delivery(
    handler: FeishuMessageHandler,
    sender: RecordingSender,
    workflow: FakeWorkflow,
    database: Database,
) -> None:
    message = _message()
    workflow.failures = [RuntimeError("first"), RuntimeError("second")]

    handler.handle(message)
    assert _event(database).status is ProcessedEventStatus.FAILED  # type: ignore[union-attr]

    handler.handle(message)

    assert len(workflow.calls) == 3
    assert sender.text_replies == [("om_1", "workflow-ok")]
    event = _event(database)
    assert event is not None
    assert event.status is ProcessedEventStatus.COMPLETED
    assert event.attempts == 3
    assert event.last_error_type is None


def test_reply_failure_is_retried_without_duplicate_user(
    handler: FeishuMessageHandler,
    sender: RecordingSender,
    workflow: FakeWorkflow,
    database: Database,
) -> None:
    message = _message()
    sender.failures_remaining = 1

    handler.handle(message)

    assert len(workflow.calls) == 2
    assert sender.text_replies == [("om_1", "workflow-ok")]
    assert _user_count(database) == 1
    event = _event(database)
    assert event is not None
    assert event.status is ProcessedEventStatus.COMPLETED
    assert event.attempts == 2


def test_event_is_processing_while_reply_is_sent(
    database: Database,
    workflow: FakeWorkflow,
) -> None:
    sender = InspectingSender(database)
    handler = FeishuMessageHandler(
        database=database,
        sender=sender,
        workflow=workflow,
        executor=ImmediateExecutor(),
    )

    handler.handle(_message())

    assert sender.states == [(ProcessedEventStatus.PROCESSING, 1)]


def test_same_user_new_chat_updates_chat_id(
    handler: FeishuMessageHandler,
    sender: RecordingSender,
    database: Database,
) -> None:
    handler.handle(_message(event_id="evt-1", message_id="om_1", chat_id="oc_1"))
    handler.handle(_message(event_id="evt-2", message_id="om_2", chat_id="oc_2"))

    assert _user_count(database) == 1
    user = _user(database)
    assert user is not None
    assert user.chat_id == "oc_2"
    assert len(sender.text_replies) == 2


def test_different_users_are_stored_separately(
    handler: FeishuMessageHandler,
    sender: RecordingSender,
    database: Database,
) -> None:
    handler.handle(_message(event_id="evt-1", message_id="om_1", open_id="ou_1"))
    handler.handle(_message(event_id="evt-2", message_id="om_2", open_id="ou_2"))

    assert _user_count(database) == 2
    assert len(sender.text_replies) == 2


def test_same_message_with_different_event_id_reaches_workflow_twice(
    handler: FeishuMessageHandler,
    sender: RecordingSender,
    workflow: FakeWorkflow,
    database: Database,
) -> None:
    handler.handle(_message(event_id="evt-1"))
    handler.handle(_message(event_id="evt-2"))

    assert len(workflow.calls) == 2
    assert _event_count(database) == 2
    assert _user_count(database) == 1


def test_delete_retry_after_reply_failure_keeps_single_tombstone(
    database: Database,
    sender: RecordingSender,
) -> None:
    class UnusedGenerator:
        async def generate(self, request: Any) -> Any:
            raise AssertionError("删除命令不应调用卡片生成")

        async def close(self) -> None:
            pass

    with database.session() as session:
        user = User(channel="feishu", external_id="ou_1", chat_id="oc_1")
        session.add(user)
        session.flush()
        source = Source(
            user_id=user.id,
            content="来源原文保持",
            status=SourceStatus.ACCEPTED,
        )
        session.add(source)
        session.flush()
        card = Card(
            user_id=user.id,
            source_id=source.id,
            front="待删除问题",
            back="SECRET-ANSWER",
            status=CardStatus.ACTIVE,
            due_at=datetime.now(UTC) - timedelta(minutes=1),
        )
        session.add(card)
        session.commit()
        reference = card.id.replace("-", "").lower()[:12]

    sender.failures_remaining = 1
    workflow = StudyWorkflowService(
        database=database,
        generator=UnusedGenerator(),
    )
    handler = FeishuMessageHandler(
        database=database,
        sender=sender,
        workflow=workflow,
        executor=ImmediateExecutor(),
    )

    handler.handle(
        _message(
            event_id="evt-delete-retry",
            message_id="om_delete",
            text=f"/delete {reference} confirm",
        )
    )

    assert sender.text_replies == [("om_delete", CARD_DELETED_TEXT)]
    event = _event(database, event_id="evt-delete-retry")
    assert event is not None
    assert event.status is ProcessedEventStatus.COMPLETED
    assert event.attempts == 2
    with database.session() as session:
        cards = list(session.scalars(select(Card)))
    assert len(cards) == 1
    assert cards[0].status is CardStatus.DELETED
    assert cards[0].front == ""
    assert cards[0].back == ""
