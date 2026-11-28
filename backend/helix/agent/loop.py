"""The hand-written agent loop.

    alert -> [LLM turn -> tool calls -> tool results]* -> submit_diagnosis

Guarantees:
- bounded: max LLM turns and a total token budget; exceeding either ends the run cleanly
- resilient: transient provider errors retry with exponential backoff; invalid tool arguments
  and bad diagnoses go back to the model as tool errors so it can self-correct
- structured: the run only succeeds with a schema-valid `Diagnosis`
- observable: every LLM call and tool call is recorded as a step and wrapped in an OTel span
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from opentelemetry import trace

from helix.agent.prompts import NUDGE, SYSTEM_PROMPT
from helix.agent.providers.base import (
    Conversation,
    FatalLLMError,
    LLMProvider,
    LLMTurn,
    ToolResult,
    TransientLLMError,
)
from helix.agent.tools import SUBMIT_DIAGNOSIS, TOOLS, execute_tool
from helix.domain import Diagnosis
from helix.observability import get_logger
from helix.sim.engine import SimulationContext
from helix.sim.fleet import SERVICES

tracer = trace.get_tracer("helix.agent")
log = get_logger("helix.agent")

StepKind = Literal["llm_turn", "tool_call", "retry", "nudge", "diagnosis", "error"]
RunStatus = Literal["completed", "failed", "budget_exceeded"]
MAX_NUDGES = 2
MAX_STORED_RESULT_CHARS = 4000


class StepRecorder(Protocol):
    async def record(self, kind: StepKind, name: str | None, payload: dict[str, Any]) -> None: ...


class MemoryRecorder:
    """Keeps steps in memory (used by evals and unit tests)."""

    def __init__(self) -> None:
        self.steps: list[tuple[StepKind, str | None, dict[str, Any]]] = []

    async def record(self, kind: StepKind, name: str | None, payload: dict[str, Any]) -> None:
        self.steps.append((kind, name, payload))


@dataclass
class AgentConfig:
    max_steps: int = 12
    max_tokens_total: int = 120_000
    llm_retries: int = 3
    retry_base_delay_s: float = 1.0
    tool_timeout_s: float = 10.0


@dataclass
class RunResult:
    status: RunStatus
    diagnosis: Diagnosis | None
    steps: int
    tool_calls: int
    input_tokens: int
    output_tokens: int
    latency_ms: int
    error: str | None = None


def _truncate(text: str, limit: int = MAX_STORED_RESULT_CHARS) -> str:
    return text if len(text) <= limit else text[:limit] + f"... [{len(text) - limit} chars]"


def _check_diagnosis(diagnosis: Diagnosis) -> str | None:
    if diagnosis.root_cause_service not in SERVICES:
        return (
            f"root_cause_service '{diagnosis.root_cause_service}' is not a known service. "
            f"Known: {sorted(SERVICES)}"
        )
    return None


async def _call_llm(
    conv: Conversation, cfg: AgentConfig, recorder: StepRecorder, provider: LLMProvider
) -> tuple[LLMTurn, int]:
    attempt = 0
    while True:
        with tracer.start_as_current_span("llm.call") as span:
            span.set_attribute("gen_ai.system", provider.name)
            span.set_attribute("gen_ai.request.model", provider.model)
            span.set_attribute("helix.attempt", attempt)
            started = time.perf_counter()
            try:
                turn = await conv.next_turn()
            except TransientLLMError as exc:
                span.record_exception(exc)
                if attempt >= cfg.llm_retries:
                    raise
                delay = max(cfg.retry_base_delay_s * (2**attempt), exc.retry_after_s or 0.0)
                await recorder.record(
                    "retry", provider.name, {"error": str(exc)[:500], "delay_s": delay}
                )
                log.warning("llm_transient_error", error=str(exc)[:200], retry_in_s=delay)
                attempt += 1
                await asyncio.sleep(delay)
                continue
            latency_ms = int((time.perf_counter() - started) * 1000)
            span.set_attribute("gen_ai.usage.input_tokens", turn.usage.input_tokens)
            span.set_attribute("gen_ai.usage.output_tokens", turn.usage.output_tokens)
            span.set_attribute("helix.tool_calls", len(turn.tool_calls))
            return turn, latency_ms


async def run_agent(
    provider: LLMProvider,
    ctx: SimulationContext,
    alert_prompt: str,
    recorder: StepRecorder,
    cfg: AgentConfig | None = None,
) -> RunResult:
    cfg = cfg or AgentConfig()
    started = time.perf_counter()
    tokens_in = tokens_out = tool_calls = steps = nudges = 0

    def result(status: RunStatus, diagnosis: Diagnosis | None, error: str | None) -> RunResult:
        return RunResult(
            status,
            diagnosis,
            steps,
            tool_calls,
            tokens_in,
            tokens_out,
            int((time.perf_counter() - started) * 1000),
            error,
        )

    with tracer.start_as_current_span("agent.run") as run_span:
        run_span.set_attribute("helix.provider", provider.name)
        run_span.set_attribute("helix.model", provider.model)
        run_span.set_attribute("helix.scenario", ctx.scenario.id)
        conv = provider.start(SYSTEM_PROMPT, alert_prompt, list(TOOLS.values()))

        while steps < cfg.max_steps:
            steps += 1
            try:
                turn, latency_ms = await _call_llm(conv, cfg, recorder, provider)
            except (TransientLLMError, FatalLLMError) as exc:
                await recorder.record("error", provider.name, {"error": str(exc)[:1000]})
                log.error("agent_llm_failed", error=str(exc)[:300])
                return result("failed", None, str(exc)[:1000])

            tokens_in += turn.usage.input_tokens
            tokens_out += turn.usage.output_tokens
            await recorder.record(
                "llm_turn",
                provider.model,
                {
                    "text": turn.text,
                    "tool_calls": [
                        {"name": c.name, "arguments": c.arguments} for c in turn.tool_calls
                    ],
                    "stop_reason": turn.stop_reason,
                    "input_tokens": turn.usage.input_tokens,
                    "output_tokens": turn.usage.output_tokens,
                    "latency_ms": latency_ms,
                },
            )
            if tokens_in + tokens_out > cfg.max_tokens_total:
                msg = f"token budget exceeded ({tokens_in + tokens_out} > {cfg.max_tokens_total})"
                await recorder.record("error", None, {"error": msg})
                return result("budget_exceeded", None, msg)

            if not turn.tool_calls:
                if nudges >= MAX_NUDGES:
                    msg = "model stopped without submitting a diagnosis"
                    await recorder.record("error", None, {"error": msg})
                    return result("failed", None, msg)
                nudges += 1
                await recorder.record("nudge", None, {"message": NUDGE})
                conv.add_user_message(NUDGE)
                continue

            results: list[ToolResult] = []
            diagnosis: Diagnosis | None = None
            for call in turn.tool_calls:
                tool_calls += 1
                with tracer.start_as_current_span(f"tool.{call.name}") as span:
                    span.set_attribute("helix.tool.name", call.name)
                    t0 = time.perf_counter()
                    if call.arguments is None:
                        content = f"error: {call.parse_error or 'invalid arguments'}"
                        is_error, data = True, None
                    else:
                        try:
                            outcome = await asyncio.wait_for(
                                asyncio.to_thread(execute_tool, ctx, call.name, call.arguments),
                                timeout=cfg.tool_timeout_s,
                            )
                            content, is_error, data = (
                                outcome.content,
                                outcome.is_error,
                                outcome.data,
                            )
                        except TimeoutError:
                            content, is_error, data = "error: tool timed out", True, None
                    if call.name == SUBMIT_DIAGNOSIS and not is_error:
                        assert isinstance(data, Diagnosis)
                        problem = _check_diagnosis(data)
                        if problem:
                            content, is_error = f"error: {problem}", True
                        else:
                            diagnosis = data
                    span.set_attribute("helix.tool.is_error", is_error)
                    tool_ms = int((time.perf_counter() - t0) * 1000)
                results.append(ToolResult(call.id, content, is_error))
                if call.name != SUBMIT_DIAGNOSIS or is_error:
                    await recorder.record(
                        "tool_call",
                        call.name,
                        {
                            "arguments": call.arguments,
                            "result": _truncate(content),
                            "is_error": is_error,
                            "latency_ms": tool_ms,
                        },
                    )

            if diagnosis is not None:
                await recorder.record("diagnosis", None, diagnosis.model_dump(mode="json"))
                run_span.set_attribute("helix.root_cause", diagnosis.root_cause_category.value)
                return result("completed", diagnosis, None)
            conv.add_tool_results(results)

        msg = f"step budget exhausted ({cfg.max_steps} LLM turns) without a diagnosis"
        await recorder.record("error", None, {"error": msg})
        return result("budget_exceeded", None, msg)


def summarize_steps(steps: list[tuple[str, str | None, dict[str, Any]]]) -> str:
    """Human-readable trace (used by the eval report)."""
    return "\n".join(f"{k}:{n or ''} {json.dumps(p)[:160]}" for k, n, p in steps)
