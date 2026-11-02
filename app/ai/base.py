from __future__ import annotations

from typing import Protocol

from app.domain.cards import GenerateCardsRequest, GenerateCardsResult


class CardGenerationError(Exception):
    pass


class CardGenerationTimeout(CardGenerationError):
    pass


class CardGenerationValidationError(CardGenerationError):
    pass


class CardGenerationProviderError(CardGenerationError):
    pass


class CardGenerator(Protocol):
    async def generate(self, request: GenerateCardsRequest) -> GenerateCardsResult: ...

    async def close(self) -> None: ...
