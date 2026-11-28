"""Public demo mode: visitor isolation, quotas, CSRF header, provider lock, cron auth, SSE."""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI

from helix.api.main import create_app
from helix.config import Settings
from helix.db import Database
from helix.worker import poll_once

pytestmark = pytest.mark.integration
HEADERS = {"x-helix-client": "test"}


@pytest.fixture
def public_settings(settings: Settings) -> Settings:
    return settings.model_copy(
        update={
            "public_mode": True,
            "session_secret": "test-secret-please-change",
            "limit_incidents_per_visitor_per_hour": 2,
            "limit_open_incidents_per_visitor": 5,
            "limit_runs_per_incident": 2,
            "cron_secret": "cron-secret",
            "execution_mode": "serverless",
            "slice_budget_s": 30.0,
            "stream_max_s": 5.0,
        }
    )


@pytest.fixture
async def app(db: Database, public_settings: Settings) -> AsyncIterator[FastAPI]:
    application = create_app(public_settings)
    async with application.router.lifespan_context(application):
        yield application


def client(app: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://test", headers=HEADERS
    )


async def test_visitors_are_isolated(app: FastAPI) -> None:
    async with client(app) as alice, client(app) as bob:
        r = await alice.post("/api/incidents", json={"scenario_id": "checkout-bad-deploy"})
        assert r.status_code == 201 and "helix_vid" in r.cookies
        incident_id = r.json()["id"]
        await bob.get("/api/incidents")  # bob gets his own cookie
        assert (await bob.get("/api/incidents")).json() == []
        assert (await bob.get(f"/api/incidents/{incident_id}")).status_code == 404
        tick = await alice.post("/api/tick")
        assert tick.json()["processed"] == ["done"]
        detail = (await alice.get(f"/api/incidents/{incident_id}")).json()
        action = detail["actions"][0]
        run_id = detail["runs"][0]["id"]
        assert (await bob.get(f"/api/runs/{run_id}")).status_code == 404
        assert (await bob.get(f"/api/runs/{run_id}/stream")).status_code == 404
        assert (await bob.post(f"/api/actions/{action['id']}/approve", json={})).status_code == 404
        ok = await alice.post(f"/api/actions/{action['id']}/approve", json={"decided_by": "x"})
        assert ok.status_code == 200 and ok.json()["decided_by"] == "visitor"
        assert (await bob.get("/api/fleet")).json()["open_incidents"] == 0


async def test_forged_cookie_gets_a_fresh_identity(app: FastAPI) -> None:
    async with client(app) as alice:
        await alice.post("/api/incidents", json={"scenario_id": "search-disk-full"})
        vid = alice.cookies["helix_vid"].split(".")[0]
    async with client(app) as mallory:
        mallory.cookies.set("helix_vid", f"{vid}.forgedmac", domain="test")
        assert (await mallory.get("/api/incidents")).json() == []


async def test_quotas_and_provider_lock(app: FastAPI) -> None:
    async with client(app) as c:
        config = (await c.get("/api/config")).json()
        assert config["public"] is True and config["mode"] == "serverless"
        locked = await c.post(
            "/api/incidents", json={"scenario_id": "search-disk-full", "provider": "anthropic"}
        )
        assert locked.status_code == 422
        for _ in range(2):
            assert (
                await c.post("/api/incidents", json={"scenario_id": "search-disk-full"})
            ).status_code == 201
        limited = await c.post("/api/incidents", json={"scenario_id": "search-disk-full"})
        assert limited.status_code == 429


async def test_runs_per_incident_are_capped(app: FastAPI, db: Database) -> None:
    async with client(app) as c:
        r = await c.post("/api/incidents", json={"scenario_id": "search-latency-blip"})
        incident_id = r.json()["id"]
        await c.post("/api/tick")
        assert (await c.post(f"/api/incidents/{incident_id}/runs", json={})).status_code == 201
        await c.post("/api/tick")
        capped = await c.post(f"/api/incidents/{incident_id}/runs", json={})
        assert capped.status_code == 429


async def test_state_changes_need_the_client_header(app: FastAPI) -> None:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://test"
    ) as bare:
        r = await bare.post("/api/incidents", json={"scenario_id": "search-disk-full"})
        assert r.status_code == 403
        assert (await bare.post("/api/tick")).status_code == 403
        assert (await bare.get("/api/scenarios")).status_code == 200


async def test_cron_requires_the_secret(app: FastAPI) -> None:
    async with client(app) as c:
        assert (await c.get("/api/cron/tick")).status_code == 401
        bad = await c.get("/api/cron/tick", headers={"Authorization": "Bearer nope"})
        assert bad.status_code == 401
        ok = await c.get("/api/cron/tick", headers={"Authorization": "Bearer cron-secret"})
        assert ok.status_code == 200 and ok.json()["more"] is False


async def test_stream_resumes_from_last_event_id_and_ends(app: FastAPI) -> None:
    async with client(app) as c:
        r = await c.post("/api/incidents", json={"scenario_id": "search-latency-blip"})
        incident_id = r.json()["id"]
        await c.post("/api/tick")
        run_id = (await c.get(f"/api/incidents/{incident_id}")).json()["runs"][0]["id"]
        full = (await c.get(f"/api/runs/{run_id}/stream")).text
        assert full.count("event: step") >= 5 and full.rstrip().endswith("}")
        assert "event: end" in full  # finished, nothing pending: the stream closes itself
        tail = (await c.get(f"/api/runs/{run_id}/stream", headers={"Last-Event-ID": "3"})).text
        assert "id: 3\n" not in tail and "id: 4\n" in tail


async def test_worker_mode_tick_is_a_no_op(db: Database, settings: Settings) -> None:
    application = create_app(settings)
    async with application.router.lifespan_context(application), client(application) as c:
        r = await c.post("/api/tick")
        assert r.json() == {"mode": "worker", "processed": [], "more": False}
    assert await poll_once(db.sessionmaker, settings, "w") is None
