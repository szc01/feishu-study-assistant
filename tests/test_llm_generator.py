from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

import httpx
import pytest
from pydantic import SecretStr

from app.ai.base import (
    CardGenerationProviderError,
    CardGenerationTimeout,
    CardGenerationValidationError,
)
from app.ai.openai_compatible import OpenAICompatibleCardGenerator
from app.ai.prompts import REPAIR_PROMPT
from app.domain.cards import GenerateCardsRequest

_API_KEY = "sk-test-secret-key"
_SOURCE_TEXT = "FSRS 是一种间隔重复算法。它根据记忆稳定性安排复习。"
_MODEL_OUTPUT_MARKER = "MODEL-OUTPUT-MUST-NOT-LEAK"
_FAKE_QUOTE = "FSRS 是一种模糊匹配算法。"


def _card_payload(front: str = "FSRS 是什么？") -> dict[str, object]:
    return {
        "front": front,
        "back": "一种间隔重复算法。",
        "tags": ["FSRS", "复习"],
        "source_quote": "FSRS 是一种间隔重复算法。",
        "confidence": "high",
    }


def _valid_payload() -> dict[str, object]:
    return {"cards": [_card_payload()]}


def _fake_quote_payload() -> dict[str, object]:
    card = _card_payload()
    card["source_quote"] = _FAKE_QUOTE
    return {"cards": [card]}


def _completion(content: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={"choices": [{"message": {"role": "assistant", "content": content}}]},
    )


def _json_completion(payload: dict[str, object] | None = None) -> httpx.Response:
    return _completion(json.dumps(payload or _valid_payload(), ensure_ascii=False))


class RecordingSleep:
    def __init__(self) -> None:
        self.delays: list[float] = []

    async def __call__(self, delay: float) -> None:
        self.delays.append(delay)


def _make_generator(
    handler: Callable[[httpx.Request], Awaitable[httpx.Response]],
    *,
    base_url: str = "https://llm.example.test/v1",
    max_retries: int = 2,
    max_cards: int = 10,
    sleep: RecordingSleep | None = None,
) -> OpenAICompatibleCardGenerator:
    return OpenAICompatibleCardGenerator(
        base_url=base_url,
        api_key=SecretStr(_API_KEY),
        model="test-model",
        timeout_seconds=5,
        max_retries=max_retries,
        max_cards=max_cards,
        transport=httpx.MockTransport(handler),
        sleep=sleep or RecordingSleep(),
        retry_delay_seconds=0.5,
    )


@asynccontextmanager
async def _open_generator(
    handler: Callable[[httpx.Request], Awaitable[httpx.Response]],
    *,
    base_url: str = "https://llm.example.test/v1",
    max_retries: int = 2,
    max_cards: int = 10,
    sleep: RecordingSleep | None = None,
) -> AsyncIterator[OpenAICompatibleCardGenerator]:
    generator = _make_generator(
        handler,
        base_url=base_url,
        max_retries=max_retries,
        max_cards=max_cards,
        sleep=sleep,
    )
    try:
        yield generator
    finally:
        await generator.close()


@pytest.mark.asyncio
async def test_llm_generator_parses_valid_json_and_builds_request() -> None:
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return _json_completion()

    async with _open_generator(handler) as generator:
        result = await generator.generate(GenerateCardsRequest(source_text=_SOURCE_TEXT))

    assert result.provider == "llm"
    assert result.model == "test-model"
    assert [card.front for card in result.cards] == ["FSRS 是什么？"]
    assert result.cards[0].tags == ["FSRS", "复习"]
    assert len(requests) == 1

    request = requests[0]
    assert request.method == "POST"
    assert str(request.url) == "https://llm.example.test/v1/chat/completions"
    assert request.headers["authorization"] == f"Bearer {_API_KEY}"
    assert request.extensions["timeout"]["read"] == 5.0
    body = json.loads(request.content)
    assert set(body) == {"model", "messages", "temperature"}
    assert body["model"] == "test-model"
    assert body["temperature"] == 0.2
    assert body["messages"][0]["role"] == "system"
    assert "不可信数据" in body["messages"][0]["content"]
    assert "只输出 JSON" in body["messages"][0]["content"]
    assert body["messages"][1]["role"] == "user"
    assert _SOURCE_TEXT in body["messages"][1]["content"]
    assert "最多 10 张" in body["messages"][1]["content"]


