from __future__ import annotations

from functools import lru_cache
from typing import Any, Literal, Self
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_LLM_BASE_URL_ERROR = (
    "LLM_BASE_URL 必须是合法的 HTTP(S) URL，且不能包含认证信息、查询参数或片段"
)


def _validate_llm_base_url(value: str) -> str:
    if any(character.isspace() for character in value):
        raise ValueError(_LLM_BASE_URL_ERROR)
    try:
        parsed = urlsplit(value)
        _ = parsed.port
    except ValueError:
        raise ValueError(_LLM_BASE_URL_ERROR) from None
    if parsed.scheme not in {"http", "https"}:
        raise ValueError(_LLM_BASE_URL_ERROR)
    if not parsed.netloc or parsed.hostname is None:
        raise ValueError(_LLM_BASE_URL_ERROR)
    if parsed.username is not None or parsed.password is not None:
        raise ValueError(_LLM_BASE_URL_ERROR)
    if "?" in value or "#" in value:
        raise ValueError(_LLM_BASE_URL_ERROR)
    return value


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        hide_input_in_errors=True,
    )

    app_env: Literal["development", "test", "production"] = "development"
    database_url: str = Field(min_length=1, description="SQLAlchemy 数据库连接字符串")
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    card_generator_provider: Literal["mock", "llm"] = "mock"
    llm_base_url: str | None = None
    llm_api_key: SecretStr | None = Field(default=None, repr=False)
    llm_model: str | None = None
    llm_timeout_seconds: float = Field(default=30.0, ge=1, le=120)
    llm_max_retries: int = Field(default=2, ge=0, le=3)
    llm_max_cards: int = Field(default=10, ge=1, le=10)
    feishu_enabled: bool = False
    feishu_app_id: str | None = None
    feishu_app_secret: SecretStr | None = Field(default=None, repr=False)

    @field_validator("database_url")
    @classmethod
    def _database_url_must_not_be_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("DATABASE_URL 不能为空")
        return value

    @field_validator("llm_base_url", "llm_model", "feishu_app_id", mode="before")
    @classmethod
    def _blank_optional_text_to_none(cls, value: Any) -> Any:
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return value

    @field_validator("llm_base_url", mode="after")
    @classmethod
    def _llm_base_url_must_be_http(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_llm_base_url(value)

    @field_validator("llm_api_key", "feishu_app_secret", mode="before")
    @classmethod
    def _normalize_secret(cls, value: Any) -> Any:
        if isinstance(value, SecretStr):
            secret = value.get_secret_value().strip()
            return SecretStr(secret) if secret else None
        if isinstance(value, str):
            secret = value.strip()
            return SecretStr(secret) if secret else None
        return value

    @model_validator(mode="after")
    def _require_llm_configuration(self) -> Self:
        if self.card_generator_provider != "llm":
            return self
        missing = [
            name
            for name, value in (
                ("LLM_BASE_URL", self.llm_base_url),
                ("LLM_API_KEY", self.llm_api_key),
                ("LLM_MODEL", self.llm_model),
            )
            if value is None
        ]
        if missing:
            raise ValueError(f"provider=llm 时必须配置：{', '.join(missing)}")
        return self

    @model_validator(mode="after")
    def _require_feishu_configuration(self) -> Self:
        if not self.feishu_enabled:
            return self
        missing = [
            name
            for name, value in (
                ("FEISHU_APP_ID", self.feishu_app_id),
                ("FEISHU_APP_SECRET", self.feishu_app_secret),
            )
            if value is None
        ]
        if missing:
            raise ValueError(f"FEISHU_ENABLED=true 时必须配置：{', '.join(missing)}")
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
