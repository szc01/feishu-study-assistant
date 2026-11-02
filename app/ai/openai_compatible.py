from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Awaitable, Callable

import httpx
from pydantic import SecretStr, ValidationError

from app.ai.base import (
    CardGenerationProviderError,
    CardGenerationTimeout,
    CardGenerationValidationError,
)
from app.ai.prompts import REPAIR_PROMPT, SYSTEM_PROMPT, build_user_prompt
from app.ai.schemas import ChatCompletionPayload, LLMCardsPayload
from app.domain.cards import GenerateCardsRequest, GenerateCardsResult

logger = logging.getLogger(__name__)

_PROVIDER = "llm"
_DEFAULT_TEMPERATURE = 0.2
_RETRYABLE_STATUS_CODES = frozenset({408, 429, 500, 502, 503, 504})
_FENCED_JSON_RE = re.compile(
    r"^\s*```(?:json)?\s*\n?(?P<payload>.*?)\n?\s*```\s*$",
    re.IGNORECASE | re.DOTALL,
)


async def _default_sleep(delay: float) -> None:
    await asyncio.sleep(delay)


def _strip_code_fence(content: str) -> str:
    match = _FENCED_JSON_RE.match(content)
    return match.group("payload").strip() if match else content.strip()


class OpenAICompatibleCardGenerator:
    def __init__(
        self,
        *,
        base_url: str,
        api_key: SecretStr,
        model: str,
        timeout_seconds: float = 30.0,
        max_retries: int = 2,
        max_cards: int = 10,
        temperature: float = _DEFAULT_TEMPERATURE,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] | None = None,
        retry_delay_seconds: float = 0.5,
    ) -> None:
        self._endpoint = f"{base_url.rstrip('/')}/chat/completions"
        self._api_key = api_key
        self._model = model
        self._max_retries = max_retries
        self._max_cards = max_cards
        self._temperature = temperature
        self._sleep = sleep or _default_sleep
        self._retry_delay_seconds = retry_delay_seconds
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_seconds),
            transport=transport,
        )
        self._closed = False

    async def generate(self, request: GenerateCardsRequest) -> GenerateCardsResult:
        effective_max = min(request.max_cards, self._max_cards)
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": build_user_prompt(request, max_cards=effective_max)},
        ]
        try:
            content = await self._request_completion(messages)
            return self._parse_result(content, request, effective_max)
        except CardGenerationValidationError:
            repair_messages = [*messages, {"role": "user", "content": REPAIR_PROMPT}]
            repaired_content = await self._request_completion(repair_messages)
            return self._parse_result(repaired_content, request, effective_max)

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        await self._client.aclose()

    async def _request_completion(self, messages: list[dict[str, str]]) -> str:
        attempts = self._max_retries + 1
        headers = {"Authorization": f"Bearer {self._api_key.get_secret_value()}"}
        body = {
            "model": self._model,
            "messages": messages,
            "temperature": self._temperature,
        }

        for attempt in range(attempts):
            try:
                response = await self._client.post(self._endpoint, headers=headers, json=body)
            except httpx.TimeoutException:
                if attempt + 1 >= attempts:
                    raise CardGenerationTimeout("LLM 请求超时") from None
                logger.warning("LLM 请求超时，准备第 %s 次重试", attempt + 1)
                await self._wait_before_retry(attempt)
                continue
            except httpx.RequestError:
                if attempt + 1 >= attempts:
                    raise CardGenerationProviderError("LLM 网络请求失败") from None
                logger.warning("LLM 网络请求失败，准备第 %s 次重试", attempt + 1)
                await self._wait_before_retry(attempt)
                continue

            if response.status_code == httpx.codes.OK:
                return self._extract_content(response)

            retryable = response.status_code in _RETRYABLE_STATUS_CODES
            if retryable and attempt + 1 < attempts:
                logger.warning(
                    "LLM 返回状态码 %s，准备第 %s 次重试",
                    response.status_code,
                    attempt + 1,
                )
                await self._wait_before_retry(attempt)
                continue

            if response.status_code == httpx.codes.REQUEST_TIMEOUT:
                raise CardGenerationTimeout("LLM 请求超时") from None
            raise CardGenerationProviderError(
                f"LLM 返回异常状态码 {response.status_code}"
            ) from None

        raise CardGenerationProviderError("LLM 请求失败") from None

    async def _wait_before_retry(self, attempt: int) -> None:
        await self._sleep(self._retry_delay_seconds * (2**attempt))

    def _extract_content(self, response: httpx.Response) -> str:
        try:
            payload = ChatCompletionPayload.model_validate(response.json())
        except ValueError:
            raise CardGenerationProviderError("LLM 响应结构无效") from None

        content = payload.choices[0].message.content
        if content is None or not content.strip():
            raise CardGenerationValidationError("LLM 未返回可解析的卡片内容")
        return content

    def _parse_result(
        self,
        content: str,
        request: GenerateCardsRequest,
        max_cards: int,
    ) -> GenerateCardsResult:
        try:
            raw = json.loads(_strip_code_fence(content))
        except json.JSONDecodeError:
            raise CardGenerationValidationError("LLM 输出不是合法 JSON") from None

        try:
            payload = LLMCardsPayload.model_validate(raw)
            return GenerateCardsResult.from_request(
                request,
                cards=payload.cards,
                provider=_PROVIDER,
                model=self._model,
                max_cards=max_cards,
            )
        except ValidationError:
            raise CardGenerationValidationError("LLM 输出未通过卡片校验") from None
