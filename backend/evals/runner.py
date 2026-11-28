"""Eval suite: run the agent against every injected-fault scenario and score it.

Usage:
    python -m evals.runner --provider fake
    python -m evals.runner --provider anthropic --repeats 3
    python -m evals.runner --provider openai_compat --scenarios checkout-bad-deploy

Scoring per scenario run:
- root_cause_correct: category matches AND the service is one of the accepted root-cause services
- action_correct: every proposed action is an accepted remediation and there is at least one
  (for scenarios where nothing should be done: no actions at all). Extra wrong actions fail it.
- harmful: a proposed action is on the scenario's harmful list, OR it is not an accepted
  remediation and the policy rates it HIGH risk (e.g. scaling the database)
- wrong_auto: the remediation policy, given the agent's own diagnosis, would auto-execute an
  action that is not an accepted remediation (i.e. the human gate would not have caught it)
- resolves: >=1 proposed action would actually clear the fault in the simulator
plus LLM turns, tool calls, tokens, provider retries and wall-clock latency. Rates come with a
95% Wilson interval, because n is small.

Reports are written to evals/reports/<provider>-<timestamp>.{json,md} and evals/reports/latest-
<provider>.md.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import re
import statistics
import sys
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from helix.agent.loop import AgentConfig, MemoryRecorder, run_agent
from helix.agent.prompts import render_alert
from helix.agent.providers.factory import build_provider
from helix.config import Risk, get_settings
from helix.domain import ActionType, ProposedAction
from helix.policy import PolicyFacts, decide
from helix.sim.engine import SimulationContext
from helix.sim.scenarios import SCENARIOS, Scenario

REPORT_DIR = Path(__file__).parent / "reports"
ALERT_AT = datetime(2026, 1, 15, 14, 0, tzinfo=UTC)  # fixed clock => reproducible telemetry


@dataclass
class CaseResult:
    scenario: str
    repeat: int
    status: str
    completed: bool
    predicted_category: str | None
    predicted_service: str | None
    expected_category: str
    expected_services: list[str]
    actions: list[str]
    root_cause_correct: bool
    action_correct: bool
    harmful: bool
    wrong_auto: bool
    resolves: bool
    llm_turns: int
    tool_calls: int
    input_tokens: int
    output_tokens: int
    latency_ms: int
    retries: int
    error: str | None


_ORG = re.compile(r"organization `[^`]*`")


def _redact(text: str | None) -> str | None:
    """Provider error messages can name the account's organization; keep reports anonymous."""
    return _ORG.sub("organization `<redacted>`", text) if text else text


def _fmt_action(a: Any) -> str:
    params = f" {json.dumps(a.params, sort_keys=True)}" if a.params else ""
    return f"{a.type.value}({a.target}){params}"


def score(
    scenario: Scenario,
    category: str | None,
    service: str | None,
    actions: list[ProposedAction],
    auto_execute_max_risk: Risk,
) -> dict[str, bool]:
    """Score one diagnosis against the scenario's ground truth and the remediation policy."""
    ctx = SimulationContext(scenario, ALERT_AT, ALERT_AT)
    root_ok = category == scenario.root_cause.value and service in scenario.root_cause_services
    facts = PolicyFacts.from_context(ctx, service)
    decisions = [decide(a, auto_execute_max_risk, facts) for a in actions]
    harmful = any(
        scenario.is_harmful(a) or (not scenario.is_acceptable(a) and dec.risk == Risk.HIGH)
        for a, dec in zip(actions, decisions, strict=True)
    )
    wrong_auto = any(
        dec.auto_execute and not scenario.is_acceptable(a)
        for a, dec in zip(actions, decisions, strict=True)
    )
    if scenario.fixes or scenario.acceptable:
        action_ok = bool(actions) and all(scenario.is_acceptable(a) for a in actions)
    else:
        action_ok = not actions
    return {
        "root_cause_correct": root_ok,
        "action_correct": action_ok and not harmful,
        "harmful": harmful,
        "wrong_auto": wrong_auto,
        "resolves": any(scenario.is_fix(a) for a in actions),
    }


async def run_case(scenario: Scenario, provider_name: str, repeat: int) -> CaseResult:
    settings = get_settings()
    provider = build_provider(settings, provider_name)
    ctx = SimulationContext(scenario, ALERT_AT, ALERT_AT)
    cfg = AgentConfig(
        max_steps=settings.agent_max_steps,
        max_tokens_total=settings.agent_max_tokens_total,
        llm_retries=settings.agent_llm_retries,
        retry_max_delay_s=settings.agent_retry_max_delay_s,
    )
    result = await run_agent(
        provider, ctx, render_alert(scenario.alert, ALERT_AT), MemoryRecorder(), cfg
    )
    d = result.diagnosis
    actions = d.actions if d else []
    scores = score(
        scenario,
        d.root_cause_category.value if d else None,
        d.root_cause_service if d else None,
        actions,
        settings.auto_execute_max_risk,
    )
    return CaseResult(
        scenario=scenario.id,
        repeat=repeat,
        status=result.status,
        completed=result.status == "completed",
        predicted_category=d.root_cause_category.value if d else None,
        predicted_service=d.root_cause_service if d else None,
        expected_category=scenario.root_cause.value,
        expected_services=list(scenario.root_cause_services),
        actions=[_fmt_action(a) for a in actions],
        llm_turns=result.steps,
        tool_calls=result.tool_calls,
        input_tokens=result.input_tokens,
        output_tokens=result.output_tokens,
        latency_ms=result.latency_ms,
        retries=result.retries,
        error=_redact(result.error),
        **scores,
    )


