from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.domain.cards import (
    CardDraft,
    Confidence,
    GenerateCardsRequest,
    GenerateCardsResult,
)

_SOURCE_TEXT = "FSRS 是一种间隔重复算法。它根据记忆稳定性安排复习。"


def _card(**overrides: object) -> CardDraft:
    payload: dict[str, object] = {
        "front": "什么是 FSRS？",
        "back": "一种间隔重复调度算法。",
        "tags": ["复习", "算法"],
        "source_quote": "FSRS 是一种间隔重复算法。",
        "confidence": "high",
    }
    payload.update(overrides)
    return CardDraft.model_validate(payload)


def _result(cards: list[CardDraft]) -> GenerateCardsResult:
    request = GenerateCardsRequest(source_text=_SOURCE_TEXT)
    return GenerateCardsResult.from_request(
        request,
        cards=cards,
        provider="mock",
        model=None,
    )


@pytest.mark.parametrize("field", ["front", "back"])
def test_card_draft_rejects_blank_text(field: str) -> None:
    with pytest.raises(ValidationError):
        _card(**{field: "   "})


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("front", "前" * 501),
        ("back", "后" * 2001),
        ("source_quote", "引" * 1001),
    ],
)
def test_card_draft_rejects_overlong_fields(field: str, value: str) -> None:
    with pytest.raises(ValidationError):
        _card(**{field: value})


def test_card_draft_trims_outer_whitespace() -> None:
    card = _card(front="  问题  ", back="  答案  ", source_quote="  原文  ")

    assert card.front == "问题"
    assert card.back == "答案"
    assert card.source_quote == "原文"


def test_card_draft_requires_confidence() -> None:
    with pytest.raises(ValidationError):
        CardDraft.model_validate(
            {
                "front": "问题",
                "back": "答案",
                "tags": [],
                "source_quote": None,
            }
        )


@pytest.mark.parametrize("value", ["certain", "", 1, None])
def test_card_draft_rejects_invalid_confidence(value: object) -> None:
    with pytest.raises(ValidationError):
        _card(confidence=value)


def test_card_draft_rejects_too_many_tags() -> None:
    with pytest.raises(ValidationError):
        _card(tags=[f"tag-{index}" for index in range(6)])


def test_card_draft_rejects_overlong_tag() -> None:
    with pytest.raises(ValidationError):
        _card(tags=["标" * 33])


@pytest.mark.parametrize("tags", ["not-a-list", [1, 2]])
def test_card_draft_rejects_invalid_tag_container(tags: object) -> None:
    with pytest.raises(ValidationError):
        _card(tags=tags)


def test_card_draft_normalizes_and_deduplicates_tags() -> None:
    card = _card(tags=["  Python  ", "python", "", "   ", "Fast  API", "PYTHON"])

    assert card.tags == ["Python", "Fast API"]


def test_card_draft_blank_source_quote_becomes_none() -> None:
    assert _card(source_quote="   ").source_quote is None


def test_card_draft_forbids_extra_fields() -> None:
    with pytest.raises(ValidationError):
        _card(extra="unexpected")


def test_request_trims_source_text_and_uses_default_max_cards() -> None:
    request = GenerateCardsRequest(source_text="  学习内容  ")

    assert request.source_text == "学习内容"
    assert request.max_cards == 10


@pytest.mark.parametrize("source_text", ["", "   ", "文" * 20001])
def test_request_rejects_invalid_source_text(source_text: str) -> None:
    with pytest.raises(ValidationError):
        GenerateCardsRequest(source_text=source_text)


@pytest.mark.parametrize("max_cards", [1, 10])
def test_request_accepts_max_cards_boundaries(max_cards: int) -> None:
    request = GenerateCardsRequest(source_text="内容", max_cards=max_cards)

    assert request.max_cards == max_cards


@pytest.mark.parametrize("max_cards", [0, 11, -1])
def test_request_rejects_out_of_range_max_cards(max_cards: int) -> None:
    with pytest.raises(ValidationError):
        GenerateCardsRequest(source_text="内容", max_cards=max_cards)


def test_request_forbids_extra_fields() -> None:
    with pytest.raises(ValidationError):
        GenerateCardsRequest.model_validate({"source_text": "内容", "extra": True})


def test_result_deduplicates_fronts_preserving_first_occurrence() -> None:
    cards = [
        _card(front="问题 A"),
        _card(front="  问题   a  "),
        _card(front="问题 B"),
        _card(front="问题 A"),
    ]

    result = _result(cards)

    assert [card.front for card in result.cards] == ["问题 A", "问题 B"]


def test_result_deduplicates_before_applying_limit() -> None:
    request = GenerateCardsRequest(source_text=_SOURCE_TEXT, max_cards=2)
    cards = [_card(front="问题 A"), _card(front="问题 A"), _card(front="问题 B")]

    result = GenerateCardsResult.from_request(request, cards=cards, provider="mock")

    assert [card.front for card in result.cards] == ["问题 A", "问题 B"]


def test_result_requires_at_least_one_card() -> None:
    with pytest.raises(ValidationError):
        _result([])


def test_result_rejects_more_than_request_limit() -> None:
    request = GenerateCardsRequest(source_text=_SOURCE_TEXT, max_cards=2)
    cards = [_card(front=f"问题 {index}") for index in range(3)]

    with pytest.raises(ValidationError):
        GenerateCardsResult.from_request(request, cards=cards, provider="mock")


