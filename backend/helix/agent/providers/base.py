"""Provider-neutral interfaces for the agent loop.

Each provider owns its own conversation state (`Conversation`) so it can keep the exact message
shapes its API needs — e.g. Anthropic responses are appended back verbatim, which preserves
thinking blocks between tool calls — while the loop only sees `LLMTurn`s.
"""

from __future__ import annotations

import math
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

from helix.agent.tools import ToolSpec


class LLMError(Exception):
    """Base class for provider failures."""


class TransientLLMError(LLMError):
    """Retryable: rate limits, overloads, 5xx, timeouts, connection errors."""

    def __init__(self, message: str, retry_after_s: float | None = None) -> None:
        super().__init__(message)
        self.retry_after_s = retry_after_s


def retry_after_from(exc: Exception, cap_s: float = 60.0) -> float | None:
    """Read a `retry-after` header from an SDK HTTP error: delta-seconds or an HTTP-date.

    Negative, NaN or unparseable values are ignored; the result is clamped to [0, cap_s].
    """
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    if headers is None:
        return None
    value = headers.get("retry-after")
    if value is None:
        return None
    seconds: float | None
    try:
        seconds = float(value)
    except ValueError:
        try:
            when = parsedate_to_datetime(value)
        except (TypeError, ValueError):
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=UTC)
        seconds = (when - datetime.now(UTC)).total_seconds()
    if not math.isfinite(seconds):
        return None
    return min(max(seconds, 0.0), cap_s)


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
    served_by: str | None = None  # model that actually produced the turn (e.g. after a fallback)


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

    @abstractmethod
    def dump(self) -> dict[str, Any]:
        """JSON-serialisable state, so a run can resume in another process (serverless)."""


class LLMProvider(ABC):
    name: str
    model: str
    max_output_tokens: int = 0  # used by the loop's pre-call budget check

    @abstractmethod
    def start(self, system: str, user: str, tools: list[ToolSpec]) -> Conversation: ...

    @abstractmethod
    def resume(self, system: str, tools: list[ToolSpec], state: dict[str, Any]) -> Conversation:
        """Rebuild a conversation from `Conversation.dump()`."""
