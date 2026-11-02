from __future__ import annotations

import re
from collections.abc import Iterable
from enum import StrEnum
from typing import Annotated, Any, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationInfo,
    field_validator,
    model_validator,
)

_WHITESPACE_RE = re.compile(r"\s+")
_MAX_CARDS = 10
_MAX_TAGS = 5
_MAX_TAG_LENGTH = 32

Tag = Annotated[str, StringConstraints(min_length=1, max_length=_MAX_TAG_LENGTH)]


class Confidence(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


def _collapse_whitespace(value: str) -> str:
    return _WHITESPACE_RE.sub(" ", value).strip()


def _validate_max_cards_override(value: int | None) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= _MAX_CARDS:
        raise ValueError(f"max_cards 覆盖值必须是 1 到 {_MAX_CARDS} 的整数")
    return value


class CardDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    front: str = Field(min_length=1, max_length=500)
    back: str = Field(min_length=1, max_length=2000)
    tags: list[Tag] = Field(default_factory=list, max_length=_MAX_TAGS)
    source_quote: str | None = Field(default=None, max_length=1000)
    confidence: Confidence

    @field_validator("front", "back", mode="before")
    @classmethod
    def _trim_text(cls, value: Any) -> Any:
        return value.strip() if isinstance(value, str) else value

    @field_validator("tags", mode="before")
    @classmethod
    def _normalize_tags(cls, value: Any) -> Any:
        if not isinstance(value, list):
            return value
        normalized: list[str] = []
        seen: set[str] = set()
        for item in value:
            if not isinstance(item, str):
                return value
            tag = _collapse_whitespace(item)
            if not tag:
                continue
            key = tag.casefold()
            if key in seen:
                continue
            seen.add(key)
            normalized.append(tag)
        return normalized

    @field_validator("source_quote", mode="before")
    @classmethod
    def _normalize_source_quote(cls, value: Any) -> Any:
        if not isinstance(value, str):
            return value
        stripped = value.strip()
        return stripped or None


def _validate_source_quotes(cards: Iterable[CardDraft], source_text: str) -> None:
    normalized_source = _collapse_whitespace(source_text)
    for card in cards:
        if card.source_quote is None:
            continue
        if _collapse_whitespace(card.source_quote) not in normalized_source:
            raise ValueError("source_quote 必须来自 source_text")


class GenerateCardsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_text: str = Field(min_length=1, max_length=20000)
    max_cards: int = Field(default=_MAX_CARDS, ge=1, le=_MAX_CARDS)

    @field_validator("source_text", mode="before")
    @classmethod
    def _trim_source_text(cls, value: Any) -> Any:
        return value.strip() if isinstance(value, str) else value


class GenerateCardsResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cards: list[CardDraft] = Field(min_length=1)
    provider: str = Field(min_length=1)
    model: str | None = None

    @field_validator("provider", mode="before")
    @classmethod
    def _trim_provider(cls, value: Any) -> Any:
        return value.strip() if isinstance(value, str) else value

    @field_validator("model", mode="before")
    @classmethod
    def _normalize_model(cls, value: Any) -> Any:
        if not isinstance(value, str):
            return value
        stripped = value.strip()
        return stripped or None

    @model_validator(mode="after")
    def _deduplicate_and_limit_cards(self, info: ValidationInfo) -> Self:
        source_text = _source_text_from_context(info)
        if source_text is not None:
            _validate_source_quotes(self.cards, source_text)
        deduplicated: list[CardDraft] = []
        seen: set[str] = set()
        for card in self.cards:
            key = _collapse_whitespace(card.front).casefold()
            if key in seen:
                continue
            seen.add(key)
            deduplicated.append(card)
        self.cards = deduplicated
        max_cards = _max_cards_from_context(info)
        if max_cards is None:
            max_cards = _MAX_CARDS
        if len(self.cards) > max_cards:
            raise ValueError(f"卡片数量 {len(self.cards)} 超过上限 {max_cards}")
        return self

    @classmethod
    def from_request(
        cls,
        request: GenerateCardsRequest,
        *,
        cards: Iterable[CardDraft],
        provider: str,
        model: str | None = None,
        max_cards: int | None = None,
    ) -> Self:
        override = _validate_max_cards_override(max_cards)
        limit = request.max_cards if override is None else min(request.max_cards, override)
        return cls.model_validate(
            {"cards": list(cards), "provider": provider, "model": model},
            context={"max_cards": limit, "source_text": request.source_text},
        )


def _source_text_from_context(info: ValidationInfo) -> str | None:
    if info.context is None:
        return None
    candidate = info.context.get("source_text")
    return candidate if isinstance(candidate, str) else None


def _max_cards_from_context(info: ValidationInfo) -> int | None:
    if info.context is None:
        return None
    return _validate_max_cards_override(info.context.get("max_cards"))
