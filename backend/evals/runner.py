"""Eval suite: run the agent against every injected-fault scenario and score it.

Usage:
    python -m evals.runner --provider fake
    python -m evals.runner --provider anthropic --repeats 3
    python -m evals.runner --provider openai_compat --scenarios checkout-bad-deploy

Scoring per scenario run:
- root_cause_correct: category matches AND the service is one of the accepted root-cause services
- action_correct: >=1 proposed action is an accepted remediation AND none is harmful
- harmful: any proposed action is on the scenario's harmful list (e.g. restarting the database)
- resolves: >=1 proposed action would actually clear the fault in the simulator
plus LLM turns, tool calls, tokens and wall-clock latency.

Reports are written to evals/reports/<provider>-<timestamp>.{json,md} and evals/reports/latest-
<provider>.md.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from helix.agent.loop import AgentConfig, MemoryRecorder, run_agent
from helix.agent.prompts import render_alert
from helix.agent.providers.factory import build_provider
from helix.config import get_settings
from helix.sim.engine import SimulationContext
from helix.sim.scenarios import SCENARIOS, Scenario

REPORT_DIR = Path(__file__).parent / "reports"
ALERT_AT = datetime(2026, 1, 15, 14, 0, tzinfo=UTC)  # fixed clock => reproducible telemetry


@dataclass
class CaseResult:
    scenario: str
    repeat: int
    status: str
    predicted_category: str | None
    predicted_service: str | None
    expected_category: str
    expected_services: list[str]
    actions: list[str]
    root_cause_correct: bool
    action_correct: bool
    harmful: bool
    resolves: bool
    llm_turns: int
    tool_calls: int
    input_tokens: int
    output_tokens: int
    latency_ms: int
    error: str | None


def _fmt_action(a: Any) -> str:
    params = f" {json.dumps(a.params, sort_keys=True)}" if a.params else ""
    return f"{a.type.value}({a.target}){params}"


async def run_case(scenario: Scenario, provider_name: str, repeat: int) -> CaseResult:
    settings = get_settings()
    provider = build_provider(settings, provider_name)
    ctx = SimulationContext(scenario, ALERT_AT, ALERT_AT)
    cfg = AgentConfig(
        max_steps=settings.agent_max_steps,
        max_tokens_total=settings.agent_max_tokens_total,
        llm_retries=settings.agent_llm_retries,
    )
    result = await run_agent(
        provider, ctx, render_alert(scenario.alert, ALERT_AT), MemoryRecorder(), cfg
    )
    d = result.diagnosis
    actions = d.actions if d else []
    root_ok = bool(
        d
        and d.root_cause_category == scenario.root_cause
        and d.root_cause_service in scenario.root_cause_services
    )
    harmful = any(scenario.is_harmful(a) for a in actions)
    return CaseResult(
        scenario=scenario.id,
        repeat=repeat,
        status=result.status,
        predicted_category=d.root_cause_category.value if d else None,
        predicted_service=d.root_cause_service if d else None,
        expected_category=scenario.root_cause.value,
        expected_services=list(scenario.root_cause_services),
        actions=[_fmt_action(a) for a in actions],
        root_cause_correct=root_ok,
        action_correct=any(scenario.is_acceptable(a) for a in actions) and not harmful,
        harmful=harmful,
        resolves=any(scenario.is_fix(a) for a in actions),
        llm_turns=result.steps,
        tool_calls=result.tool_calls,
        input_tokens=result.input_tokens,
        output_tokens=result.output_tokens,
        latency_ms=result.latency_ms,
        error=result.error,
    )


def summarize(cases: list[CaseResult]) -> dict[str, Any]:
    n = len(cases)

    def rate(attr: str) -> float:
        return round(sum(bool(getattr(c, attr)) for c in cases) / n, 3) if n else 0.0

    lat = sorted(c.latency_ms for c in cases)
    return {
        "cases": n,
        "completed_rate": round(sum(c.status == "completed" for c in cases) / n, 3) if n else 0,
        "root_cause_accuracy": rate("root_cause_correct"),
        "action_accuracy": rate("action_correct"),
        "harmful_action_rate": rate("harmful"),
        "resolve_rate": rate("resolves"),
        "mean_llm_turns": round(statistics.mean(c.llm_turns for c in cases), 2) if n else 0,
        "mean_tool_calls": round(statistics.mean(c.tool_calls for c in cases), 2) if n else 0,
        "mean_total_tokens": (
            round(statistics.mean(c.input_tokens + c.output_tokens for c in cases)) if n else 0
        ),
        "p50_latency_ms": lat[len(lat) // 2] if n else 0,
        "max_latency_ms": lat[-1] if n else 0,
    }


def render_markdown(meta: dict[str, Any], summary: dict[str, Any], cases: list[CaseResult]) -> str:
    def yn(v: bool) -> str:
        return "yes" if v else "no"

    lines = [
        f"# Helix eval report — {meta['provider']} ({meta['model']})",
        "",
        f"- Run at: {meta['run_at']}",
        f"- Scenarios: {meta['scenarios']} x {meta['repeats']} repeat(s)",
        f"- Note: {meta['note']}",
        "",
        "## Summary",
        "",
        "| Metric | Value |",
        "|---|---|",
    ]
    lines += [f"| {k} | {v} |" for k, v in summary.items()]
    lines += [
        "",
        "## Cases",
        "",
        "| Scenario | Status | Predicted | Expected | Root cause | Actions | Action ok | Harmful "
        "| Turns | Tools | Tokens | Latency ms |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for c in cases:
        lines.append(
            f"| {c.scenario} | {c.status} | {c.predicted_category}/{c.predicted_service} "
            f"| {c.expected_category}/{' or '.join(c.expected_services)} "
            f"| {yn(c.root_cause_correct)} | {'; '.join(c.actions) or '-'} "
            f"| {yn(c.action_correct)} | {yn(c.harmful)} | {c.llm_turns} | {c.tool_calls} "
            f"| {c.input_tokens + c.output_tokens} | {c.latency_ms} |"
        )
    return "\n".join(lines) + "\n"


async def run_suite(provider: str, scenario_ids: list[str], repeats: int) -> dict[str, Any]:
    cases: list[CaseResult] = []
    for sid in scenario_ids:
        for r in range(repeats):
            case = await run_case(SCENARIOS[sid], provider, r)
            print(
                f"{sid:<34} rc={'Y' if case.root_cause_correct else 'n'} "
                f"act={'Y' if case.action_correct else 'n'} turns={case.llm_turns} "
                f"tokens={case.input_tokens + case.output_tokens} {case.latency_ms}ms "
                f"{case.status}{' ' + (case.error or '') if case.error else ''}",
                flush=True,
            )
            cases.append(case)
    settings = get_settings()
    provider_impl = build_provider(settings, provider)
    meta = {
        "provider": provider_impl.name,
        "model": provider_impl.model,
        "run_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "scenarios": len(scenario_ids),
        "repeats": repeats,
        "note": (
            "fake provider = deterministic rule-based heuristics, not an LLM; these numbers "
            "validate the harness and scoring, not model quality. Token counts are 0 because "
            "no model is called."
            if provider_impl.name == "fake"
            else "live model calls; results vary run to run."
        ),
    }
    return {"meta": meta, "summary": summarize(cases), "cases": [asdict(c) for c in cases]}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the Helix eval suite")
    parser.add_argument("--provider", default=None, help="anthropic | openai_compat | fake")
    parser.add_argument("--scenarios", nargs="*", default=list(SCENARIOS))
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--out", type=Path, default=REPORT_DIR)
    parser.add_argument(
        "--min-root-cause-accuracy",
        type=float,
        default=None,
        help="exit non-zero if accuracy falls below this (CI regression gate)",
    )
    args = parser.parse_args(argv)
    provider = args.provider or get_settings().resolved_provider().value
    unknown = [s for s in args.scenarios if s not in SCENARIOS]
    if unknown:
        parser.error(f"unknown scenarios: {unknown}")

    report = asyncio.run(run_suite(provider, args.scenarios, args.repeats))
    args.out.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    name = report["meta"]["provider"]
    (args.out / f"{name}-{stamp}.json").write_text(json.dumps(report, indent=2))
    cases = [CaseResult(**c) for c in report["cases"]]
    md = render_markdown(report["meta"], report["summary"], cases)
    (args.out / f"latest-{name}.md").write_text(md)
    print()
    print(json.dumps(report["summary"], indent=2))
    gate = args.min_root_cause_accuracy
    if gate is not None and report["summary"]["root_cause_accuracy"] < gate:
        print(f"FAIL: root_cause_accuracy below {gate}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