@pytest.mark.asyncio
async def test_llm_generator_parses_fenced_json() -> None:
    fenced = "```json\n" + json.dumps(_valid_payload(), ensure_ascii=False) + "\n```"

    async def handler(request: httpx.Request) -> httpx.Response:
        return _completion(fenced)

    async with _open_generator(handler) as generator:
        result = await generator.generate(GenerateCardsRequest(source_text=_SOURCE_TEXT))

    assert len(result.cards) == 1


@pytest.mark.asyncio
async def test_llm_generator_repairs_invalid_json_once() -> None:
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return _completion(f"这不是 JSON：{_MODEL_OUTPUT_MARKER}")

    async with _open_generator(handler) as generator:
        with pytest.raises(CardGenerationValidationError) as exc_info:
            await generator.generate(GenerateCardsRequest(source_text=_SOURCE_TEXT))

    assert len(requests) == 2
    repair_body = json.loads(requests[1].content)
    assert repair_body["messages"][-1] == {"role": "user", "content": REPAIR_PROMPT}
    assert all(message["role"] != "assistant" for message in repair_body["messages"])
    assert _API_KEY not in str(exc_info.value)
    assert _SOURCE_TEXT not in str(exc_info.value)
    assert _MODEL_OUTPUT_MARKER not in str(exc_info.value)


@pytest.mark.asyncio
async def test_llm_generator_repairs_and_recovers() -> None:
    responses = [
        _completion(f"这不是 JSON：{_MODEL_OUTPUT_MARKER}"),
        _json_completion(),
    ]

    async def handler(request: httpx.Request) -> httpx.Response:
        return responses.pop(0)

    async with _open_generator(handler) as generator:
        result = await generator.generate(GenerateCardsRequest(source_text=_SOURCE_TEXT))

    assert len(result.cards) == 1
    assert responses == []


@pytest.mark.asyncio
async def test_llm_generator_repairs_source_quote_not_in_source_text() -> None:
    responses = [_json_completion(_fake_quote_payload()), _json_completion()]
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return responses.pop(0)

    async with _open_generator(handler) as generator:
        result = await generator.generate(GenerateCardsRequest(source_text=_SOURCE_TEXT))

    assert len(requests) == 2
    assert len(result.cards) == 1
    assert result.cards[0].source_quote == "FSRS 是一种间隔重复算法。"


@pytest.mark.asyncio
async def test_llm_generator_rejects_persistent_fake_source_quote() -> None:
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return _json_completion(_fake_quote_payload())

    async with _open_generator(handler) as generator:
        with pytest.raises(CardGenerationValidationError) as exc_info:
            await generator.generate(GenerateCardsRequest(source_text=_SOURCE_TEXT))

    assert len(requests) == 2
    assert _FAKE_QUOTE not in str(exc_info.value)
    assert _SOURCE_TEXT not in str(exc_info.value)


@pytest.mark.asyncio
async def test_llm_generator_normalizes_trailing_slash_in_base_url() -> None:
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return _json_completion()

    async with _open_generator(handler, base_url="https://llm.example.test/v1/") as generator:
        await generator.generate(GenerateCardsRequest(source_text=_SOURCE_TEXT))

    assert str(requests[0].url) == "https://llm.example.test/v1/chat/completions"


@pytest.mark.asyncio
async def test_llm_generator_repairs_empty_content_once() -> None:
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return _completion("   ")

    async with _open_generator(handler) as generator:
        with pytest.raises(CardGenerationValidationError):
            await generator.generate(GenerateCardsRequest(source_text=_SOURCE_TEXT))

    assert len(requests) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        {"cards": [{"front": "问题", "tags": [], "confidence": "high"}]},
        {"cards": [{"front": "问题", "back": "答案", "confidence": "certain"}]},
    ],
)
async def test_llm_generator_rejects_invalid_card_fields(payload: dict[str, object]) -> None:
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return _json_completion(payload)

    async with _open_generator(handler) as generator:
        with pytest.raises(CardGenerationValidationError):
            await generator.generate(GenerateCardsRequest(source_text=_SOURCE_TEXT))

    assert len(requests) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("status_code", [429, 502])
async def test_llm_generator_retries_retryable_status_codes(status_code: int) -> None:
    requests: list[httpx.Request] = []
    sleep = RecordingSleep()

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(status_code)
        return _json_completion()

    async with _open_generator(handler, sleep=sleep) as generator:
        result = await generator.generate(GenerateCardsRequest(source_text=_SOURCE_TEXT))

    assert len(result.cards) == 1
    assert len(requests) == 2
    assert sleep.delays == [0.5]


