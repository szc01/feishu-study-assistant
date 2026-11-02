from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, func, select

from app.channels.base import IncomingTextMessage
from app.channels.feishu.cards import build_help_card
from app.channels.feishu.commands import PONG_TEXT, UNKNOWN_COMMAND_TEXT
from app.channels.feishu.errors import FeishuDeliveryError
from app.channels.feishu.handler import FeishuMessageHandler
from app.db.engine import create_engine_from_url
from app.db.models import ProcessedEvent, User
from app.db.session import Database


class RecordingSender:
    def __init__(self) -> None:
        self.text_replies: list[tuple[str, str]] = []
        self.card_replies: list[tuple[str, dict[str, Any]]] = []
        self.sent_texts: list[tuple[str, str]] = []
        self.sent_cards: list[tuple[str, dict[str, Any]]] = []
        self.fail_reply = False

    def reply_text(self, message_id: str, text: str) -> None:
        if self.fail_reply:
            raise FeishuDeliveryError("飞书消息发送失败")
        self.text_replies.append((message_id, text))

    def send_text(self, chat_id: str, text: str) -> None:
        self.sent_texts.append((chat_id, text))

    def reply_card(self, message_id: str, card: dict[str, Any]) -> None:
        if self.fail_reply:
            raise FeishuDeliveryError("飞书消息发送失败")
        self.card_replies.append((message_id, card))

    def send_card(self, chat_id: str, card: dict[str, Any]) -> None:
        self.sent_cards.append((chat_id, card))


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
def handler(database: Database, sender: RecordingSender) -> FeishuMessageHandler:
    return FeishuMessageHandler(database=database, sender=sender)


def _message(
    *,
    event_id: str = "evt-1",
    message_id: str = "om_1",
    chat_id: str = "oc_1",
    open_id: str = "ou_1",
    text: str = "/ping",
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


def _event_count(database: Database) -> int:
    with database.session() as session:
        return session.scalar(select(func.count()).select_from(ProcessedEvent)) or 0


def test_ping_replies_and_persists_user_and_event(
    handler: FeishuMessageHandler,
    sender: RecordingSender,
    database: Database,
) -> None:
    handler.handle(_message())

    assert sender.text_replies == [("om_1", PONG_TEXT)]
    assert sender.card_replies == []
    user = _user(database)
    assert user is not None
    assert user.channel == "feishu"
    assert user.external_id == "ou_1"
    assert user.chat_id == "oc_1"
    assert _event_count(database) == 1


def test_help_replies_with_card(
    handler: FeishuMessageHandler,
    sender: RecordingSender,
) -> None:
    handler.handle(_message(text="/help"))

    assert sender.text_replies == []
    assert len(sender.card_replies) == 1
    message_id, card = sender.card_replies[0]
    assert message_id == "om_1"
    assert card == build_help_card()


def test_unknown_text_replies_without_echoing_content(
    handler: FeishuMessageHandler,
    sender: RecordingSender,
) -> None:
    handler.handle(_message(text="私密内容不应被回显"))

    assert sender.text_replies == [("om_1", UNKNOWN_COMMAND_TEXT)]
    assert "私密内容" not in sender.text_replies[0][1]


def test_duplicate_event_is_not_processed_twice(
    handler: FeishuMessageHandler,
    sender: RecordingSender,
    database: Database,
) -> None:
    message = _message()

    handler.handle(message)
    handler.handle(message)

    assert sender.text_replies == [("om_1", PONG_TEXT)]
    assert _user_count(database) == 1
    assert _event_count(database) == 1


def test_reply_failure_releases_event_and_allows_retry(
    handler: FeishuMessageHandler,
    sender: RecordingSender,
    database: Database,
) -> None:
    message = _message()
    sender.fail_reply = True

    with pytest.raises(FeishuDeliveryError):
        handler.handle(message)

    assert _event_count(database) == 0
    assert _user_count(database) == 1

    sender.fail_reply = False
    handler.handle(message)

    assert sender.text_replies == [("om_1", PONG_TEXT)]
    assert _event_count(database) == 1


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


def test_processed_event_is_kept_after_success(
    database: Database,
    handler: FeishuMessageHandler,
) -> None:
    handler.handle(_message())

    with database.session() as session:
        event = session.scalar(select(ProcessedEvent).where(ProcessedEvent.event_id == "evt-1"))
        assert event is not None
        assert event.processed_at is not None


class InspectingSender(RecordingSender):
    def __init__(self, database: Database) -> None:
        super().__init__()
        self._database = database
        self.event_counts: list[int] = []

    def reply_text(self, message_id: str, text: str) -> None:
        self.event_counts.append(_event_count(self._database))
        super().reply_text(message_id, text)


def test_event_is_claimed_before_reply(
    database: Database,
) -> None:
    sender = InspectingSender(database)
    handler = FeishuMessageHandler(database=database, sender=sender)

    handler.handle(_message())

    assert sender.event_counts == [1]
