"""Anthropic Claude provider (default).

Uses the Messages API with client-side tools in a hand-written loop. Notes:
- The full `response.content` is appended back to the history on every turn so thinking blocks
  are preserved between tool calls (Claude Opus 5.5 always thinks; effort controls depth).
- Top-level automatic prompt caching caches the growing prefix (tools + system + history).
- Server-side refusal fallbacks are enabled (`fallbacks="default"`).
- SDK retries are disabled (`max_retries=0`); the agent loop owns retries so they are traced.
"""

from __future__ import annotations

from typing import Any, cast

import anthropic

from helix.agent.providers.base import (
    Conversation,
    FatalLLMError,
    LLMProvider,
    LLMTurn,
    ToolCall,
    ToolResult,
    TransientLLMError,
    Usage,
    retry_after_from,
)
from helix.agent.tools import ToolSpec

_TRANSIENT = (
    anthropic.RateLimitError,
    anthropic.OverloadedError,
    anthropic.InternalServerError,
    anthropic.ServiceUnavailableError,
    anthropic.APITimeoutError,
    anthropic.APIConnectionError,
)
FALLBACK_BETA = "server-side-fallback-2026-07-01"


class AnthropicConversation(Conversation):
    def __init__(
        self,
        client: anthropic.AsyncAnthropic,
        model: str,
        effort: str,
        system: str,
        user: str,
        tools: list[ToolSpec],
    ) -> None:
        self.client = client
        self.model = model
        self.effort = effort
        self.system = system
        self.tools = [
            {"name": t.name, "description": t.description, "input_schema": t.json_schema()}
            for t in tools
        ]
        self.messages: list[dict[str, Any]] = [{"role": "user", "content": user}]

    async def next_turn(self) -> LLMTurn:
        try:
            response = await self.client.beta.messages.create(
                model=self.model,
                max_tokens=16000,
                system=self.system,
                tools=cast(Any, self.tools),
                messages=cast(Any, self.messages),
                output_config={"effort": cast(Any, self.effort)},
                cache_control={"type": "ephemeral"},
                betas=[FALLBACK_BETA],
                fallbacks="default",
            )
        except _TRANSIENT as exc:
            raise TransientLLMError(f"{type(exc).__name__}: {exc}", retry_after_from(exc)) from exc
        except anthropic.APIStatusError as exc:
            if exc.status_code >= 500:
                raise TransientLLMError(f"{type(exc).__name__}: {exc}") from exc
            raise FatalLLMError(f"{type(exc).__name__}: {exc}") from exc

        if response.stop_reason == "refusal":
            details = response.stop_details
            category = getattr(details, "category", None) if details else None
            raise FatalLLMError(f"model declined the request (category={category})")
        if response.stop_reason == "max_tokens":
            raise FatalLLMError("response truncated at max_tokens")

        # Preserve the whole assistant turn (thinking + text + tool_use) verbatim.
        self.messages.append({"role": "assistant", "content": response.content})

        text_parts: list[str] = []
        calls: list[ToolCall] = []
        for block in response.content:
            if block.type == "text":
                text_parts.append(block.text)
            elif block.type == "tool_use":
                args = block.input if isinstance(block.input, dict) else None
                calls.append(
                    ToolCall(
                        block.id,
                        block.name,
                        cast(dict[str, Any] | None, args),
                        None if args is not None else "tool input was not a JSON object",
                    )
                )
        u = response.usage
        input_tokens = (
            u.input_tokens + (u.cache_creation_input_tokens or 0) + (u.cache_read_input_tokens or 0)
        )
        return LLMTurn(
            text="\n".join(text_parts),
            tool_calls=calls,
            stop_reason=str(response.stop_reason),
            usage=Usage(input_tokens, u.output_tokens),
        )

    def add_tool_results(self, results: list[ToolResult]) -> None:
        # All results for one assistant turn go back in a single user message.
        self.messages.append(
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": r.call_id,
                        "content": r.content,
                        "is_error": r.is_error,
                    }
                    for r in results
                ],
            }
        )

    def add_user_message(self, text: str) -> None:
        self.messages.append({"role": "user", "content": text})


class AnthropicProvider(LLMProvider):
    name = "anthropic"

    def __init__(
        self,
        api_key: str | None,
        model: str,
        effort: str = "medium",
        client: anthropic.AsyncAnthropic | None = None,
    ) -> None:
        self.model = model
        self.effort = effort
        self.client = client or anthropic.AsyncAnthropic(
            api_key=api_key, max_retries=0, timeout=120.0
        )

    def start(self, system: str, user: str, tools: list[ToolSpec]) -> Conversation:
        return AnthropicConversation(self.client, self.model, self.effort, system, user, tools)
