from __future__ import annotations

import json
from typing import Any

from app.channels.feishu.cards import (
    HELP_CARD_DESCRIPTION,
    HELP_CARD_TITLE,
    build_help_card,
)


def _texts(card: dict[str, Any]) -> list[str]:
    texts: list[str] = []
    for element in card["elements"]:
        text = element.get("text")
        if isinstance(text, dict):
            texts.append(text["content"])
    return texts


def test_help_card_contains_title_description_and_commands() -> None:
    card = build_help_card()

    assert card["header"]["title"]["content"] == HELP_CARD_TITLE
    assert card["header"]["title"]["tag"] == "plain_text"
    texts = _texts(card)
    assert texts[0] == HELP_CARD_DESCRIPTION
    assert any("/ping" in text for text in texts)
    assert any("/help" in text for text in texts)


def test_help_card_uses_only_plain_text_elements() -> None:
    card = build_help_card()

    def walk(value: object) -> None:
        if isinstance(value, dict):
            assert "button" not in value
            assert "action" not in value
            assert "callback" not in value
            if "tag" in value and value["tag"] == "text":
                raise AssertionError("帮助卡片不应包含富文本元素")
            for nested in value.values():
                walk(nested)
        elif isinstance(value, list):
            for nested in value:
                walk(nested)

    walk(card)


def test_help_card_is_json_serializable_and_has_no_buttons() -> None:
    card = build_help_card()

    serialized = json.dumps(card, ensure_ascii=False)

    assert "button" not in serialized
    assert "callback" not in serialized
    assert "http" not in serialized
