"""Provider-neutral interfaces for the agent loop.

Each provider owns its own conversation state (`Conversation`) so it can keep the exact message
shapes its API needs — e.g. Anthropic responses are appended back verbatim, which preserves
thinking blocks between tool calls — while the loop only sees `LLMTurn`s.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from helix.agent.tools import ToolSpec


class LLMError(Exception):
    """Base class for provider failures."""


class TransientLLMError(LLMError):
    """Retryable: rate limits, overloads, 5xx, timeouts, connection errors."""

    def __init__(self, message: str, retry_after_s: float | None = None) -> None:
        super().__init__(message)
        self.retry_after_s = retry_after_s


def retry_after_from(exc: Exception) -> float | None:
    """Read a `retry-after` header (seconds) from an SDK HTTP error, if present."""
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    if headers is None:
        return None
    value = headers.get("retry-after")
    try:
        return min(float(value), 60.0) if value is not None else None
    except ValueError:
        return None


class FatalLLMError(LLMError):
    """Not retryable: auth failures, bad requests, refusals, truncated output."""


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any] | None
    parse_error: str | None = None  # set when the model emitted unparseable JSON arguments


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0


@dataclass(frozen=True)
class LLMTurn:
    text: str
    tool_calls: list[ToolCall]
    stop_reason: str
    usage: Usage = field(default_factory=Usage)


@dataclass(frozen=True)
class ToolResult:
    call_id: str
    content: str
    is_error: bool = False


class Conversation(ABC):
    @abstractmethod
    async def next_turn(self) -> LLMTurn: ...

    @abstractmethod
    def add_tool_results(self, results: list[ToolResult]) -> None: ...

    @abstractmethod
    def add_user_message(self, text: str) -> None: ...


class LLMProvider(ABC):
    name: str
    model: str

    @abstractmethod
    def start(self, system: str, user: str, tools: list[ToolSpec]) -> Conversation: ...