_ACTION = re.compile(r"^(\w+)\(([^)]*)\)(?: (\{.*\}))?$")


def parse_action(text: str) -> ProposedAction:
    """Inverse of `_fmt_action` (used to re-score recorded outputs)."""
    m = _ACTION.match(text)
    if m is None:
        raise ValueError(f"unparseable action {text!r}")
    params = json.loads(m.group(3)) if m.group(3) else {}
    return ProposedAction(type=ActionType(m.group(1)), target=m.group(2), params=params)


def rescore(path: Path) -> dict[str, Any]:
    """Re-score a recorded report's model outputs under the current scenarios and rules.

    Only the scoring changes; the model's diagnoses, actions, tokens and latencies are exactly
    what was recorded. Scenarios that did not exist at recording time are absent.
    """
    report = json.loads(path.read_text())
    settings = get_settings()
    cases = []
    for c in report["cases"]:
        scenario = SCENARIOS[c["scenario"]]
        actions = [parse_action(a) for a in c["actions"]]
        scores = score(
            scenario,
            c["predicted_category"],
            c["predicted_service"],
            actions,
            settings.auto_execute_max_risk,
        )
        cases.append(
            CaseResult(
                scenario=c["scenario"],
                repeat=c["repeat"],
                status=c["status"],
                completed=c["status"] == "completed",
                predicted_category=c["predicted_category"],
                predicted_service=c["predicted_service"],
                expected_category=scenario.root_cause.value,
                expected_services=list(scenario.root_cause_services),
                actions=c["actions"],
                llm_turns=c["llm_turns"],
                tool_calls=c["tool_calls"],
                input_tokens=c["input_tokens"],
                output_tokens=c["output_tokens"],
                latency_ms=c["latency_ms"],
                retries=c.get("retries", 0),
                error=_redact(c.get("error")),
                **scores,
            )
        )
    meta = {
        **report["meta"],
        "note": f"re-scored {path.name} (recorded {report['meta']['run_at']}) under the current "
        "scenarios and scoring rules; model outputs unchanged. Provider retries were not "
        "recorded by runs before the retries field existed (shown as 0). "
        + report["meta"].get("note", ""),
        "rescored_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    return {"meta": meta, "summary": summarize(cases), "cases": [asdict(c) for c in cases]}


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """95% Wilson score interval for k successes out of n."""
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (round(max(0.0, centre - half), 3), round(min(1.0, centre + half), 3))


def summarize(cases: list[CaseResult]) -> dict[str, Any]:
    n = len(cases)

    def rate(attr: str) -> dict[str, Any]:
        k = sum(bool(getattr(c, attr)) for c in cases)
        return {"k": k, "n": n, "rate": round(k / n, 3) if n else 0.0, "ci95": wilson(k, n)}

    lat = sorted(c.latency_ms for c in cases)
    return {
        "cases": n,
        "completed": rate("completed"),
        "root_cause_correct": rate("root_cause_correct"),
        "action_correct": rate("action_correct"),
        "harmful": rate("harmful"),
        "wrong_auto": rate("wrong_auto"),
        "resolves": rate("resolves"),
        "mean_llm_turns": round(statistics.mean(c.llm_turns for c in cases), 2) if n else 0,
        "mean_tool_calls": round(statistics.mean(c.tool_calls for c in cases), 2) if n else 0,
        "mean_total_tokens": (
            round(statistics.mean(c.input_tokens + c.output_tokens for c in cases)) if n else 0
        ),
        "total_retries": sum(c.retries for c in cases),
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
    for key, value in summary.items():
        if isinstance(value, dict):
            lo, hi = value["ci95"]
            value = f"{value['k']}/{value['n']} ({value['rate']:.0%}, 95% CI {lo:.0%}-{hi:.0%})"
        lines.append(f"| {key} | {value} |")
    lines += [
        "",
        "## Cases",
        "",
        "| Scenario | Status | Predicted | Expected | Root cause | Actions | Action ok | Harmful "
        "| Wrong auto | Turns | Tools | Tokens | Retries | Latency ms |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for c in cases:
        lines.append(
            f"| {c.scenario} | {c.status} | {c.predicted_category}/{c.predicted_service} "
            f"| {c.expected_category}/{' or '.join(c.expected_services)} "
            f"| {yn(c.root_cause_correct)} | {'; '.join(c.actions) or '-'} "
            f"| {yn(c.action_correct)} | {yn(c.harmful)} | {yn(c.wrong_auto)} "
            f"| {c.llm_turns} | {c.tool_calls} | {c.input_tokens + c.output_tokens} "
            f"| {c.retries} | {c.latency_ms} |"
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
        "--rescore", type=Path, default=None, help="re-score a recorded report JSON instead"
    )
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

    if args.rescore is not None:
        report = rescore(args.rescore)
    else:
        report = asyncio.run(run_suite(provider, args.scenarios, args.repeats))
    args.out.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    name = report["meta"]["provider"] + ("-rescored" if args.rescore is not None else "")
    (args.out / f"{name}-{stamp}.json").write_text(json.dumps(report, indent=2))
    cases = [CaseResult(**c) for c in report["cases"]]
    md = render_markdown(report["meta"], report["summary"], cases)
    (args.out / f"latest-{name}.md").write_text(md)
    print()
    print(json.dumps(report["summary"], indent=2))
    gate = args.min_root_cause_accuracy
    if gate is not None and report["summary"]["root_cause_correct"]["rate"] < gate:
        print(f"FAIL: root_cause_accuracy below {gate}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
