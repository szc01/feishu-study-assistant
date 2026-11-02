from __future__ import annotations

from app.channels.base import OutgoingCard, OutgoingContent, OutgoingText
from app.channels.feishu.cards import build_help_card

PONG_TEXT = "pong"
UNKNOWN_COMMAND_TEXT = "暂不支持该命令。发送 /ping 检查机器人状态，发送 /help 查看帮助。"
_COMMAND_PREFIXES = ("/", "\\")


def handle_command(text: str) -> OutgoingContent:
    command = _normalize_command(text)
    if command == "ping":
        return OutgoingText(text=PONG_TEXT)
    if command == "help":
        return OutgoingCard(card=build_help_card())
    return OutgoingText(text=UNKNOWN_COMMAND_TEXT)


def _normalize_command(text: str) -> str:
    stripped = text.strip()
    if not stripped or stripped[0] not in _COMMAND_PREFIXES:
        return ""
    return stripped[1:].strip().lower()
