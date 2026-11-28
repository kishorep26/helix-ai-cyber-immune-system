"""End-to-end: inject fault via API -> worker investigates -> policy -> approval -> resolved."""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from helix.api.main import create_app
from helix.config import Settings
from helix.db import Database
from helix.events import run_topic
from helix.models import RemediationAction
from helix.services import append_step, execute_action
from helix.worker import poll_once

pytestmark = pytest.mark.integration


@pytest.fixture
async def app(db: Database, settings: Settings) -> AsyncIterator[FastAPI]:
    application = create_app(settings)
    async with application.router.lifespan_context(application):
        yield application


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    headers = {"x-helix-client": "test"}
    async with httpx.AsyncClient(transport=transport, base_url="http://test", headers=headers) as c:
        yield c


async def drain(db: Database, settings: Settings) -> int:
    n = 0
    while await poll_once(db.sessionmaker, settings, "test-worker") is not None:
        n += 1
    return n


async def test_risky_fix_waits_for_approval_then_resolves(
    client: httpx.AsyncClient, db: Database, settings: Settings
) -> None:
    r = await client.post("/api/incidents", json={"scenario_id": "checkout-bad-deploy"})
    assert r.status_code == 201
    incident_id = r.json()["id"]
    fleet = (await client.get("/api/fleet")).json()
    assert {s["name"]: s["status"] for s in fleet["services"]}["checkout-api"] == "critical"

    assert await drain(db, settings) == 1
    detail = (await client.get(f"/api/incidents/{incident_id}")).json()
    assert detail["status"] == "awaiting_approval"
    run = detail["runs"][0]
    assert run["status"] == "completed" and run["diagnosis"]["root_cause_category"] == "bad_deploy"
    [action] = detail["actions"]
    assert action["type"] == "rollback_deploy" and action["risk"] == "high"
    assert action["status"] == "pending_approval"

    trace = (await client.get(f"/api/runs/{run['id']}")).json()["trace"]
    kinds = [s["kind"] for s in trace]
    assert kinds[0] == "llm_turn" and "tool_call" in kinds and kinds[-1] == "policy"
    assert [s["seq"] for s in trace] == list(range(1, len(trace) + 1))

    approve = await client.post(f"/api/actions/{action['id']}/approve", json={"decided_by": "kp"})
    assert approve.status_code == 200 and approve.json()["status"] == "queued"
    again = await client.post(f"/api/actions/{action['id']}/approve", json={})
    assert again.status_code == 409

    assert await drain(db, settings) == 1
    detail = (await client.get(f"/api/incidents/{incident_id}")).json()
    assert detail["status"] == "resolved" and detail["resolved_at"]
    assert detail["actions"][0]["result"]["fault_resolved"] is True
    fleet = (await client.get("/api/fleet")).json()
    assert all(s["status"] == "healthy" for s in fleet["services"])


async def test_low_risk_fix_auto_executes(
    client: httpx.AsyncClient, db: Database, settings: Settings
) -> None:
    r = await client.post("/api/incidents", json={"scenario_id": "search-disk-full"})
    incident_id = r.json()["id"]
    assert await drain(db, settings) == 2  # investigate + auto-executed clear_disk
    detail = (await client.get(f"/api/incidents/{incident_id}")).json()
    assert detail["status"] == "resolved"
    assert detail["actions"][0]["decided_by"] == "policy"


async def test_rejecting_leaves_incident_unresolved(
    client: httpx.AsyncClient, db: Database, settings: Settings
) -> None:
    r = await client.post("/api/incidents", json={"scenario_id": "payments-deploy-red-herring"})
    incident_id = r.json()["id"]
    await drain(db, settings)
    action = (await client.get(f"/api/incidents/{incident_id}")).json()["actions"][0]
    rej = await client.post(f"/api/actions/{action['id']}/reject", json={"decided_by": "kp"})
    assert rej.json()["status"] == "rejected"
    detail = (await client.get(f"/api/incidents/{incident_id}")).json()
    assert detail["status"] == "unresolved"
    # A new investigation can be started on an unresolved incident.
    run = await client.post(f"/api/incidents/{incident_id}/runs", json={})
    assert run.status_code == 201
    conflict = await client.post(f"/api/incidents/{incident_id}/runs", json={})
    assert conflict.status_code == 409


async def test_backend_refuses_unapproved_risky_action(
    client: httpx.AsyncClient, db: Database, settings: Settings
) -> None:
    r = await client.post("/api/incidents", json={"scenario_id": "checkout-bad-deploy"})
    await drain(db, settings)
    async with db.sessionmaker() as s:
        action = await s.scalar(select(RemediationAction))
        assert action is not None
        action.status = "queued"  # bypass the approval endpoint entirely
        action.decided_by = "policy"
        await s.commit()
    await execute_action(db.sessionmaker, settings, action.id)
    detail = (await client.get(f"/api/incidents/{r.json()['id']}")).json()
    assert detail["actions"][0]["status"] == "blocked"
    assert detail["status"] != "resolved"


async def test_validation_and_404s(client: httpx.AsyncClient) -> None:
    assert (await client.post("/api/incidents", json={"scenario_id": "nope"})).status_code == 404
    bad = await client.post(
        "/api/incidents", json={"scenario_id": "search-disk-full", "provider": "anthropic"}
    )
    assert bad.status_code == 201  # anthropic provider builds without a key; fails at call time
    assert (await client.get("/api/incidents/missing")).status_code == 404
    assert (await client.get("/api/runs/missing")).status_code == 404
    assert (await client.post("/api/actions/missing/approve", json={})).status_code == 404
    assert len((await client.get("/api/scenarios")).json()) == 9
    assert (await client.get("/readyz")).json()["status"] == "ready"


async def test_step_notifications_reach_broker_subscribers(app: FastAPI, db: Database) -> None:
    import asyncio

    async with db.sessionmaker() as s:
        from helix.services import create_incident

        incident = await create_incident(s, app.state.settings, "search-disk-full", "fake")
        await s.refresh(incident, ["runs"])
        run_id = incident.runs[0].id
    async with app.state.broker.subscribe(run_topic(run_id)) as queue:
        seq = await append_step(db.sessionmaker, run_id, "note", None, {"message": "hi"})
        event = await asyncio.wait_for(queue.get(), timeout=5)
    assert event == {"topic": run_topic(run_id), "seq": seq}
