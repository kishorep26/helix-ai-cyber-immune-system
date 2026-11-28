"""Provider adapters exercised against realistic HTTP bodies via mock transports.

Both SDKs are built on httpx2, so httpx2.MockTransport stands in for the network."""

from __future__ import annotations

import json
from typing import Any

import anthropic
import httpx2
import openai
import pytest

from helix.agent.providers.anthropic_provider import AnthropicProvider
from helix.agent.providers.base import FatalLLMError, ToolResult, TransientLLMError
from helix.agent.providers.openai_compat import OpenAICompatProvider
from helix.agent.tools import TOOLS

TOOL_LIST = list(TOOLS.values())


def claude_message(content: list[dict[str, Any]], stop_reason: str, **extra: Any) -> dict[str, Any]:
    return {
        "id": "msg_01",
        "type": "message",
        "role": "assistant",
        "model": "claude-opus-5-5",
        "content": content,
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {
            "input_tokens": 120,
            "output_tokens": 30,
            "cache_creation_input_tokens": 0,
            "cache_read_input_tokens": 400,
        },
        **extra,
    }


def anthropic_provider(responses: list[httpx2.Response], seen: list[dict[str, Any]]):
    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(json.loads(request.content))
        return responses.pop(0)

    client = anthropic.AsyncAnthropic(
        api_key="test",
        max_retries=0,
        http_client=anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(handler)),
    )
    return AnthropicProvider("test", "claude-opus-5-5", "medium", client=client)


async def test_anthropic_tool_turn_and_thinking_replay() -> None:
    first = claude_message(
        [
            {"type": "thinking", "thinking": "Topology first.", "signature": "sig-abc"},
            {"type": "text", "text": "Checking topology."},
            {"type": "tool_use", "id": "toolu_1", "name": "get_service_topology", "input": {}},
        ],
        "tool_use",
    )
    second = claude_message([{"type": "text", "text": "done"}], "end_turn")
    seen: list[dict[str, Any]] = []
    provider = anthropic_provider(
        [httpx2.Response(200, json=first), httpx2.Response(200, json=second)], seen
    )
    conv = provider.start("system", "alert", TOOL_LIST)
    turn = await conv.next_turn()
    assert turn.tool_calls[0].name == "get_service_topology"
    assert turn.text == "Checking topology." and turn.served_by == "claude-opus-5-5"
    assert turn.usage.input_tokens == 520  # uncached + cache reads
    conv.add_tool_results([ToolResult("toolu_1", "{}", False)])
    await conv.next_turn()

    body = seen[0]
    assert body["model"] == "claude-opus-5-5"
    assert body["output_config"] == {"effort": "medium"}
    assert body["fallbacks"] == "default"
    assert body["cache_control"] == {"type": "ephemeral"}
    assert body["thinking"] == {"type": "adaptive", "display": "summarized"}
    assert body["max_tokens"] == 8192 and "temperature" not in body
    # The second request replays the assistant turn verbatim, thinking block included.
    replayed = seen[1]["messages"][1]["content"]
    assert replayed[0]["type"] == "thinking" and replayed[0]["signature"] == "sig-abc"
    results = seen[1]["messages"][2]["content"]
    assert results[0]["type"] == "tool_result" and results[0]["tool_use_id"] == "toolu_1"


async def test_anthropic_refusal_is_fatal() -> None:
    body = claude_message(
        [],
        "refusal",
        stop_details={"type": "refusal", "category": "cyber", "explanation": "declined"},
    )
    provider = anthropic_provider([httpx2.Response(200, json=body)], [])
    with pytest.raises(FatalLLMError, match="cyber"):
        await provider.start("s", "u", TOOL_LIST).next_turn()


async def test_anthropic_truncated_tool_call_is_fatal() -> None:
    body = claude_message(
        [{"type": "tool_use", "id": "toolu_9", "name": "query_logs", "input": {}}], "max_tokens"
    )
    provider = anthropic_provider([httpx2.Response(200, json=body)], [])
    with pytest.raises(FatalLLMError, match="truncated"):
        await provider.start("s", "u", TOOL_LIST).next_turn()


@pytest.mark.parametrize("status", [429, 500, 529])
async def test_anthropic_transient_errors(status: int) -> None:
    err = {"type": "error", "error": {"type": "rate_limit_error", "message": "slow down"}}
    provider = anthropic_provider(
        [httpx2.Response(status, json=err, headers={"retry-after": "7"})], []
    )
    with pytest.raises(TransientLLMError) as info:
        await provider.start("s", "u", TOOL_LIST).next_turn()
    assert info.value.retry_after_s == 7.0


async def test_anthropic_auth_error_is_fatal() -> None:
    err = {"type": "error", "error": {"type": "authentication_error", "message": "bad key"}}
    provider = anthropic_provider([httpx2.Response(401, json=err)], [])
    with pytest.raises(FatalLLMError):
        await provider.start("s", "u", TOOL_LIST).next_turn()