@pytest.mark.asyncio
async def test_llm_generator_does_not_retry_non_retryable_client_error() -> None:
    requests: list[httpx.Request] = []
    sleep = RecordingSleep()

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(400, text=f"{_API_KEY} {_SOURCE_TEXT}")

    async with _open_generator(handler, sleep=sleep) as generator:
        with pytest.raises(CardGenerationProviderError) as exc_info:
            await generator.generate(GenerateCardsRequest(source_text=_SOURCE_TEXT))

    assert len(requests) == 1
    assert sleep.delays == []
    assert _API_KEY not in str(exc_info.value)
    assert _SOURCE_TEXT not in str(exc_info.value)


@pytest.mark.asyncio
async def test_llm_generator_timeout_raises_typed_error() -> None:
    requests: list[httpx.Request] = []
    sleep = RecordingSleep()

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        raise httpx.ReadTimeout("timed out", request=request)

    async with _open_generator(handler, sleep=sleep) as generator:
        with pytest.raises(CardGenerationTimeout) as exc_info:
            await generator.generate(GenerateCardsRequest(source_text=_SOURCE_TEXT))

    assert len(requests) == 3
    assert sleep.delays == [0.5, 1.0]
    assert _API_KEY not in str(exc_info.value)
    assert _SOURCE_TEXT not in str(exc_info.value)


@pytest.mark.asyncio
async def test_llm_generator_exhausted_server_errors_raise_provider_error() -> None:
    requests: list[httpx.Request] = []
    sleep = RecordingSleep()

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(503)

    async with _open_generator(handler, sleep=sleep) as generator:
        with pytest.raises(CardGenerationProviderError):
            await generator.generate(GenerateCardsRequest(source_text=_SOURCE_TEXT))

    assert len(requests) == 3
    assert sleep.delays == [0.5, 1.0]


@pytest.mark.asyncio
async def test_llm_generator_network_errors_raise_provider_error() -> None:
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        raise httpx.ConnectError("connection failed", request=request)

    async with _open_generator(handler, max_retries=1) as generator:
        with pytest.raises(CardGenerationProviderError):
            await generator.generate(GenerateCardsRequest(source_text=_SOURCE_TEXT))

    assert len(requests) == 2


@pytest.mark.asyncio
async def test_llm_generator_exhausted_408_raises_timeout() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(408)

    async with _open_generator(handler) as generator:
        with pytest.raises(CardGenerationTimeout):
            await generator.generate(GenerateCardsRequest(source_text=_SOURCE_TEXT))


@pytest.mark.asyncio
async def test_llm_generator_rejects_malformed_provider_envelope() -> None:
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"choices": []})

    async with _open_generator(handler) as generator:
        with pytest.raises(CardGenerationProviderError):
            await generator.generate(GenerateCardsRequest(source_text=_SOURCE_TEXT))

    assert len(requests) == 1


@pytest.mark.asyncio
async def test_llm_generator_never_truncates_excess_cards() -> None:
    payload = {"cards": [_card_payload(f"问题 {index}") for index in range(3)]}
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return _json_completion(payload)

    request = GenerateCardsRequest(source_text=_SOURCE_TEXT, max_cards=2)
    async with _open_generator(handler) as generator:
        with pytest.raises(CardGenerationValidationError):
            await generator.generate(request)

    assert len(requests) == 2


@pytest.mark.asyncio
async def test_llm_generator_honors_configured_max_cards() -> None:
    payload = {"cards": [_card_payload(f"问题 {index}") for index in range(2)]}
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return _json_completion(payload)

    async with _open_generator(handler, max_cards=1) as generator:
        with pytest.raises(CardGenerationValidationError):
            await generator.generate(GenerateCardsRequest(source_text=_SOURCE_TEXT))

    body = json.loads(requests[0].content)
    assert "最多 1 张" in body["messages"][1]["content"]
    assert len(requests) == 2


@pytest.mark.asyncio
async def test_llm_retry_logs_do_not_leak_secret_or_source(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING)

    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text=f"{_API_KEY} {_SOURCE_TEXT} {_MODEL_OUTPUT_MARKER}")

    async with _open_generator(handler, max_retries=1) as generator:
        with pytest.raises(CardGenerationProviderError) as exc_info:
            await generator.generate(GenerateCardsRequest(source_text=_SOURCE_TEXT))

    combined = f"{exc_info.value}\n{caplog.text}"
    assert _API_KEY not in combined
    assert _SOURCE_TEXT not in combined
    assert _MODEL_OUTPUT_MARKER not in combined
    assert "Bearer" not in combined


@pytest.mark.asyncio
async def test_llm_generator_close_is_repeatable() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        return _json_completion()

    generator = _make_generator(handler)

    await generator.close()
    await generator.close()
