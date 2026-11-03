from __future__ import annotations

from app.channels.base import OutgoingCard, OutgoingContent, OutgoingText
from app.channels.feishu.cards import build_help_card

PONG_TEXT = "pong"
UNKNOWN_COMMAND_TEXT = "暂不支持该命令。发送 /help 查看可用命令。"
_COMMAND_PREFIXES = ("/", "\\")


def parse_command(text: str) -> str | None:
    stripped = text.strip()
    if not stripped or stripped[0] not in _COMMAND_PREFIXES:
        return None
    return stripped[1:].strip().lower()


def handle_command(text: str) -> OutgoingContent:
    command = parse_command(text)
    if command == "ping":
        return OutgoingText(text=PONG_TEXT)
    if command == "help":
        return OutgoingCard(card=build_help_card())
    return OutgoingText(text=UNKNOWN_COMMAND_TEXT)
