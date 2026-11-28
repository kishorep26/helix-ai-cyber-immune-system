"""Build the configured LLM provider."""

from __future__ import annotations

from helix.agent.providers.base import LLMProvider
from helix.config import ProviderName, Settings


def build_provider(settings: Settings, override: str | None = None) -> LLMProvider:
    name = ProviderName(override) if override else settings.resolved_provider()
    if name == ProviderName.ANTHROPIC:
        from helix.agent.providers.anthropic_provider import AnthropicProvider

        return AnthropicProvider(
            settings.anthropic_api_key,
            settings.anthropic_model,
            settings.anthropic_effort,
            timeout_s=settings.llm_timeout_s,
        )
    if name == ProviderName.OPENAI_COMPAT:
        from helix.agent.providers.openai_compat import OpenAICompatProvider

        key = settings.openai_compat_api_key or settings.groq_api_key
        if not key:
            raise ValueError("OPENAI_COMPAT_API_KEY or GROQ_API_KEY is required")
        return OpenAICompatProvider(
            key,
            settings.openai_compat_base_url,
            settings.openai_compat_model,
            timeout_s=settings.llm_timeout_s,
        )
    from helix.agent.providers.fake import FakeProvider

    return FakeProvider()
