"""Agent loop behaviour with scripted providers (no network)."""

from __future__ import annotations

from typing import Any

from helix.agent.loop import AgentConfig, AgentSession, MemoryRecorder, backoff_delay, run_agent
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
from helix.agent.tools import ToolOutcome, ToolSpec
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

    def dump(self) -> dict[str, Any]:
        return {}


class ScriptedProvider(LLMProvider):
    name = "scripted"
    model = "scripted-1"

    def __init__(self, script: Script) -> None:
        self.conv = ScriptedConversation(script)

    def start(self, system: str, user: str, tools: list[ToolSpec]) -> Conversation:
        return self.conv

    def resume(self, system: str, tools: list[ToolSpec], state: dict[str, Any]) -> Conversation:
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
    assert result.status == "failed" and "LLM provider" in (result.error or "")


async def test_fatal_error_fails_run() -> None:
    result, _, _ = await run([FatalLLMError("declined (category=cyber)")])
    assert result.status == "failed" and "LLM provider" in (result.error or "")
    assert "cyber" not in (result.error or "")  # raw provider text is not exposed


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


async def test_valid_diagnosis_on_the_budget_crossing_turn_is_kept() -> None:
    cfg = AgentConfig(max_tokens_total=1000, retry_base_delay_s=0)
    result, _, _ = await run([turn(("submit_diagnosis", GOOD), tokens=900)], cfg)
    assert result.status == "completed" and result.diagnosis is not None


async def test_budget_is_checked_before_the_next_call() -> None:
    """With max output 16k, a call that could overshoot the budget is never made."""

    class BigProvider(ScriptedProvider):
        max_output_tokens = 16_000

    provider = BigProvider([turn(("get_service_topology", {}), tokens=1000), turn()])
    cfg = AgentConfig(max_tokens_total=10_000, retry_base_delay_s=0)
    result = await run_agent(provider, ctx(), "alert", MemoryRecorder(), cfg)
    assert result.status == "budget_exceeded" and result.steps == 1
    assert len(provider.conv.script) == 1  # the second turn was never requested


async def test_submit_must_be_alone_in_its_turn() -> None:
    other = {**GOOD, "root_cause_service": "payments-svc"}
    result, _, conv = await run(
        [
            turn(
                ("query_logs", {"service": "checkout-api"}),
                ("submit_diagnosis", GOOD),
                ("submit_diagnosis", other),
            ),
            turn(("submit_diagnosis", GOOD)),
        ]
    )
    assert result.status == "completed" and result.steps == 2
    first = conv.results[0]
    assert not first[0].is_error  # the investigation call still ran
    assert first[1].is_error and first[2].is_error and "only tool call" in first[1].content


async def test_tool_handler_crash_becomes_a_tool_error(monkeypatch: Any) -> None:
    import dataclasses

    import helix.agent.tools as tools

    def boom(_ctx: Any, _args: Any) -> Any:
        raise KeyError("boom")

    patched = dataclasses.replace(tools.TOOLS["get_service_topology"], handler=boom)
    monkeypatch.setitem(tools.TOOLS, "get_service_topology", patched)
    result, _, conv = await run(
        [turn(("get_service_topology", {})), turn(("submit_diagnosis", GOOD))]
    )
    assert result.status == "completed"
    assert conv.results[0][0].is_error and "internal error" in conv.results[0][0].content


async def test_tool_calls_run_concurrently(monkeypatch: Any) -> None:
    import threading

    import helix.agent.loop as loop

    barrier = threading.Barrier(3, timeout=5)
    real = loop.execute_tool

    def slow(ctx: Any, name: str, args: dict[str, Any]) -> Any:
        if name == "submit_diagnosis":
            return real(ctx, name, args)
        barrier.wait()  # times out unless all three investigation calls run at the same time
        return ToolOutcome("{}", False)

    monkeypatch.setattr(loop, "execute_tool", slow)
    calls = [("query_logs", {"service": s}) for s in ("checkout-api", "web-gateway", "orders-db")]
    result, _, conv = await run([turn(*calls), turn(("submit_diagnosis", GOOD))])
    assert result.status == "completed" and len(conv.results[0]) == 3
    assert not any(r.is_error for r in conv.results[0])


async def test_wall_clock_cap() -> None:
    cfg = AgentConfig(max_run_s=0.0001, retry_base_delay_s=0)
    probe = turn(("get_service_topology", {}))
    session = AgentSession.start(
        ScriptedProvider([probe] * 3), ctx(), "alert", MemoryRecorder(), cfg
    )
    assert await session.step() is None
    session.c.active_ms = 10
    result = await session.step()
    assert result is not None and "wall-clock" in (result.error or "")


async def test_session_round_trips_through_json() -> None:
    """A serverless invocation can stop after any turn and the next one picks up exactly there."""
    import json

    scenario = SCENARIOS["checkout-bad-deploy"]
    sim = SimulationContext(scenario, ALERT_AT, ALERT_AT)
    rec = MemoryRecorder()
    provider = FakeProvider()
    session = AgentSession.start(provider, sim, render_alert(scenario.alert, ALERT_AT), rec, CFG)
    result = None
    while result is None:
        state = json.loads(json.dumps(session.dump()))
        session = AgentSession.resume(FakeProvider(), sim, rec, CFG, state)
        result = await session.step()
    assert result.status == "completed" and result.diagnosis is not None
    assert result.steps == 4 and result.diagnosis.root_cause_service == "checkout-api"


def test_backoff_has_jitter_and_honours_retry_after() -> None:
    cfg = AgentConfig(retry_base_delay_s=1, retry_max_delay_s=30)
    delays = {backoff_delay(cfg, 3, None) for _ in range(20)}
    assert len(delays) > 1 and all(0 <= d <= 8 for d in delays)
    assert backoff_delay(cfg, 0, 12.0) == 12.0
    assert backoff_delay(cfg, 0, 999.0) == 30.0


def test_rate_limit_backoff_keeps_exponential_floor() -> None:
    # Groq's TPM limit can advertise retry-after=0.36s that is far too short for the next request.
    cfg = AgentConfig(retry_base_delay_s=1, retry_max_delay_s=60)
    assert all(8 <= backoff_delay(cfg, 4, 0.36) <= 16 for _ in range(50))
    assert all(backoff_delay(cfg, 0, 0.36) >= 0.5 for _ in range(50))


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
