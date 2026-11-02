from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.ai.factory import create_card_generator
from app.ai.mock import MockCardGenerator
from app.ai.openai_compatible import OpenAICompatibleCardGenerator
from app.config import Settings, get_settings
from app.domain.cards import GenerateCardsRequest, GenerateCardsResult
from app.factory import create_app


@pytest.fixture(autouse=True)
def _clear_llm_environment(
    temp_directory: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """清除 LLM 环境变量；依赖临时目录以确保 chdir 在目录清理前恢复。"""
    for name in (
        "CARD_GENERATOR_PROVIDER",
        "LLM_BASE_URL",
        "LLM_API_KEY",
        "LLM_MODEL",
        "LLM_TIMEOUT_SECONDS",
        "LLM_MAX_RETRIES",
        "LLM_MAX_CARDS",
    ):
        monkeypatch.delenv(name, raising=False)


class SpyCardGenerator:
    def __init__(self) -> None:
        self.closed = False
        self.close_calls = 0

    async def generate(self, request: GenerateCardsRequest) -> GenerateCardsResult:
        raise NotImplementedError

    async def close(self) -> None:
        self.closed = True
        self.close_calls += 1


def _settings(temp_directory: Path, **overrides: object) -> Settings:
    return Settings(
        _env_file=None,
        database_url=f"sqlite:///{(temp_directory / 'app.db').as_posix()}",
        **overrides,
    )


def test_defaults_enable_mock_without_llm_configuration() -> None:
    settings = Settings(_env_file=None, database_url="sqlite://")

    assert settings.card_generator_provider == "mock"
    assert settings.llm_base_url is None
    assert settings.llm_api_key is None
    assert settings.llm_model is None
    assert settings.llm_timeout_seconds == 30
    assert settings.llm_max_retries == 2
    assert settings.llm_max_cards == 10
    assert isinstance(create_card_generator(settings), MockCardGenerator)


def test_mock_provider_starts_without_llm_configuration(temp_directory: Path) -> None:
    settings = _settings(temp_directory, card_generator_provider="mock")

    application = create_app(settings)

    with TestClient(application):
        assert isinstance(application.state.card_generator, MockCardGenerator)


@pytest.mark.asyncio
async def test_factory_creates_openai_compatible_generator() -> None:
    settings = Settings(
        _env_file=None,
        database_url="sqlite://",
        card_generator_provider="llm",
        llm_base_url="https://llm.example.test/v1",
        llm_api_key="sk-test-secret",
        llm_model="test-model",
        llm_timeout_seconds=12,
        llm_max_retries=1,
        llm_max_cards=3,
    )

    generator = create_card_generator(settings)

    assert isinstance(generator, OpenAICompatibleCardGenerator)
    assert settings.llm_api_key is not None
    assert settings.llm_api_key.get_secret_value() == "sk-test-secret"
    await generator.close()


@pytest.mark.parametrize(
    "overrides",
    [
        {"llm_api_key": "sk-test", "llm_model": "test-model"},
        {"llm_base_url": "https://llm.example.test/v1", "llm_model": "test-model"},
        {"llm_base_url": "https://llm.example.test/v1", "llm_api_key": "sk-test"},
        {
            "llm_base_url": "https://llm.example.test/v1",
            "llm_api_key": "   ",
            "llm_model": "test-model",
        },
    ],
)
def test_llm_provider_requires_complete_configuration(overrides: dict[str, str]) -> None:
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            database_url="sqlite://",
            card_generator_provider="llm",
            **overrides,
        )


def _llm_settings(base_url: str) -> Settings:
    return Settings(
        _env_file=None,
        database_url="sqlite://",
        card_generator_provider="llm",
        llm_base_url=base_url,
        llm_api_key="sk-test",
        llm_model="test-model",
    )


@pytest.mark.parametrize(
    "base_url",
    [
        "https://api.example.com/v1",
        "http://localhost:11434/v1",
        "http://127.0.0.1:8000/v1",
        "https://llm.example.test/v1/",
    ],
)
def test_llm_provider_accepts_valid_base_urls(base_url: str) -> None:
    settings = _llm_settings(base_url)

    assert settings.llm_base_url == base_url


@pytest.mark.parametrize(
    "base_url",
    [
        "not-a-url",
        "ftp://example.com/v1",
        "file:///tmp/model",
        "https://user:password@example.com/v1",
        "https://example.com/v1?token=abc",
        "https://example.com/v1#fragment",
        "https://example.com/v 1",
        "https://example.com:abc/v1",
        "http:///v1",
    ],
)
def test_llm_provider_rejects_invalid_base_urls(base_url: str) -> None:
    with pytest.raises(ValidationError):
        _llm_settings(base_url)


def test_llm_base_url_validation_hides_url_secrets() -> None:
    with pytest.raises(ValidationError) as exc_info:
        _llm_settings("https://example.com/v1?token=super-secret")

    assert "super-secret" not in str(exc_info.value)


def test_invalid_base_url_rejected_even_with_mock_provider() -> None:
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            database_url="sqlite://",
            card_generator_provider="mock",
            llm_base_url="not-a-url",
        )


def test_llm_provider_refuses_startup_when_configuration_missing(
    temp_directory: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(temp_directory)
    monkeypatch.setenv("DATABASE_URL", "sqlite:///startup.db")
    monkeypatch.setenv("CARD_GENERATOR_PROVIDER", "llm")
    get_settings.cache_clear()

    with pytest.raises(ValidationError):
        create_app()


def test_blank_optional_llm_values_become_none() -> None:
    settings = Settings(
        _env_file=None,
        database_url="sqlite://",
        llm_base_url="   ",
        llm_api_key="   ",
        llm_model="  ",
    )

    assert settings.llm_base_url is None
    assert settings.llm_api_key is None
    assert settings.llm_model is None


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("llm_timeout_seconds", 0),
        ("llm_timeout_seconds", 121),
        ("llm_max_retries", -1),
        ("llm_max_retries", 4),
        ("llm_max_cards", 0),
        ("llm_max_cards", 11),
    ],
)
def test_settings_rejects_out_of_range_llm_values(field: str, value: int) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, database_url="sqlite://", **{field: value})


def test_settings_accepts_llm_boundary_values() -> None:
    settings = Settings(
        _env_file=None,
        database_url="sqlite://",
        llm_timeout_seconds=120,
        llm_max_retries=3,
        llm_max_cards=1,
    )

    assert settings.llm_timeout_seconds == 120
    assert settings.llm_max_retries == 3
    assert settings.llm_max_cards == 1


def test_settings_repr_does_not_expose_api_key() -> None:
    settings = Settings(
        _env_file=None,
        database_url="sqlite://",
        card_generator_provider="llm",
        llm_base_url="https://llm.example.test/v1",
        llm_api_key="sk-super-secret",
        llm_model="test-model",
    )

    assert "sk-super-secret" not in repr(settings)
    assert "sk-super-secret" not in str(settings)


def test_create_app_stores_and_closes_injected_generator(temp_directory: Path) -> None:
    settings = _settings(temp_directory)
    spy = SpyCardGenerator()

    application = create_app(settings, card_generator=spy)

    assert application.state.card_generator is spy
    with TestClient(application):
        assert spy.closed is False
    assert spy.closed is True
    assert spy.close_calls == 1
