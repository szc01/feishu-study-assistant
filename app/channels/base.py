from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol


@dataclass(frozen=True, slots=True)
class IncomingTextMessage:
    event_id: str
    message_id: str
    chat_id: str
    chat_type: str
    sender_open_id: str
    sender_type: str
    text: str


@dataclass(frozen=True, slots=True)
class OutgoingText:
    text: str


@dataclass(frozen=True, slots=True)
class OutgoingCard:
    card: dict[str, Any]


OutgoingContent = OutgoingText | OutgoingCard


class ChannelReplySender(Protocol):
    def reply_text(self, message_id: str, text: str) -> None: ...

    def send_text(self, chat_id: str, text: str) -> None: ...

    def reply_card(self, message_id: str, card: dict[str, Any]) -> None: ...

    def send_card(self, chat_id: str, card: dict[str, Any]) -> None: ...
