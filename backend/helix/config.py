"""Application settings, loaded from environment variables (and an optional .env file)."""

from __future__ import annotations

from enum import StrEnum
from functools import lru_cache
from typing import Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import Field, model_validator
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

    # Accepts postgres://, postgresql:// or postgresql+asyncpg:// URLs (e.g. Neon's DATABASE_URL);
    # see `async_database_url`.
    database_url: str = "postgresql+asyncpg://helix:helix@localhost:5432/helix"
    # Set when DATABASE_URL goes through PgBouncer in transaction mode (Neon "-pooler" hosts are
    # detected automatically): disables asyncpg's prepared-statement cache and connection reuse.
    db_pgbouncer: bool | None = None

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
    agent_max_run_s: float = Field(default=600.0, ge=10.0)  # active wall-clock cap per run
    agent_retry_max_delay_s: float = Field(default=60.0, ge=0.0)
    llm_timeout_s: float = Field(default=180.0, ge=5.0)

    # Worker / job queue. Leases are kept alive by a heartbeat (every lease/3 seconds), so the
    # lease only needs to outlive one missed heartbeat, not the slowest possible LLM call.
    job_lease_s: float = Field(default=60.0, ge=5.0)
    job_retry_backoff_s: float = Field(default=5.0, ge=0.0)
    worker_poll_interval_s: float = Field(default=1.0, gt=0.0)
    worker_concurrency: int = Field(default=2, ge=1, le=32)

    # Remediation policy: actions at or below this risk auto-execute; above need approval.
    auto_execute_max_risk: Risk = Risk.LOW
    max_auto_actions_per_incident: int = Field(default=1, ge=0, le=10)

    # Execution mode. "worker": long-running `helix-worker` processes drain the job queue.
    # "serverless": no worker; work advances in bounded slices via POST /api/tick (driven by the
    # UI while a run is active, plus a cron backstop). Live updates then poll Postgres instead of
    # LISTEN/NOTIFY, which pooled serverless connections don't support.
    execution_mode: Literal["worker", "serverless"] = "worker"
    slice_budget_s: float = Field(default=60.0, ge=5.0)  # max work per /api/tick invocation
    stream_max_s: float = Field(default=0.0, ge=0.0)  # 0 = unlimited; >0 closes SSE (serverless)
    cron_secret: str | None = None

    # Public demo mode: anonymous visitors, so every abuse lever is capped.
    public_mode: bool = False
    session_secret: str | None = None  # signs the visitor cookie; required in public mode
    trust_proxy_headers: bool = False  # use X-Forwarded-For / X-Real-IP for the client IP
    limit_incidents_per_visitor_per_hour: int = Field(default=6, ge=1)
    limit_incidents_per_ip_per_hour: int = Field(default=12, ge=1)
    limit_runs_per_incident: int = Field(default=3, ge=1)
    limit_open_incidents_per_visitor: int = Field(default=3, ge=1)
    daily_run_budget: int = Field(default=150, ge=1)  # LLM runs/day across all visitors
    daily_token_budget: int = Field(default=2_000_000, ge=1_000)

    cors_origins: str = "http://localhost:3000"
    api_host: str = "127.0.0.1"  # `helix-api` bind address; containers set 0.0.0.0 explicitly
    log_level: str = "INFO"
    log_json: bool = True
    otel_service_name: str = "helix"
    otel_exporter_otlp_endpoint: str | None = None
    otel_console: bool = False

    @model_validator(mode="after")
    def _check_public_mode(self) -> Settings:
        if self.public_mode and not self.session_secret:
            raise ValueError("SESSION_SECRET is required when PUBLIC_MODE=true")
        return self

    @property
    def async_database_url(self) -> str:
        """Normalise provider URLs for SQLAlchemy + asyncpg (scheme, sslmode -> ssl)."""
        url = self.database_url
        for prefix in ("postgres://", "postgresql://"):
            if url.startswith(prefix):
                url = "postgresql+asyncpg://" + url[len(prefix) :]
        parts = urlsplit(url)
        query = []
        for key, value in parse_qsl(parts.query):
            if key == "sslmode":
                query.append(("ssl", value))
            elif key in ("channel_binding", "options"):
                continue  # libpq-only parameters asyncpg doesn't accept
            else:
                query.append((key, value))
        return urlunsplit(parts._replace(query=urlencode(query)))

    @property
    def uses_pgbouncer(self) -> bool:
        if self.db_pgbouncer is not None:
            return self.db_pgbouncer
        return "-pooler." in (urlsplit(self.async_database_url).hostname or "")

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
