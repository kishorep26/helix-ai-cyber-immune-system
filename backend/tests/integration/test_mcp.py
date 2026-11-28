"""MCP server, driven in-process by the official MCP client."""

from __future__ import annotations

import json

import pytest
from mcp import Client
from sqlalchemy import select

from helix.config import Settings
from helix.db import Database
from helix.mcp_server import build_server
from helix.models import AgentRun, RemediationAction, RunStep

pytestmark = pytest.mark.integration


def text_of(result: object) -> str:
    return result.content[0].text  # type: ignore[attr-defined]


async def test_external_agent_investigates_over_mcp(db: Database, settings: Settings) -> None:
    server = build_server(db.sessionmaker, settings)
    async with Client(server) as client:
        names = {t.name for t in (await client.list_tools()).tools}
        assert {"inject_fault", "query_logs", "submit_diagnosis", "search_runbooks"} <= names

        created = json.loads(
            text_of(await client.call_tool("inject_fault", {"scenario_id": "search-disk-full"}))
        )
        incident_id = created["incident_id"]
        logs = json.loads(
            text_of(
                await client.call_tool(
                    "query_logs",
                    {"incident_id": incident_id, "service": "search-svc", "level": "ERROR"},
                )
            )
        )
        assert any("No space left" in ln for ln in logs["lines"])
        bad = text_of(
            await client.call_tool(
                "query_metrics",
                {"incident_id": incident_id, "service": "search-svc", "metric": "nope"},
            )
        )
        assert bad.startswith("error")
        outcome = json.loads(
            text_of(
                await client.call_tool(
                    "submit_diagnosis",
                    {
                        "incident_id": incident_id,
                        "root_cause_category": "disk_full",
                        "root_cause_service": "search-svc",
                        "summary": "debug logs filled the volume",
                        "confidence": 0.9,
                        "actions": [{"type": "clear_disk", "target": "search-svc"}],
                    },
                )
            )
        )
    assert outcome["actions"][0]["status"] == "queued"  # low risk => auto-approved by policy
    async with db.sessionmaker() as s:
        run = await s.scalar(select(AgentRun))
        assert run is not None and run.provider == "mcp" and run.status == "completed"
        kinds = [st.kind for st in (await s.scalars(select(RunStep).order_by(RunStep.seq))).all()]
        assert kinds == ["tool_call", "tool_call", "diagnosis", "policy"]
        assert (await s.scalar(select(RemediationAction))) is not None