def test_result_accepts_exactly_request_limit() -> None:
    request = GenerateCardsRequest(source_text=_SOURCE_TEXT, max_cards=2)
    cards = [_card(front=f"问题 {index}") for index in range(2)]

    result = GenerateCardsResult.from_request(request, cards=cards, provider="mock")

    assert len(result.cards) == 2


def test_result_rejects_more_than_ten_cards_without_request_context() -> None:
    cards = [_card(front=f"问题 {index}") for index in range(11)]

    with pytest.raises(ValidationError):
        GenerateCardsResult.model_validate({"cards": cards, "provider": "mock"})


def test_result_strips_provider_and_blank_model() -> None:
    result = GenerateCardsResult.model_validate(
        {"cards": [_card()], "provider": "  mock  ", "model": "  "}
    )

    assert result.provider == "mock"
    assert result.model is None


def test_result_forbids_extra_fields() -> None:
    with pytest.raises(ValidationError):
        GenerateCardsResult.model_validate(
            {
                "cards": [_card()],
                "provider": "mock",
                "model": None,
                "extra": True,
            }
        )


def test_confidence_values_are_stable() -> None:
    assert {item.value for item in Confidence} == {"high", "medium", "low"}


def test_result_accepts_source_quote_copied_from_source_text() -> None:
    request = GenerateCardsRequest(source_text=_SOURCE_TEXT)

    result = GenerateCardsResult.from_request(request, cards=[_card()], provider="mock")

    assert result.cards[0].source_quote == "FSRS 是一种间隔重复算法。"


def test_result_accepts_source_quote_with_only_whitespace_differences() -> None:
    request = GenerateCardsRequest(source_text="FSRS   是一种\n间隔重复算法。")
    card = _card(source_quote="FSRS 是一种 间隔重复算法。")

    result = GenerateCardsResult.from_request(request, cards=[card], provider="mock")

    assert result.cards[0].source_quote == "FSRS 是一种 间隔重复算法。"


def test_result_rejects_source_quote_absent_from_source_text() -> None:
    request = GenerateCardsRequest(source_text=_SOURCE_TEXT)
    card = _card(source_quote="FSRS 是一种模糊匹配算法。")

    with pytest.raises(ValidationError):
        GenerateCardsResult.from_request(request, cards=[card], provider="mock")


def test_result_requires_exact_quote_without_ignoring_punctuation() -> None:
    request = GenerateCardsRequest(source_text=_SOURCE_TEXT)
    card = _card(source_quote="FSRS 是一种间隔重复算法它根据记忆稳定性安排复习。")

    with pytest.raises(ValidationError):
        GenerateCardsResult.from_request(request, cards=[card], provider="mock")


@pytest.mark.parametrize("source_quote", [None, "", "   "])
def test_result_accepts_empty_source_quote(source_quote: str | None) -> None:
    request = GenerateCardsRequest(source_text=_SOURCE_TEXT)

    result = GenerateCardsResult.from_request(
        request, cards=[_card(source_quote=source_quote)], provider="mock"
    )

    assert result.cards[0].source_quote is None


def test_result_rejects_fake_quote_on_duplicate_card() -> None:
    request = GenerateCardsRequest(source_text=_SOURCE_TEXT)
    cards = [
        _card(front="问题 A"),
        _card(front="  问题   a  ", source_quote="不存在的原文"),
    ]

    with pytest.raises(ValidationError):
        GenerateCardsResult.from_request(request, cards=cards, provider="mock")


def test_result_uses_request_limit_when_override_is_none() -> None:
    request = GenerateCardsRequest(source_text=_SOURCE_TEXT, max_cards=1)
    cards = [_card(front="问题 A"), _card(front="问题 B")]

    with pytest.raises(ValidationError):
        GenerateCardsResult.from_request(
            request, cards=cards, provider="mock", max_cards=None
        )


@pytest.mark.parametrize(("max_cards", "card_count"), [(1, 1), (10, 10)])
def test_result_accepts_valid_max_cards_override(max_cards: int, card_count: int) -> None:
    request = GenerateCardsRequest(source_text=_SOURCE_TEXT)
    cards = [_card(front=f"问题 {index}") for index in range(card_count)]

    result = GenerateCardsResult.from_request(
        request, cards=cards, provider="mock", max_cards=max_cards
    )

    assert len(result.cards) == card_count


@pytest.mark.parametrize("max_cards", [0, -1, 11, True, False])
def test_result_rejects_invalid_max_cards_override(max_cards: int) -> None:
    request = GenerateCardsRequest(source_text=_SOURCE_TEXT)

    with pytest.raises(ValueError):
        GenerateCardsResult.from_request(
            request, cards=[_card()], provider="mock", max_cards=max_cards
        )


def test_result_does_not_accept_cards_when_override_is_zero() -> None:
    request = GenerateCardsRequest(source_text=_SOURCE_TEXT, max_cards=1)
    cards = [_card(front=f"问题 {index}") for index in range(3)]

    with pytest.raises(ValueError):
        GenerateCardsResult.from_request(
            request, cards=cards, provider="mock", max_cards=0
        )


def test_result_override_cannot_exceed_request_limit() -> None:
    request = GenerateCardsRequest(source_text=_SOURCE_TEXT, max_cards=1)
    cards = [_card(front=f"问题 {index}") for index in range(2)]

    with pytest.raises(ValidationError):
        GenerateCardsResult.from_request(
            request, cards=cards, provider="mock", max_cards=10
        )
