from __future__ import annotations

import pytest

from app.ai.mock import MockCardGenerator
from app.domain.cards import Confidence, GenerateCardsRequest


@pytest.mark.asyncio
async def test_mock_generator_is_deterministic_and_complete() -> None:
    generator = MockCardGenerator()
    request = GenerateCardsRequest(
        source_text="第一段第一句。第一段第二句。\n\n第二段内容！",
        max_cards=3,
    )

    first = await generator.generate(request)
    second = await generator.generate(request)

    assert first.model_dump() == second.model_dump()
    assert first.provider == "mock"
    assert first.model is None
    assert len(first.cards) == 3
    for card in first.cards:
        assert card.front
        assert card.back
        assert card.tags
        assert card.source_quote
        assert card.confidence in {Confidence.HIGH, Confidence.MEDIUM, Confidence.LOW}

    await generator.close()


@pytest.mark.asyncio
async def test_mock_generator_respects_max_cards() -> None:
    generator = MockCardGenerator()
    request = GenerateCardsRequest(source_text="一。二。三。", max_cards=2)

    result = await generator.generate(request)

    assert len(result.cards) == 2

    await generator.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("source_text", ["短", "只有一个很短的句子。", "。。。"])
async def test_mock_generator_always_returns_at_least_one_card(source_text: str) -> None:
    generator = MockCardGenerator()

    result = await generator.generate(GenerateCardsRequest(source_text=source_text))

    assert len(result.cards) >= 1
    assert result.cards[0].back

    await generator.close()


@pytest.mark.asyncio
async def test_mock_generator_close_is_repeatable() -> None:
    generator = MockCardGenerator()

    await generator.close()
    await generator.close()
