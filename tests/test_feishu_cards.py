from __future__ import annotations

import json
from typing import Any

from app.channels.feishu.cards import (
    DRAFT_SUMMARY_TITLE,
    HELP_CARD_DESCRIPTION,
    HELP_CARD_TITLE,
    build_draft_summary_card,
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
    assert any("/pending" in text for text in texts)
    assert any("/cards" in text for text in texts)
    assert any("/delete <编号>" in text for text in texts)
    assert any("/delete <编号> confirm" in text for text in texts)
    assert any("/accept" in text for text in texts)
    assert any("/discard" in text for text in texts)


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


def test_draft_summary_card_shows_count_and_first_five_fronts() -> None:
    fronts = [f"问题 {index}" for index in range(7)]

    card = build_draft_summary_card(fronts=fronts, total=7)

    assert card["header"]["title"]["content"] == DRAFT_SUMMARY_TITLE
    texts = _texts(card)
    assert "共 7 张卡片。" in texts
    assert "1. 问题 0" in texts
    assert "5. 问题 4" in texts
    assert "问题 5" not in "\n".join(texts)
    assert "仅显示前 5 张卡片正面。" in texts
    assert any("/accept" in text for text in texts)
    assert any("/discard" in text for text in texts)


def test_draft_summary_card_omits_truncation_notice_when_within_limit() -> None:
    card = build_draft_summary_card(fronts=["问题一", "问题二"], total=2)

    texts = _texts(card)
    assert "共 2 张卡片。" in texts
    assert "仅显示前 5 张卡片正面。" not in texts


def test_draft_summary_card_uses_only_plain_text_and_never_answers() -> None:
    card = build_draft_summary_card(fronts=["正面问题"], total=1)

    def walk(value: object) -> None:
        if isinstance(value, dict):
            assert "button" not in value
            assert "action" not in value
            assert "callback" not in value
            if "tag" in value and value["tag"] == "text":
                raise AssertionError("草稿摘要卡片不应包含富文本元素")
            for nested in value.values():
                walk(nested)
        elif isinstance(value, list):
            for nested in value:
                walk(nested)

    walk(card)
    serialized = json.dumps(card, ensure_ascii=False)
    assert "答案" not in serialized
    assert "callback" not in serialized
    assert "button" not in serialized
