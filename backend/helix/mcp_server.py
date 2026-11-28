"""MCP server: lets an external agent (Claude Code, Claude Desktop, ...) work an incident.

It exposes the same typed investigation tools the built-in agent uses, plus fault injection and
`submit_diagnosis`. Every tool call made over MCP is persisted as a step on an "mcp" run, so the
external agent's investigation streams live into the Helix UI, and its proposed actions go through
the same remediation policy and human-approval gate.

Run: `python -m helix.mcp_server` (stdio transport). Needs DATABASE_URL. Disabled in public mode.
"""

from __future__ import annotations

import json
import sys
from typing import Any

from mcp.server.mcpserver import MCPServer
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from helix.agent.loop import RunResult
from helix.agent.prompts import render_alert
from helix.agent.tools import execute_tool
from helix.config import Settings, get_settings
from helix.db import Database
from helix.domain import Diagnosis
from helix.models import AgentRun, Incident, RunStep
from helix.observability import configure_logging, configure_tracing
from helix.services import (
    Conflict,
    NotFound,
    append_step,
    build_context,
    create_incident,
    finalize_run,
    load_incident,
    now,
)
from helix.sim.fleet import SERVICES, Metric
from helix.sim.scenarios import SCENARIOS

INSTRUCTIONS = """\
Helix is an on-call incident simulator. Typical flow: list_incidents (or inject_fault to start \
one), get_incident for the alert, then investigate with get_service_topology, query_metrics, \
query_logs, get_recent_deploys, get_feature_flags and search_runbooks, and finish with \
submit_diagnosis. Risky remediation actions wait for human approval in the Helix UI."""


