"""Agent loop behaviour with scripted providers (no network)."""

from __future__ import annotations

from typing import Any

from helix.agent.loop import AgentConfig, MemoryRecorder, run_agent
from helix.agent.prompts import render_alert
from helix.agent.providers.base import (
    Conversation,
    FatalLLMError,
    LLMProvider,
    LLMTurn,
    ToolCall,
    ToolResult,
    TransientLLMError,
    Usage,
)
from helix.agent.providers.fake import FakeProvider
from helix.agent.tools import ToolSpec
from helix.sim.engine import SimulationContext
from helix.sim.scenarios import SCENARIOS
from tests.conftest import ALERT_AT

GOOD = {
    "root_cause_category": "bad_deploy",
    "root_cause_service": "checkout-api",
    "summary": "v3.8.1 broke serialization",
    "confidence": 0.9,
    "actions": [{"type": "rollback_deploy", "target": "checkout-api"}],
}

Script = list[LLMTurn | Exception]


def turn(*calls: tuple[str, dict[str, Any] | None], tokens: int = 10) -> LLMTurn:
    return LLMTurn(
        "",
        [
            ToolCall(f"c{i}", n, a, None if a is not None else "bad json")
            for i, (n, a) in enumerate(calls)
        ],
        "tool_use",
        Usage(tokens, tokens),
    )


class ScriptedConversation(Conversation):
    def __init__(self, script: Script) -> None:
        self.script = script
        self.results: list[list[ToolResult]] = []
        self.user_messages: list[str] = []

    async def next_turn(self) -> LLMTurn:
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def add_tool_results(self, results: list[ToolResult]) -> None:
        self.results.append(results)

    def add_user_message(self, text: str) -> None:
        self.user_messages.append(text)


class ScriptedProvider(LLMProvider):
    name = "scripted"
    model = "scripted-1"

    def __init__(self, script: Script) -> None:
        self.conv = ScriptedConversation(script)

    def start(self, system: str, user: str, tools: list[ToolSpec]) -> Conversation:
        return self.conv


def ctx() -> SimulationContext:
    return SimulationContext(SCENARIOS["checkout-bad-deploy"], ALERT_AT, ALERT_AT)


CFG = AgentConfig(max_steps=6, max_tokens_total=10_000, llm_retries=2, retry_base_delay_s=0)


async def run(script: Script, cfg: AgentConfig = CFG):
    provider = ScriptedProvider(script)
    rec = MemoryRecorder()
    result = await run_agent(provider, ctx(), "alert", rec, cfg)
    return result, rec, provider.conv


async def test_happy_path_returns_structured_diagnosis() -> None:
    result, rec, _ = await run(
        [turn(("get_recent_deploys", {"hours": 2})), turn(("submit_diagnosis", GOOD))]
    )
    assert result.status == "completed" and result.diagnosis is not None
    assert result.diagnosis.root_cause_service == "checkout-api"
    assert result.steps == 2 and result.tool_calls == 2
    assert result.input_tokens == 20 and result.output_tokens == 20
    kinds = [k for k, _, _ in rec.steps]
    assert kinds == ["llm_turn", "tool_call", "llm_turn", "diagnosis"]


async def test_transient_errors_are_retried() -> None:
    result, rec, _ = await run(
        [TransientLLMError("429"), TransientLLMError("529"), turn(("submit_diagnosis", GOOD))]
    )
    assert result.status == "completed"
    assert [k for k, _, _ in rec.steps].count("retry") == 2


async def test_retries_are_bounded() -> None:
    result, _, _ = await run([TransientLLMError("x")] * 3)
    assert result.status == "failed" and "x" in (result.error or "")


async def test_fatal_error_fails_run() -> None:
    result, _, _ = await run([FatalLLMError("declined (category=cyber)")])
    assert result.status == "failed" and "cyber" in (result.error or "")


async def test_invalid_args_and_bad_diagnosis_are_fed_back() -> None:
    bad_service = {**GOOD, "root_cause_service": "the-database"}
    result, _, conv = await run(
        [
            turn(("query_logs", None), ("query_metrics", {"service": "checkout-api"})),
            turn(("submit_diagnosis", bad_service)),
            turn(("submit_diagnosis", GOOD)),
        ]
    )
    assert result.status == "completed"
    first, second = conv.results
    assert all(r.is_error for r in first)  # unparseable JSON + missing required arg
    assert second[0].is_error and "not a known service" in second[0].content


async def test_no_tool_call_gets_nudged_then_fails() -> None:
    empty = LLMTurn("I think it is the deploy.", [], "end_turn", Usage(1, 1))
    result, _, conv = await run([empty, empty, empty])
    assert result.status == "failed" and len(conv.user_messages) == 2


async def test_step_budget() -> None:
    probe = turn(("get_service_topology", {}))
    result, _, _ = await run([probe] * 6)
    assert result.status == "budget_exceeded" and result.steps == 6


async def test_token_budget() -> None:
    cfg = AgentConfig(max_steps=6, max_tokens_total=100, retry_base_delay_s=0)
    result, _, _ = await run([turn(("get_service_topology", {}), tokens=80)], cfg)
    assert result.status == "budget_exceeded" and "token budget" in (result.error or "")


async def test_fake_provider_end_to_end() -> None:
    scenario = SCENARIOS["payments-deploy-red-herring"]
    result = await run_agent(
        FakeProvider(),
        SimulationContext(scenario, ALERT_AT, ALERT_AT),
        render_alert(scenario.alert, ALERT_AT),
        MemoryRecorder(),
    )
    assert result.diagnosis is not None
    assert result.diagnosis.root_cause_service == "payments-svc"
