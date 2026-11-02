from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from app.domain.cards import CardDraft


class LLMCardsPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cards: list[CardDraft] = Field(min_length=1)


class ChatMessagePayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    content: str | None = None


class ChatChoicePayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    message: ChatMessagePayload


class ChatCompletionPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    choices: list[ChatChoicePayload] = Field(min_length=1)
