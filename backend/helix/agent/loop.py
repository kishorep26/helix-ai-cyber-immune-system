"""The hand-written agent loop.

    alert -> [LLM turn -> tool calls -> tool results]* -> submit_diagnosis

`AgentSession` advances one LLM turn at a time and can be serialised between turns, so the same
loop runs to completion in a long-lived worker or in bounded slices across serverless
invocations (`helix.services.run_investigation`). `run_agent` drives a session to completion.

Guarantees:
- bounded: max LLM turns, a token budget checked *before* each call (estimated next input +
  the provider's max output) as well as after, and an active wall-clock cap per run
- resilient: transient provider errors retry with jittered exponential backoff that honours
  `retry-after`; invalid tool arguments and bad diagnoses go back to the model as tool errors
- structured: a run only succeeds with a schema-valid `Diagnosis` submitted on its own in a turn
- observable: every LLM call and tool call is recorded as a step and wrapped in an OTel span
"""

from __future__ import annotations

import asyncio
import json
import random
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any, Literal, Protocol

from opentelemetry import trace

from helix.agent.prompts import NUDGE, SYSTEM_PROMPT
from helix.agent.providers.base import (
    Conversation,
    FatalLLMError,
    LLMProvider,
    LLMTurn,
    ToolCall,
    ToolResult,
    TransientLLMError,
)
from helix.agent.tools import SUBMIT_DIAGNOSIS, TOOLS, ToolOutcome, execute_tool
from helix.domain import Diagnosis
from helix.observability import get_logger
from helix.sim.engine import SimulationContext
from helix.sim.fleet import SERVICES

tracer = trace.get_tracer("helix.agent")
log = get_logger("helix.agent")

StepKind = Literal["llm_turn", "tool_call", "retry", "nudge", "diagnosis", "error", "note"]
RunStatus = Literal["completed", "failed", "budget_exceeded"]
MAX_NUDGES = 2
MAX_STORED_RESULT_CHARS = 4000
CHARS_PER_TOKEN = 4  # rough estimate for the pre-call budget check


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
    retry_max_delay_s: float = 60.0
    tool_timeout_s: float = 10.0
    max_run_s: float = 600.0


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
    retries: int = 0
    served_by: list[str] = field(default_factory=list)


@dataclass
class SessionCounters:
    """Everything except the conversation that must survive between invocations."""

    steps: int = 0
    tool_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    nudges: int = 0
    retries: int = 0
    active_ms: int = 0
    last_input_tokens: int = 0
    pending_chars: int = 0  # tool output added since the last call (for the budget estimate)
    served_by: list[str] = field(default_factory=list)


def _truncate(text: str, limit: int = MAX_STORED_RESULT_CHARS) -> str:
    return text if len(text) <= limit else text[:limit] + f"... [{len(text) - limit} chars]"


def _check_diagnosis(diagnosis: Diagnosis) -> str | None:
    if diagnosis.root_cause_service not in SERVICES:
        return (
            f"root_cause_service '{diagnosis.root_cause_service}' is not a known service. "
            f"Known: {sorted(SERVICES)}"
        )
    return None


def backoff_delay(cfg: AgentConfig, attempt: int, retry_after: float | None) -> float:
    """Exponential backoff with jitter, never shorter than the server's retry-after.

    When the provider sent a retry-after (rate limits), the backoff keeps a floor of half the
    exponential step: token-per-minute limits often advertise a sub-second retry-after that is
    too optimistic for the next, larger request, so pure full jitter can retry into the same wall.
    """
    exp = min(cfg.retry_base_delay_s * (2**attempt), cfg.retry_max_delay_s)
    if retry_after is None:
        delay = random.uniform(0, exp)
    else:
        delay = max(retry_after, random.uniform(exp / 2, exp))
    return min(delay, cfg.retry_max_delay_s)


