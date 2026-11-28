"""Typed investigation tools.

Each tool has a Pydantic input model (which doubles as the JSON schema sent to the LLM) and a
handler that reads from the simulation context. Argument validation failures are returned to the
model as tool errors so it can correct itself, instead of crashing the run.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from helix.domain import Diagnosis
from helix.observability import get_logger
from helix.sim.engine import SimulationContext
from helix.sim.fleet import SERVICES, Metric
from helix.sim.retrieval import default_index

SUBMIT_DIAGNOSIS = "submit_diagnosis"
log = get_logger("helix.tools")
ServiceName = str


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TopologyInput(_Input):
    pass


class MetricsInput(_Input):
    service: ServiceName = Field(description="Service name from the topology")
    metric: Metric
    window_minutes: int = Field(default=60, ge=5, le=720, description="Lookback window")


class LogsInput(_Input):
    service: ServiceName
    since_minutes: int = Field(default=30, ge=1, le=360)
    level: Literal["INFO", "WARN", "ERROR"] | None = Field(
        default=None, description="Only return lines at this level"
    )
    contains: str | None = Field(default=None, description="Case-insensitive substring filter")
    limit: int = Field(default=25, ge=1, le=100)


class DeploysInput(_Input):
    service: ServiceName | None = Field(default=None, description="Omit for all services")
    hours: int = Field(default=24, ge=1, le=336)


class FlagsInput(_Input):
    service: ServiceName | None = Field(default=None, description="Omit for all services")


class RunbookInput(_Input):
    query: str = Field(min_length=2, max_length=300)
    k: int = Field(default=3, ge=1, le=5)


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_model: type[BaseModel]
    handler: Callable[[SimulationContext, Any], Any] | None  # None => terminal tool

    def json_schema(self) -> dict[str, Any]:
        return clean_schema(self.input_model.model_json_schema())


@dataclass(frozen=True)
class ToolOutcome:
    content: str
    is_error: bool
    data: Any = None


def clean_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Inline $refs and drop pydantic 'title' noise so every provider accepts the schema."""
    defs = schema.get("$defs", {})

    def walk(node: Any) -> Any:
        if isinstance(node, dict):
            if "$ref" in node:
                return walk(defs[node["$ref"].split("/")[-1]])
            return {k: walk(v) for k, v in node.items() if k not in ("title", "$defs")}
        if isinstance(node, list):
            return [walk(v) for v in node]
        return node

    out: dict[str, Any] = walk(schema)
    out.setdefault("properties", {})
    return out


def _service_check(name: str | None) -> None:
    if name is not None and name not in SERVICES:
        raise ValueError(f"unknown service '{name}'. Known: {sorted(SERVICES)}")


def _short_time(iso: str) -> str:
    return datetime.fromisoformat(iso).strftime("%H:%M")


def _topology(ctx: SimulationContext, _: TopologyInput) -> Any:
    return ctx.topology()


def _metrics(ctx: SimulationContext, args: MetricsInput) -> Any:
    _service_check(args.service)
    result = ctx.query_metrics(args.service, args.metric, args.window_minutes)
    points = result.pop("points")
    result["series"] = " ".join(f"{_short_time(p['t'])}={p['v']}" for p in points)
    return result


def _logs(ctx: SimulationContext, args: LogsInput) -> Any:
    _service_check(args.service)
    lines = ctx.query_logs(args.service, args.since_minutes, args.level, args.contains, args.limit)
    return {
        "service": args.service,
        "returned": len(lines),
        "lines": [f"{ln['ts'][11:19]} {ln['level']:<5} {ln['message']}" for ln in lines],
    }


def _deploys(ctx: SimulationContext, args: DeploysInput) -> Any:
    _service_check(args.service)
    return {"deploys": ctx.recent_deploys(args.service, args.hours)}


def _flags(ctx: SimulationContext, args: FlagsInput) -> Any:
    _service_check(args.service)
    return {"flags": ctx.feature_flags(args.service)}


def _runbooks(_: SimulationContext, args: RunbookInput) -> Any:
    hits = default_index().search(args.query, args.k)
    return {
        "results": [
            {
                "runbook": h.chunk.runbook,
                "title": h.chunk.title,
                "section": h.chunk.section,
                "score": h.score,
                "text": h.chunk.text,
            }
            for h in hits
        ]
    }


TOOLS: dict[str, ToolSpec] = {
    t.name: t
    for t in [
        ToolSpec(
            "get_service_topology",
            "List every service with its dependencies, dependents, replica count and current "
            "health (threshold breaches). Start here to see blast radius.",
            TopologyInput,
            _topology,
        ),
        ToolSpec(
            "query_metrics",
            "Time series for one metric of one service over a lookback window, with baseline, "
            "current, min/max and % change vs baseline.",
            MetricsInput,
            _metrics,
        ),
        ToolSpec(
            "query_logs",
            "Recent log lines for a service, newest first. Filter by level and substring.",
            LogsInput,
            _logs,
        ),
        ToolSpec(
            "get_recent_deploys",
            "Releases and rollbacks within the last N hours, newest first, with version, author "
            "and change summary.",
            DeploysInput,
            _deploys,
        ),
        ToolSpec(
            "get_feature_flags",
            "Feature flags with current state and who last changed them, and when.",
            FlagsInput,
            _flags,
        ),
        ToolSpec(
            "search_runbooks",
            "Search the team's runbooks (BM25 keyword search). Returns the best-matching "
            "sections with remediation guidance.",
            RunbookInput,
            _runbooks,
        ),
        ToolSpec(
            SUBMIT_DIAGNOSIS,
            "Submit your final diagnosis and proposed remediation actions. Call exactly once, "
            "when you have enough evidence. This ends the investigation.",
            Diagnosis,
            None,
        ),
    ]
}

READ_ONLY_TOOLS = [name for name, spec in TOOLS.items() if spec.handler is not None]


def execute_tool(ctx: SimulationContext, name: str, raw_args: dict[str, Any]) -> ToolOutcome:
    spec = TOOLS.get(name)
    if spec is None:
        return ToolOutcome(f"error: unknown tool '{name}'. Available: {list(TOOLS)}", True)
    try:
        args = spec.input_model.model_validate(raw_args)
    except ValidationError as exc:
        errors = "; ".join(
            f"{'.'.join(str(p) for p in e['loc']) or '(root)'}: {e['msg']}" for e in exc.errors()
        )
        return ToolOutcome(f"error: invalid arguments for {name}: {errors}", True)
    if spec.handler is None:
        return ToolOutcome("accepted", False, args)
    try:
        data = spec.handler(ctx, args)
    except ValueError as exc:
        return ToolOutcome(f"error: {exc}", True)
    except Exception as exc:  # a tool bug must not kill the run; report it to the model
        log.exception("tool_failed", tool=name)
        return ToolOutcome(f"error: internal error in {name}: {type(exc).__name__}", True)
    return ToolOutcome(json.dumps(data, default=str), False, data)
