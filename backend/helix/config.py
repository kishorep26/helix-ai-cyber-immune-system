"""Application settings, loaded from environment variables (and an optional .env file)."""

from __future__ import annotations

from enum import StrEnum
from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class ProviderName(StrEnum):
    ANTHROPIC = "anthropic"
    OPENAI_COMPAT = "openai_compat"
    FAKE = "fake"


class Risk(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="", extra="ignore")

    database_url: str = "postgresql+asyncpg://helix:helix@localhost:5432/helix"

    # LLM provider selection. "auto" picks anthropic if ANTHROPIC_API_KEY is set,
    # then the OpenAI-compatible provider if OPENAI_COMPAT_API_KEY / GROQ_API_KEY is set,
    # and otherwise falls back to the deterministic fake provider (demo mode).
    llm_provider: str = "auto"
    anthropic_api_key: str | None = None
    anthropic_model: str = "claude-opus-5-5"
    anthropic_effort: str = "medium"
    openai_compat_api_key: str | None = None
    groq_api_key: str | None = None
    openai_compat_base_url: str = "https://api.groq.com/openai/v1"
    openai_compat_model: str = "openai/gpt-oss-120b"

    # Agent budgets
    agent_max_steps: int = Field(default=12, ge=1, le=50)
    agent_max_tokens_total: int = Field(default=120_000, ge=1_000)
    agent_llm_retries: int = Field(default=3, ge=0, le=10)
    agent_tool_timeout_s: float = 10.0

    # Worker / job queue. Leases are kept alive by a heartbeat (every lease/3 seconds), so the
    # lease only needs to outlive one missed heartbeat, not the slowest possible LLM call.
    job_lease_s: float = Field(default=60.0, ge=5.0)
    job_retry_backoff_s: float = Field(default=5.0, ge=0.0)
    worker_poll_interval_s: float = Field(default=1.0, gt=0.0)
    worker_concurrency: int = Field(default=2, ge=1, le=32)

    # Remediation policy: actions at or below this risk auto-execute; above need approval.
    auto_execute_max_risk: Risk = Risk.LOW

    cors_origins: str = "http://localhost:3000"
    log_level: str = "INFO"
    log_json: bool = True
    otel_service_name: str = "helix"
    otel_exporter_otlp_endpoint: str | None = None
    otel_console: bool = False

    def resolved_provider(self) -> ProviderName:
        if self.llm_provider != "auto":
            return ProviderName(self.llm_provider)
        if self.anthropic_api_key:
            return ProviderName.ANTHROPIC
        if self.openai_compat_api_key or self.groq_api_key:
            return ProviderName.OPENAI_COMPAT
        return ProviderName.FAKE


@lru_cache
def get_settings() -> Settings:
    return Settings()