class AgentSession:
    def __init__(
        self,
        provider: LLMProvider,
        ctx: SimulationContext,
        recorder: StepRecorder,
        cfg: AgentConfig,
        conversation: Conversation,
        counters: SessionCounters | None = None,
    ) -> None:
        self.provider = provider
        self.ctx = ctx
        self.recorder = recorder
        self.cfg = cfg
        self.conv = conversation
        self.c = counters or SessionCounters()

    @classmethod
    def start(
        cls,
        provider: LLMProvider,
        ctx: SimulationContext,
        alert_prompt: str,
        recorder: StepRecorder,
        cfg: AgentConfig,
    ) -> AgentSession:
        conv = provider.start(SYSTEM_PROMPT, alert_prompt, list(TOOLS.values()))
        return cls(provider, ctx, recorder, cfg, conv)

    @classmethod
    def resume(
        cls,
        provider: LLMProvider,
        ctx: SimulationContext,
        recorder: StepRecorder,
        cfg: AgentConfig,
        state: dict[str, Any],
    ) -> AgentSession:
        conv = provider.resume(SYSTEM_PROMPT, list(TOOLS.values()), state["conversation"])
        return cls(provider, ctx, recorder, cfg, conv, SessionCounters(**state["counters"]))

    def dump(self) -> dict[str, Any]:
        return {"conversation": self.conv.dump(), "counters": asdict(self.c)}

    # ---- results ------------------------------------------------------------------------------
    def _result(
        self, status: RunStatus, diagnosis: Diagnosis | None, error: str | None
    ) -> RunResult:
        c = self.c
        return RunResult(
            status,
            diagnosis,
            c.steps,
            c.tool_calls,
            c.input_tokens,
            c.output_tokens,
            c.active_ms,
            error,
            c.retries,
            list(c.served_by),
        )

    async def _stop(self, status: RunStatus, error: str) -> RunResult:
        await self.recorder.record("error", None, {"error": error[:1000]})
        return self._result(status, None, error[:1000])

    # ---- one LLM turn ---------------------------------------------------------------------------
    async def _call_llm(self) -> tuple[LLMTurn, int]:
        attempt = 0
        while True:
            with tracer.start_as_current_span("llm.call") as span:
                span.set_attribute("gen_ai.system", self.provider.name)
                span.set_attribute("gen_ai.request.model", self.provider.model)
                span.set_attribute("helix.attempt", attempt)
                started = time.perf_counter()
                try:
                    turn = await self.conv.next_turn()
                except TransientLLMError as exc:
                    span.record_exception(exc)
                    if attempt >= self.cfg.llm_retries:
                        raise
                    delay = backoff_delay(self.cfg, attempt, exc.retry_after_s)
                    self.c.retries += 1
                    await self.recorder.record(
                        "retry",
                        self.provider.name,
                        # The trace is public: never store raw provider text (it names the org).
                        {
                            "error": public_llm_error(exc),
                            "delay_s": round(delay, 2),
                            "attempt": attempt,
                        },
                    )
                    log.warning("llm_transient_error", error=str(exc)[:200], retry_in_s=delay)
                    attempt += 1
                    await asyncio.sleep(delay)
                    continue
                latency_ms = int((time.perf_counter() - started) * 1000)
                span.set_attribute("gen_ai.usage.input_tokens", turn.usage.input_tokens)
                span.set_attribute("gen_ai.usage.output_tokens", turn.usage.output_tokens)
                span.set_attribute("helix.tool_calls", len(turn.tool_calls))
                if turn.served_by:
                    span.set_attribute("gen_ai.response.model", turn.served_by)
                return turn, latency_ms

    async def _run_tool(self, call: ToolCall) -> tuple[ToolCall, ToolOutcome, int]:
        with tracer.start_as_current_span(f"tool.{call.name}") as span:
            span.set_attribute("helix.tool.name", call.name)
            t0 = time.perf_counter()
            if call.arguments is None:
                outcome = ToolOutcome(f"error: {call.parse_error or 'invalid arguments'}", True)
            else:
                try:
                    outcome = await asyncio.wait_for(
                        asyncio.to_thread(execute_tool, self.ctx, call.name, call.arguments),
                        timeout=self.cfg.tool_timeout_s,
                    )
                except TimeoutError:
                    outcome = ToolOutcome("error: tool timed out", True)
            span.set_attribute("helix.tool.is_error", outcome.is_error)
            return call, outcome, int((time.perf_counter() - t0) * 1000)

    async def step(self) -> RunResult | None:
        """Advance by one LLM turn. Returns the final result, or None if the run continues."""
        c, cfg = self.c, self.cfg
        if c.steps >= cfg.max_steps:
            return await self._stop(
                "budget_exceeded",
                f"step budget exhausted ({cfg.max_steps} LLM turns) without a diagnosis",
            )
        if c.active_ms >= cfg.max_run_s * 1000:
            return await self._stop(
                "budget_exceeded", f"run exceeded its {cfg.max_run_s:.0f}s wall-clock budget"
            )
        spent = c.input_tokens + c.output_tokens
        estimate = (
            c.last_input_tokens
            + c.pending_chars // CHARS_PER_TOKEN
            + self.provider.max_output_tokens
        )
        if c.steps > 0 and spent + estimate > cfg.max_tokens_total:
            return await self._stop(
                "budget_exceeded",
                f"token budget: next call could reach {spent + estimate} > {cfg.max_tokens_total}",
            )

        c.steps += 1
        started = time.perf_counter()
        try:
            try:
                turn, latency_ms = await self._call_llm()
            except (TransientLLMError, FatalLLMError) as exc:
                # Full provider text (it can include account/org ids) stays in server logs only;
                # the run record is visible to public visitors, so store a sanitized message.
                log.error("agent_llm_failed", error=str(exc)[:300])
                return await self._stop("failed", public_llm_error(exc))

            c.input_tokens += turn.usage.input_tokens
            c.output_tokens += turn.usage.output_tokens
            c.last_input_tokens = turn.usage.input_tokens
            c.pending_chars = 0
            if turn.served_by and turn.served_by not in c.served_by:
                c.served_by.append(turn.served_by)
            await self.recorder.record(
                "llm_turn",
                turn.served_by or self.provider.model,
                {
                    "text": turn.text,
                    "tool_calls": [
                        {"name": x.name, "arguments": x.arguments} for x in turn.tool_calls
                    ],
                    "stop_reason": turn.stop_reason,
                    "input_tokens": turn.usage.input_tokens,
                    "output_tokens": turn.usage.output_tokens,
                    "latency_ms": latency_ms,
                },
            )

            if not turn.tool_calls:
                if c.nudges >= MAX_NUDGES:
                    return await self._stop(
                        "failed", "model stopped without submitting a diagnosis"
                    )
                c.nudges += 1
                await self.recorder.record("nudge", None, {"message": NUDGE})
                self.conv.add_user_message(NUDGE)
                c.pending_chars += len(NUDGE)
                return None

            submits = [x for x in turn.tool_calls if x.name == SUBMIT_DIAGNOSIS]
            others = [x for x in turn.tool_calls if x.name != SUBMIT_DIAGNOSIS]

            # A diagnosis submitted on its own is processed first, before any budget check, so a
            # valid answer on the budget-crossing turn is never thrown away.
            if len(submits) == 1 and not others:
                call, outcome, _ = await self._run_tool(submits[0])
                c.tool_calls += 1
                if not outcome.is_error:
                    assert isinstance(outcome.data, Diagnosis)
                    problem = _check_diagnosis(outcome.data)
                    if problem is None:
                        await self.recorder.record(
                            "diagnosis", None, outcome.data.model_dump(mode="json")
                        )
                        return self._result("completed", outcome.data, None)
                    outcome = ToolOutcome(f"error: {problem}", True)
                await self._record_tool(call, outcome, 0)
                self.conv.add_tool_results([ToolResult(call.id, outcome.content, True)])
                c.pending_chars += len(outcome.content)
                return await self._post_turn_budget()

            # Investigation calls run concurrently; results go back in the model's order.
            executed = await asyncio.gather(*(self._run_tool(x) for x in others))
            by_id = {call.id: (outcome, ms) for call, outcome, ms in executed}
            results: list[ToolResult] = []
            for x in turn.tool_calls:
                c.tool_calls += 1
                if x.name == SUBMIT_DIAGNOSIS:
                    outcome = ToolOutcome(
                        "error: submit_diagnosis must be the only tool call in its turn. Read the "
                        "results of your other calls, then submit again on its own.",
                        True,
                    )
                    ms = 0
                else:
                    outcome, ms = by_id[x.id]
                await self._record_tool(x, outcome, ms)
                results.append(ToolResult(x.id, outcome.content, outcome.is_error))
                c.pending_chars += len(outcome.content)
            self.conv.add_tool_results(results)
            return await self._post_turn_budget()
        finally:
            c.active_ms += int((time.perf_counter() - started) * 1000)

    async def _record_tool(self, call: ToolCall, outcome: ToolOutcome, ms: int) -> None:
        await self.recorder.record(
            "tool_call",
            call.name,
            {
                "arguments": call.arguments,
                "result": _truncate(outcome.content),
                "is_error": outcome.is_error,
                "latency_ms": ms,
            },
        )

    async def _post_turn_budget(self) -> RunResult | None:
        spent = self.c.input_tokens + self.c.output_tokens
        if spent > self.cfg.max_tokens_total:
            return await self._stop(
                "budget_exceeded", f"token budget exceeded ({spent} > {self.cfg.max_tokens_total})"
            )
        return None


