"""Typed application settings loaded from environment variables (and an optional .env file)."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

LLMProviderSetting = Literal["auto", "anthropic", "gemini", "none"]
Effort = Literal["low", "medium", "high", "xhigh", "max"]


class Settings(BaseSettings):
    """All runtime configuration. Secrets are ``SecretStr`` so they never appear in logs/reprs."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    environment: Literal["development", "production", "test"] = "development"
    log_level: str = "INFO"
    allowed_hosts: str = Field(default="*", description="Comma-separated Host header allow-list.")

    # GenAI providers
    llm_provider: LLMProviderSetting = "auto"
    anthropic_api_key: SecretStr | None = None
    anthropic_model: str = "claude-opus-5-5"
    anthropic_effort: Effort = "low"
    gemini_api_key: SecretStr | None = Field(
        default=None, validation_alias=AliasChoices("GEMINI_API_KEY", "GOOGLE_API_KEY")
    )
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_fallback_model: str | None = Field(
        default="gemini-3.1-flash-lite",
        description="Tried once when the main Gemini model fails; blank disables it.",
    )
    llm_timeout_seconds: float = Field(default=60.0, gt=0, le=300)

    # Upstream data + caching
    http_timeout_seconds: float = Field(default=10.0, gt=0, le=60)
    air_cache_ttl_seconds: int = Field(default=900, gt=0)
    geocode_cache_ttl_seconds: int = Field(default=86_400, gt=0)
    plan_cache_ttl_seconds: int = Field(default=1_800, gt=0)

    # Abuse protection
    rate_limit_per_minute: int = Field(default=60, gt=0)
    genai_rate_limit_per_minute: int = Field(default=8, gt=0)
    max_body_bytes: int = Field(default=16_384, gt=0)

    @property
    def allowed_host_list(self) -> list[str]:
        hosts = [host.strip() for host in self.allowed_hosts.split(",") if host.strip()]
        return hosts or ["*"]

    @property
    def is_production(self) -> bool:
        return self.environment == "production"


@lru_cache
def get_settings() -> Settings:
    return Settings()