def openai_provider(responses: list[httpx2.Response], seen: list[dict[str, Any]]):
    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(json.loads(request.content))
        return responses.pop(0)

    client = openai.AsyncOpenAI(
        api_key="test",
        base_url="https://example.invalid/v1",
        max_retries=0,
        http_client=openai.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(handler)),
    )
    return OpenAICompatProvider("test", "https://example.invalid/v1", "gpt-oss", client=client)


def completion(message: dict[str, Any], finish: str) -> dict[str, Any]:
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "created": 1,
        "model": "gpt-oss",
        "choices": [{"index": 0, "message": message, "finish_reason": finish}],
        "usage": {"prompt_tokens": 50, "completion_tokens": 10, "total_tokens": 60},
    }


async def test_openai_compat_tool_calls_and_bad_json() -> None:
    msg = {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": "call_1",
                "type": "function",
                "function": {"name": "query_logs", "arguments": '{"service": "checkout-api"}'},
            },
            {
                "id": "call_2",
                "type": "function",
                "function": {"name": "query_logs", "arguments": '{"service": '},
            },
        ],
    }
    seen: list[dict[str, Any]] = []
    provider = openai_provider([httpx2.Response(200, json=completion(msg, "tool_calls"))], seen)
    turn = await provider.start("sys", "alert", TOOL_LIST).next_turn()
    assert turn.tool_calls[0].arguments == {"service": "checkout-api"}
    assert turn.tool_calls[1].arguments is None and turn.tool_calls[1].parse_error
    assert turn.usage.input_tokens == 50
    assert seen[0]["tools"][0]["type"] == "function"


async def test_openai_compat_length_and_rate_limit() -> None:
    provider = openai_provider(
        [httpx2.Response(200, json=completion({"role": "assistant", "content": "x"}, "length"))],
        [],
    )
    with pytest.raises(FatalLLMError):
        await provider.start("s", "u", TOOL_LIST).next_turn()
    provider = openai_provider(
        [httpx2.Response(429, json={"error": {"message": "tpm"}}, headers={"retry-after": "3"})],
        [],
    )
    with pytest.raises(TransientLLMError) as info:
        await provider.start("s", "u", TOOL_LIST).next_turn()
    assert info.value.retry_after_s == 3.0


async def test_anthropic_state_survives_json_and_skips_empty_turns() -> None:
    import json as _json

    first = claude_message(
        [{"type": "tool_use", "id": "toolu_1", "name": "get_service_topology", "input": {}}],
        "tool_use",
    )
    empty = claude_message([], "end_turn")
    third = claude_message([{"type": "text", "text": "ok"}], "end_turn")
    seen: list[dict[str, Any]] = []
    provider = anthropic_provider(
        [httpx2.Response(200, json=b) for b in (first, empty, third)], seen
    )
    conv = provider.start("s", "alert", TOOL_LIST)
    await conv.next_turn()
    conv.add_tool_results([ToolResult("toolu_1", "{}", False)])
    state = _json.loads(_json.dumps(conv.dump()))
    resumed = provider.resume("s", TOOL_LIST, state)
    turn = await resumed.next_turn()
    assert turn.tool_calls == [] and turn.text == ""
    resumed.add_user_message("please submit")
    await resumed.next_turn()
    roles = [m["role"] for m in seen[2]["messages"]]
    assert roles == ["user", "assistant", "user", "user"]  # no empty assistant message replayed


@pytest.mark.parametrize("status", [408, 409])
async def test_anthropic_408_409_are_transient(status: int) -> None:
    err = {"type": "error", "error": {"type": "timeout_error", "message": "x"}}
    provider = anthropic_provider([httpx2.Response(status, json=err)], [])
    with pytest.raises(TransientLLMError):
        await provider.start("s", "u", TOOL_LIST).next_turn()


async def test_anthropic_context_window_exceeded_is_fatal() -> None:
    body = claude_message([], "model_context_window_exceeded")
    provider = anthropic_provider([httpx2.Response(200, json=body)], [])
    with pytest.raises(FatalLLMError, match="context window"):
        await provider.start("s", "u", TOOL_LIST).next_turn()


@pytest.mark.parametrize(
    ("header", "expected"),
    [("600", 60.0), ("-5", 0.0), ("nan", None), ("soon", None), ("2.5", 2.5)],
)
def test_retry_after_parsing(header: str, expected: float | None) -> None:
    from helix.agent.providers.base import retry_after_from

    class Resp:
        headers = {"retry-after": header}

    class Err(Exception):
        response = Resp()

    assert retry_after_from(Err()) == expected


def test_retry_after_http_date() -> None:
    from datetime import UTC, datetime, timedelta
    from email.utils import format_datetime

    from helix.agent.providers.base import retry_after_from

    class Resp:
        headers = {"retry-after": format_datetime(datetime.now(UTC) + timedelta(seconds=30))}

    class Err(Exception):
        response = Resp()

    value = retry_after_from(Err())
    assert value is not None and 25 <= value <= 30