async def run_agent(
    provider: LLMProvider,
    ctx: SimulationContext,
    alert_prompt: str,
    recorder: StepRecorder,
    cfg: AgentConfig | None = None,
    on_turn: Callable[[AgentSession], Any] | None = None,
) -> RunResult:
    """Run a session to completion (worker mode and evals)."""
    session = AgentSession.start(provider, ctx, alert_prompt, recorder, cfg or AgentConfig())
    with tracer.start_as_current_span("agent.run") as span:
        span.set_attribute("helix.provider", provider.name)
        span.set_attribute("helix.model", provider.model)
        span.set_attribute("helix.scenario", ctx.scenario.id)
        while True:
            result = await session.step()
            if on_turn is not None:
                await on_turn(session)
            if result is not None:
                span.set_attribute("helix.status", result.status)
                return result


def summarize_steps(steps: list[tuple[str, str | None, dict[str, Any]]]) -> str:
    """Human-readable trace (used by the eval report)."""
    return "\n".join(f"{k}:{n or ''} {json.dumps(p)[:160]}" for k, n, p in steps)


def public_llm_error(exc: Exception) -> str:
    """A visitor-safe description of an LLM provider failure (no raw provider text)."""
    text = str(exc).lower()
    if "429" in text or "rate limit" in text or "rate_limit" in text:
        if "per day" in text or "tpd" in text or "rpd" in text:
            return (
                "The demo's free LLM quota for today is used up. "
                "Please try again after the provider's daily reset."
            )
        return "The LLM provider is rate-limiting requests right now. Please try again shortly."
    return f"The LLM provider returned an error ({type(exc).__name__})."
