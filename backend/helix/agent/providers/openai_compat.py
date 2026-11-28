"""OpenAI-compatible Chat Completions provider (Groq by default; works with any compatible API)."""

from __future__ import annotations

import json
from typing import Any, cast

import openai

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

MAX_OUTPUT_TOKENS = 8192
_TRANSIENT = (
    openai.RateLimitError,
    openai.ConflictError,  # 409
    openai.InternalServerError,
    openai.APITimeoutError,
    openai.APIConnectionError,
)


class OpenAICompatConversation(Conversation):
    def __init__(
        self,
        client: openai.AsyncOpenAI,
        model: str,
        tools: list[ToolSpec],
        messages: list[dict[str, Any]],
    ) -> None:
        self.client = client
        self.model = model
        self.tools = [
            {
                "type": "function",
                "function": {
                    "name": t.name,
                    "description": t.description,
                    "parameters": t.json_schema(),
                },
            }
            for t in tools
        ]
        self.messages = messages

    def dump(self) -> dict[str, Any]:
        return {"messages": self.messages}

    async def next_turn(self) -> LLMTurn:
        try:
            response = await self.client.chat.completions.create(
                model=self.model,
                messages=cast(Any, self.messages),
                tools=cast(Any, self.tools),
                tool_choice="auto",
                max_completion_tokens=MAX_OUTPUT_TOKENS,
            )
        except _TRANSIENT as exc:
            raise TransientLLMError(f"{type(exc).__name__}: {exc}", retry_after_from(exc)) from exc
        except openai.BadRequestError as exc:
            # Some OpenAI-compatible hosts reject malformed tool calls with a 400
            # ("tool_use_failed"); the model can usually recover on a retry.
            if "tool_use_failed" in str(exc):
                raise TransientLLMError(f"BadRequestError: {exc}") from exc
            raise FatalLLMError(f"BadRequestError: {exc}") from exc
        except openai.APIStatusError as exc:
            if exc.status_code >= 500 or exc.status_code == 408:
                raise TransientLLMError(f"{type(exc).__name__}: {exc}") from exc
            raise FatalLLMError(f"{type(exc).__name__}: {exc}") from exc

        choice = response.choices[0]
        if choice.finish_reason == "length":
            raise FatalLLMError("response truncated at max tokens")
        message = choice.message
        calls: list[ToolCall] = []
        raw_calls: list[dict[str, Any]] = []
        for tc in message.tool_calls or []:
            if tc.type != "function":
                continue
            raw_calls.append(
                {
                    "id": tc.id,
                    "type": "function",
                    "function": {"name": tc.function.name, "arguments": tc.function.arguments},
                }
            )
            try:
                parsed = json.loads(tc.function.arguments or "{}")
                if not isinstance(parsed, dict):
                    raise ValueError("arguments must be a JSON object")
                calls.append(ToolCall(tc.id, tc.function.name, parsed))
            except (json.JSONDecodeError, ValueError) as exc:
                calls.append(ToolCall(tc.id, tc.function.name, None, f"invalid JSON: {exc}"))

        assistant: dict[str, Any] = {"role": "assistant", "content": message.content or ""}
        if raw_calls:
            assistant["tool_calls"] = raw_calls
        self.messages.append(assistant)

        usage = response.usage
        return LLMTurn(
            text=message.content or "",
            tool_calls=calls,
            stop_reason=str(choice.finish_reason),
            usage=Usage(
                usage.prompt_tokens if usage else 0, usage.completion_tokens if usage else 0
            ),
            served_by=response.model,
        )

    def add_tool_results(self, results: list[ToolResult]) -> None:
        for r in results:
            self.messages.append({"role": "tool", "tool_call_id": r.call_id, "content": r.content})

    def add_user_message(self, text: str) -> None:
        self.messages.append({"role": "user", "content": text})


class OpenAICompatProvider(LLMProvider):
    name = "openai_compat"

    def __init__(
        self,
        api_key: str,
        base_url: str,
        model: str,
        client: openai.AsyncOpenAI | None = None,
        timeout_s: float = 180.0,
    ) -> None:
        self.model = model
        self.max_output_tokens = MAX_OUTPUT_TOKENS
        self.client = client or openai.AsyncOpenAI(
            api_key=api_key, base_url=base_url, max_retries=0, timeout=timeout_s
        )

    def start(self, system: str, user: str, tools: list[ToolSpec]) -> Conversation:
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        return OpenAICompatConversation(self.client, self.model, tools, messages)

    def resume(self, system: str, tools: list[ToolSpec], state: dict[str, Any]) -> Conversation:
        return OpenAICompatConversation(self.client, self.model, tools, list(state["messages"]))
