"""Incident, run, action and fleet endpoints."""

from __future__ import annotations

import hmac
from typing import Any

from fastapi import APIRouter, Header, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from helix.api.deps import DbDep, SessionDep, SettingsDep, VisitorDep
from helix.api.visitor import client_hash
from helix.models import AgentRun, Incident
from helix.schemas import (
    ActionOut,
    CreateIncidentIn,
    DecisionIn,
    FleetOut,
    IncidentDetailOut,
    IncidentOut,
    IncidentSummaryOut,
    RunDetailOut,
    RunOut,
    RunStepOut,
    ScenarioOut,
    StartRunIn,
)
from helix.services import (
    Conflict,
    LimitExceeded,
    NotFound,
    create_incident,
    decide_action,
    fleet_state,
    load_incident,
    reinvestigate,
)
from helix.sim.scenarios import SCENARIOS, Scenario
from helix.worker import run_slice

router = APIRouter(prefix="/api")


def _scenario_out(s: Scenario) -> ScenarioOut:
    return ScenarioOut(
        id=s.id,
        title=s.title,
        description=s.description,
        alert_service=s.alert.service,
        severity=s.alert.severity,
    )


def _summary(i: Incident, latest_run_status: str | None, pending: int) -> IncidentSummaryOut:
    return IncidentSummaryOut(
        **IncidentOut.model_validate(i).model_dump(),
        latest_run_status=latest_run_status,
        pending_approvals=pending,
    )


@router.get("/scenarios", response_model=list[ScenarioOut])
async def list_scenarios() -> list[ScenarioOut]:
    return [_scenario_out(s) for s in SCENARIOS.values()]


@router.get("/config")
async def get_config(settings: SettingsDep) -> dict[str, object]:
    """What the UI needs to know about this deployment (no secrets)."""
    return {
        "mode": settings.execution_mode,
        "public": settings.public_mode,
        "provider": settings.resolved_provider().value,
        "limits": (
            {
                "incidents_per_hour": settings.limit_incidents_per_visitor_per_hour,
                "runs_per_incident": settings.limit_runs_per_incident,
                "open_incidents": settings.limit_open_incidents_per_visitor,
            }
            if settings.public_mode
            else None
        ),
    }


@router.get("/fleet", response_model=FleetOut)
async def get_fleet(session: SessionDep, visitor: VisitorDep) -> FleetOut:
    return FleetOut.model_validate(await fleet_state(session, visitor))


@router.get("/incidents", response_model=list[IncidentSummaryOut])
async def list_incidents(
    session: SessionDep, visitor: VisitorDep, limit: int = 50
) -> list[IncidentSummaryOut]:
    stmt = (
        select(Incident)
        .order_by(Incident.created_at.desc())
        .limit(min(max(limit, 1), 200))
        .options(selectinload(Incident.runs), selectinload(Incident.actions))
    )
    if visitor is not None:
        stmt = stmt.where(Incident.visitor_id == visitor)
    incidents = (await session.scalars(stmt)).all()
    return [
        _summary(
            i,
            i.runs[-1].status if i.runs else None,
            sum(a.status == "pending_approval" for a in i.actions),
        )
        for i in incidents
    ]


def _provider_override(requested: str | None, settings: Any) -> str | None:
    if requested is not None and settings.public_mode:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "provider overrides are disabled in public mode"
        )
    return requested


@router.post("/incidents", response_model=IncidentSummaryOut, status_code=201)
async def inject_fault(
    body: CreateIncidentIn,
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
    visitor: VisitorDep,
) -> IncidentSummaryOut:
    if body.scenario_id not in SCENARIOS:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"unknown scenario {body.scenario_id}")
    provider = _provider_override(body.provider, settings)
    try:
        incident = await create_incident(
            session,
            settings,
            body.scenario_id,
            provider,
            visitor_id=visitor,
            client_hash=client_hash(request, settings) if settings.public_mode else None,
        )
    except LimitExceeded as exc:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, str(exc)) from exc
    except ValueError as exc:  # bad provider override / missing key
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    return _summary(incident, "queued", 0)


