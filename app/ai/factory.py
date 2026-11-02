from __future__ import annotations

from app.ai.base import CardGenerator
from app.ai.mock import MockCardGenerator
from app.ai.openai_compatible import OpenAICompatibleCardGenerator
from app.config import Settings


def create_card_generator(settings: Settings) -> CardGenerator:
    if settings.card_generator_provider == "mock":
        return MockCardGenerator()

    base_url = settings.llm_base_url
    api_key = settings.llm_api_key
    model = settings.llm_model
    if base_url is None or api_key is None or model is None:
        raise ValueError("provider=llm 时必须配置 LLM_BASE_URL、LLM_API_KEY 和 LLM_MODEL")
    return OpenAICompatibleCardGenerator(
        base_url=base_url,
        api_key=api_key,
        model=model,
        timeout_seconds=settings.llm_timeout_seconds,
        max_retries=settings.llm_max_retries,
        max_cards=settings.llm_max_cards,
    )
