from __future__ import annotations

import pytest

from app.channels.base import OutgoingCard, OutgoingText
from app.channels.feishu.cards import build_help_card
from app.channels.feishu.commands import (
    PONG_TEXT,
    UNKNOWN_COMMAND_TEXT,
    handle_command,
    parse_command,
)


@pytest.mark.parametrize(
    "text",
    ["/ping", "\\ping", "  /PING  ", "/Ping", "\\PiNg"],
)
def test_ping_command_supports_slash_variants_and_case(text: str) -> None:
    result = handle_command(text)

    assert result == OutgoingText(text=PONG_TEXT)


@pytest.mark.parametrize("text", ["/help", "\\help", "  /HELP  ", "\\HeLp"])
def test_help_command_supports_slash_variants_and_case(text: str) -> None:
    result = handle_command(text)

    assert isinstance(result, OutgoingCard)
    assert result.card == build_help_card()


@pytest.mark.parametrize(
    "text",
    [
        "",
        "   ",
        "ping",
        "help",
        "/unknown",
        "\\unknown",
        "/ping extra",
        "随便聊聊",
    ],
)
def test_unknown_text_returns_short_help(text: str) -> None:
    result = handle_command(text)

    assert result == OutgoingText(text=UNKNOWN_COMMAND_TEXT)


def test_unknown_text_does_not_echo_sensitive_input() -> None:
    secret = "app-secret-should-not-be-echoed"

    result = handle_command(f"/token {secret}")

    assert isinstance(result, OutgoingText)
    assert secret not in result.text
    assert "token" not in result.text


@pytest.mark.parametrize("text", ["", "   ", "学习内容", "ping", "help"])
def test_parse_command_returns_none_for_plain_text(text: str) -> None:
    assert parse_command(text) is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("/ping", "ping"),
        ("\\PING", "ping"),
        ("  /Pending  ", "pending"),
        ("/accept", "accept"),
        ("/discard", "discard"),
        ("/help extra", "help extra"),
        ("/", ""),
    ],
)
def test_parse_command_normalizes_commands(text: str, expected: str) -> None:
    assert parse_command(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("/cards", "cards"),
        ("\\CARDS", "cards"),
        ("/cards 2", "cards 2"),
        ("\\Cards 12", "cards 12"),
        ("/delete ab12cd34", "delete ab12cd34"),
        ("\\DELETE AB12CD34", "delete ab12cd34"),
        (
            "/delete ab12cd34 confirm",
            "delete ab12cd34 confirm",
        ),
        (
            "\\Delete AB12CD34 CONFIRM",
            "delete ab12cd34 confirm",
        ),
    ],
)
def test_parse_command_normalizes_card_management_commands(
    text: str,
    expected: str,
) -> None:
    assert parse_command(text) == expected