@router.get("/incidents/{incident_id}", response_model=IncidentDetailOut)
async def get_incident(
    incident_id: str, session: SessionDep, visitor: VisitorDep
) -> IncidentDetailOut:
    try:
        incident = await load_incident(session, incident_id, visitor)
    except NotFound as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    return IncidentDetailOut(
        id=incident.id,
        scenario_id=incident.scenario_id,
        title=incident.title,
        service=incident.service,
        severity=incident.severity,
        status=incident.status,
        alert_at=incident.alert_at,
        created_at=incident.created_at,
        resolved_at=incident.resolved_at,
        injected_fault=_scenario_out(SCENARIOS[incident.scenario_id]),
        runs=[RunOut.model_validate(r) for r in incident.runs],
        actions=[ActionOut.model_validate(a) for a in incident.actions],
    )


@router.post("/incidents/{incident_id}/runs", response_model=RunOut, status_code=201)
async def start_run(
    incident_id: str,
    body: StartRunIn,
    session: SessionDep,
    settings: SettingsDep,
    visitor: VisitorDep,
) -> RunOut:
    """Re-investigate. Takes a JSON body (and, like every POST, the X-Helix-Client header),
    so a cross-site form or image tag cannot trigger a paid LLM run."""
    provider = _provider_override(body.provider, settings)
    try:
        run = await reinvestigate(session, settings, incident_id, provider, visitor)
    except NotFound as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except Conflict as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except LimitExceeded as exc:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    return RunOut.model_validate(run)


@router.get("/runs/{run_id}", response_model=RunDetailOut)
async def get_run(run_id: str, session: SessionDep, visitor: VisitorDep) -> RunDetailOut:
    stmt = (
        select(AgentRun)
        .join(Incident)
        .where(AgentRun.id == run_id)
        .options(selectinload(AgentRun.trace))
    )
    if visitor is not None:
        stmt = stmt.where(Incident.visitor_id == visitor)
    run = await session.scalar(stmt)
    if run is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"run {run_id} not found")
    data = RunOut.model_validate(run).model_dump()
    return RunDetailOut(**data, trace=[RunStepOut.model_validate(s) for s in run.trace])


async def _decide(
    action_id: str, approve: bool, body: DecisionIn, session: SessionDep, visitor: str | None
) -> ActionOut:
    decided_by = "visitor" if visitor is not None else body.decided_by
    try:
        action = await decide_action(session, action_id, approve, decided_by, visitor)
    except NotFound as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except Conflict as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    return ActionOut.model_validate(action)


@router.post("/actions/{action_id}/approve", response_model=ActionOut)
async def approve_action(
    action_id: str, body: DecisionIn, session: SessionDep, visitor: VisitorDep
) -> ActionOut:
    return await _decide(action_id, True, body, session, visitor)


@router.post("/actions/{action_id}/reject", response_model=ActionOut)
async def reject_action(
    action_id: str, body: DecisionIn, session: SessionDep, visitor: VisitorDep
) -> ActionOut:
    return await _decide(action_id, False, body, session, visitor)


@router.post("/tick")
async def tick(db: DbDep, settings: SettingsDep) -> dict[str, object]:
    """Serverless mode: advance queued work for up to `SLICE_BUDGET_S` seconds.

    The UI calls this while it has an active run on screen; a daily cron is the backstop. It
    only processes work that was already authorised (queued runs and approved actions), so
    calling it cannot create cost on its own.
    """
    if settings.execution_mode != "serverless":
        return {"mode": settings.execution_mode, "processed": [], "more": False}
    return {"mode": "serverless", **await run_slice(db.sessionmaker, settings)}


@router.get("/cron/tick")
async def cron_tick(
    db: DbDep, settings: SettingsDep, authorization: str | None = Header(default=None)
) -> dict[str, object]:
    """Vercel Cron backstop (GET with `Authorization: Bearer $CRON_SECRET`)."""
    expected = f"Bearer {settings.cron_secret}" if settings.cron_secret else None
    if expected is None or not hmac.compare_digest(authorization or "", expected):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "unauthorized")
    return await run_slice(db.sessionmaker, settings)
