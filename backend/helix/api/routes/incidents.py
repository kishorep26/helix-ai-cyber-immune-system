"""Incident, run, action and fleet endpoints."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from helix.api.deps import SessionDep, SettingsDep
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
)
from helix.services import (
    Conflict,
    NotFound,
    create_incident,
    decide_action,
    fleet_state,
    load_incident,
    reinvestigate,
)
from helix.sim.scenarios import SCENARIOS, Scenario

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


@router.get("/fleet", response_model=FleetOut)
async def get_fleet(session: SessionDep) -> FleetOut:
    return FleetOut.model_validate(await fleet_state(session))


@router.get("/incidents", response_model=list[IncidentSummaryOut])
async def list_incidents(session: SessionDep, limit: int = 50) -> list[IncidentSummaryOut]:
    incidents = (
        await session.scalars(
            select(Incident)
            .order_by(Incident.created_at.desc())
            .limit(min(max(limit, 1), 200))
            .options(selectinload(Incident.runs), selectinload(Incident.actions))
        )
    ).all()
    return [
        _summary(
            i,
            i.runs[-1].status if i.runs else None,
            sum(a.status == "pending_approval" for a in i.actions),
        )
        for i in incidents
    ]


@router.post("/incidents", response_model=IncidentSummaryOut, status_code=201)
async def inject_fault(
    body: CreateIncidentIn, session: SessionDep, settings: SettingsDep
) -> IncidentSummaryOut:
    if body.scenario_id not in SCENARIOS:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"unknown scenario {body.scenario_id}")
    try:
        incident = await create_incident(session, settings, body.scenario_id, body.provider)
    except ValueError as exc:  # bad provider override / missing key
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    return _summary(incident, "queued", 0)


@router.get("/incidents/{incident_id}", response_model=IncidentDetailOut)
async def get_incident(incident_id: str, session: SessionDep) -> IncidentDetailOut:
    try:
        incident = await load_incident(session, incident_id)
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
    session: SessionDep,
    settings: SettingsDep,
    provider: str | None = None,
) -> RunOut:
    try:
        run = await reinvestigate(session, settings, incident_id, provider)
    except NotFound as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except Conflict as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    return RunOut.model_validate(run)


@router.get("/runs/{run_id}", response_model=RunDetailOut)
async def get_run(run_id: str, session: SessionDep) -> RunDetailOut:
    run = await session.scalar(
        select(AgentRun).where(AgentRun.id == run_id).options(selectinload(AgentRun.trace))
    )
    if run is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"run {run_id} not found")
    data = RunOut.model_validate(run).model_dump()
    return RunDetailOut(**data, trace=[RunStepOut.model_validate(s) for s in run.trace])


async def _decide(
    action_id: str, approve: bool, body: DecisionIn, session: SessionDep
) -> ActionOut:
    try:
        action = await decide_action(session, action_id, approve, body.decided_by)
    except NotFound as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except Conflict as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    return ActionOut.model_validate(action)


@router.post("/actions/{action_id}/approve", response_model=ActionOut)
async def approve_action(action_id: str, body: DecisionIn, session: SessionDep) -> ActionOut:
    return await _decide(action_id, True, body, session)


@router.post("/actions/{action_id}/reject", response_model=ActionOut)
async def reject_action(action_id: str, body: DecisionIn, session: SessionDep) -> ActionOut:
    return await _decide(action_id, False, body, session)