def build_server(sessionmaker: async_sessionmaker[AsyncSession], settings: Settings) -> MCPServer:
    server = MCPServer("helix", instructions=INSTRUCTIONS, version="2.0.0")

    async def mcp_run(incident_id: str) -> str:
        """The incident's active "mcp" run, created on first use (race-safe via the unique
        partial index on active runs)."""
        for _ in range(3):
            async with sessionmaker() as session:
                run = await session.scalar(
                    select(AgentRun).where(
                        AgentRun.incident_id == incident_id,
                        AgentRun.status.in_(("queued", "running")),
                    )
                )
                if run is not None:
                    if run.provider != "mcp":
                        raise Conflict("the built-in agent is already investigating this incident")
                    return run.id
                run = AgentRun(
                    incident_id=incident_id,
                    provider="mcp",
                    model="external-mcp-client",
                    status="running",
                    started_at=now(),
                )
                session.add(run)
                try:
                    await session.commit()
                except IntegrityError:
                    await session.rollback()
                    continue
                return run.id
        raise RuntimeError("could not create or find the MCP run")

    async def call(incident_id: str, tool: str, args: dict[str, Any]) -> str:
        async with sessionmaker() as session:
            try:
                incident = await load_incident(session, incident_id)
            except NotFound as exc:
                return f"error: {exc}"
            ctx = build_context(incident, list(incident.actions))
        clean = {k: v for k, v in args.items() if v is not None}
        outcome = execute_tool(ctx, tool, clean)
        try:
            run_id = await mcp_run(incident_id)
        except Conflict as exc:
            return f"error: {exc}"
        await append_step(
            sessionmaker,
            run_id,
            "tool_call",
            tool,
            {"arguments": clean, "result": outcome.content[:4000], "is_error": outcome.is_error},
        )
        return outcome.content

    @server.tool()
    async def list_scenarios() -> str:
        """List injectable faults (id, title, alerting service)."""
        return json.dumps(
            [
                {"id": s.id, "title": s.title, "alert_service": s.alert.service}
                for s in SCENARIOS.values()
            ]
        )

    @server.tool()
    async def inject_fault(scenario_id: str, start_builtin_agent: bool = False) -> str:
        """Inject a fault, which fires an alert and opens an incident. By default the built-in
        agent is NOT started so you can investigate it yourself."""
        if scenario_id not in SCENARIOS:
            return f"error: unknown scenario. Known: {sorted(SCENARIOS)}"
        async with sessionmaker() as session:
            incident = await create_incident(
                session, settings, scenario_id, None, start_agent=start_builtin_agent
            )
            return json.dumps({"incident_id": incident.id, "title": incident.title})

    @server.tool()
    async def list_incidents(open_only: bool = True) -> str:
        """List recent incidents (newest first)."""
        async with sessionmaker() as session:
            stmt = select(Incident).order_by(Incident.created_at.desc()).limit(20)
            if open_only:
                stmt = stmt.where(Incident.status != "resolved")
            rows = (await session.scalars(stmt)).all()
        return json.dumps(
            [
                {"id": i.id, "title": i.title, "status": i.status, "created_at": i.created_at}
                for i in rows
            ],
            default=str,
        )

    @server.tool()
    async def get_incident(incident_id: str) -> str:
        """The alert that opened the incident, plus remediation actions so far."""
        async with sessionmaker() as session:
            try:
                incident = await load_incident(session, incident_id)
            except NotFound as exc:
                return f"error: {exc}"
            ctx = build_context(incident, list(incident.actions))
            return json.dumps(
                {
                    "id": incident.id,
                    "status": incident.status,
                    "alert": render_alert(ctx.scenario.alert, incident.alert_at),
                    "actions": [
                        {"type": a.type, "target": a.target, "status": a.status, "risk": a.risk}
                        for a in incident.actions
                    ],
                }
            )

    @server.tool()
    async def get_service_topology(incident_id: str) -> str:
        """Services, dependencies, replicas and current health."""
        return await call(incident_id, "get_service_topology", {})

    @server.tool(
        description="Metric time series for one service with baseline/current/min/max. "
        f"metric is one of: {', '.join(m.value for m in Metric)}"
    )
    async def query_metrics(
        incident_id: str, service: str, metric: str, window_minutes: int = 60
    ) -> str:
        return await call(
            incident_id,
            "query_metrics",
            {"service": service, "metric": metric, "window_minutes": window_minutes},
        )

    @server.tool()
    async def query_logs(
        incident_id: str,
        service: str,
        since_minutes: int = 30,
        level: str | None = None,
        contains: str | None = None,
        limit: int = 25,
    ) -> str:
        """Recent log lines for a service, newest first. level: INFO | WARN | ERROR."""
        return await call(
            incident_id,
            "query_logs",
            {
                "service": service,
                "since_minutes": since_minutes,
                "level": level,
                "contains": contains,
                "limit": limit,
            },
        )

    @server.tool()
    async def get_recent_deploys(
        incident_id: str, service: str | None = None, hours: int = 24
    ) -> str:
        """Releases and rollbacks in the last N hours."""
        return await call(incident_id, "get_recent_deploys", {"service": service, "hours": hours})

    @server.tool()
    async def get_feature_flags(incident_id: str, service: str | None = None) -> str:
        """Feature flags with current state and last change."""
        return await call(incident_id, "get_feature_flags", {"service": service})

    @server.tool()
    async def search_runbooks(incident_id: str, query: str, k: int = 3) -> str:
        """Keyword (BM25) search over the team's runbooks."""
        return await call(incident_id, "search_runbooks", {"query": query, "k": k})

    @server.tool()
    async def submit_diagnosis(
        incident_id: str,
        root_cause_category: str,
        root_cause_service: str,
        summary: str,
        confidence: float,
        evidence: list[str] | None = None,
        actions: list[dict[str, Any]] | None = None,
    ) -> str:
        """Finish the investigation. actions: up to 2 of {type, target, params, rationale} where
        type is restart_service | rollback_deploy | scale_service | toggle_feature_flag |
        clear_disk. Low-risk actions auto-execute; risky ones wait for human approval."""
        try:
            diagnosis = Diagnosis.model_validate(
                {
                    "root_cause_category": root_cause_category,
                    "root_cause_service": root_cause_service,
                    "summary": summary,
                    "confidence": confidence,
                    "evidence": evidence or [],
                    "actions": actions or [],
                }
            )
        except ValidationError as exc:
            return f"error: invalid diagnosis: {exc.errors()}"
        if diagnosis.root_cause_service not in SERVICES:
            return f"error: unknown service. Known: {sorted(SERVICES)}"
        try:
            run_id = await mcp_run(incident_id)
        except Conflict as exc:
            return f"error: {exc}"
        async with sessionmaker() as session:
            tool_calls = await session.scalar(
                select(func.count()).select_from(RunStep).where(RunStep.run_id == run_id)
            )
        await append_step(
            sessionmaker, run_id, "diagnosis", None, diagnosis.model_dump(mode="json")
        )
        await finalize_run(
            sessionmaker,
            settings,
            run_id,
            RunResult("completed", diagnosis, 0, tool_calls or 0, 0, 0, 0),
        )
        async with sessionmaker() as session:
            incident = await load_incident(session, incident_id)
            return json.dumps(
                {
                    "incident_status": incident.status,
                    "actions": [
                        {
                            "id": a.id,
                            "type": a.type,
                            "target": a.target,
                            "risk": a.risk,
                            "status": a.status,
                        }
                        for a in incident.actions
                        if a.run_id == run_id
                    ],
                }
            )

    return server


def main() -> None:
    settings = get_settings()
    if settings.public_mode:
        raise SystemExit("the MCP server is disabled when PUBLIC_MODE=true")
    # stdout carries the MCP protocol, so logs must go to stderr.
    configure_logging(settings, stream=sys.stderr)
    configure_tracing(settings, "mcp")
    db = Database.from_settings(settings)
    build_server(db.sessionmaker, settings).run("stdio")


if __name__ == "__main__":
    main()
