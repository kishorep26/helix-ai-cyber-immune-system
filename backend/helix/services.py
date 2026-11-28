"""Application services: incident lifecycle, investigation runs, approvals, action execution.

Shared by the API (inject / approve / reject), the worker (investigate / execute) and the MCP
server. Rules followed throughout:
- no DB transaction is held open across a network call (LLM requests happen between sessions)
- jobs are enqueued in the same transaction as the domain write that needs them
- worker-side writes are fenced by the job lease (`Lease`), so a worker that lost its lease
  cannot clobber the results of the worker that took the job over
- risky actions execute only after a recorded human approval; this is enforced here, not in the UI
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from helix import jobs
from helix.agent.loop import AgentConfig, RunResult, run_agent
from helix.agent.prompts import alert_title, render_alert
from helix.agent.providers.factory import build_provider
from helix.config import Risk, Settings
from helix.domain import ActionType, ProposedAction
from helix.events import INCIDENTS_TOPIC, notify, run_topic
from helix.models import AgentRun, Incident, RemediationAction, RunStep
from helix.observability import get_logger
from helix.policy import RISK_ORDER, decide
from helix.sim.engine import ExecutedAction, SimulationContext
from helix.sim.fleet import SERVICES
from helix.sim.scenarios import get_scenario

log = get_logger("helix.services")
Sessionmaker = async_sessionmaker[AsyncSession]

OPEN_STATUSES = ("investigating", "awaiting_approval", "unresolved")


class NotFound(Exception):
    pass


class Conflict(Exception):
    pass


def now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class Lease:
    """Proof that the current worker owns a job; used to fence writes."""

    job_id: int
    worker: str

    async def check(self, session: AsyncSession) -> None:
        await jobs.assert_owned(session, self.job_id, self.worker)

    async def complete(self, session: AsyncSession) -> None:
        await jobs.complete(session, self.job_id, self.worker)


# ---- simulation context ---------------------------------------------------------------------
def build_context(incident: Incident, actions: list[RemediationAction]) -> SimulationContext:
    executed = [
        ExecutedAction(
            ProposedAction(type=ActionType(a.type), target=a.target, params=a.params),
            a.executed_at,
        )
        for a in actions
        if a.status == "executed" and a.executed_at is not None
    ]
    return SimulationContext(
        scenario=get_scenario(incident.scenario_id),
        alert_at=incident.alert_at,
        now=now(),
        executed=executed,
    )


async def load_incident(session: AsyncSession, incident_id: str) -> Incident:
    incident = await session.scalar(
        select(Incident)
        .where(Incident.id == incident_id)
        .options(selectinload(Incident.runs), selectinload(Incident.actions))
        .execution_options(populate_existing=True)
    )
    if incident is None:
        raise NotFound(f"incident {incident_id} not found")
    return incident


async def _incident_changed(session: AsyncSession, incident: Incident) -> None:
    await notify(session, INCIDENTS_TOPIC, id=incident.id, status=incident.status)


# ---- step recording -------------------------------------------------------------------------
async def append_step(
    sessionmaker: Sessionmaker,
    run_id: str,
    kind: str,
    name: str | None,
    payload: dict[str, Any],
    lease: Lease | None = None,
) -> int:
    """Append one step to a run's trace (seq = max+1) and ring the doorbell. Returns seq."""
    for attempt in range(5):
        async with sessionmaker() as session:
            if lease is not None:
                await lease.check(session)
            current = await session.scalar(
                select(func.coalesce(func.max(RunStep.seq), 0)).where(RunStep.run_id == run_id)
            )
            seq = int(current or 0) + 1
            session.add(RunStep(run_id=run_id, seq=seq, kind=kind, name=name, payload=payload))
            await notify(session, run_topic(run_id), seq=seq)
            try:
                await session.commit()
            except IntegrityError:  # a concurrent writer took this seq; retry with the next
                await session.rollback()
                if attempt == 4:
                    raise
                continue
            return seq
    raise RuntimeError("unreachable")


class DbStepRecorder:
    """Agent-loop recorder that persists steps, fenced by the job lease."""

    def __init__(self, sessionmaker: Sessionmaker, run_id: str, lease: Lease | None) -> None:
        self.sessionmaker = sessionmaker
        self.run_id = run_id
        self.lease = lease

    async def record(self, kind: str, name: str | None, payload: dict[str, Any]) -> None:
        await append_step(self.sessionmaker, self.run_id, kind, name, payload, self.lease)


# ---- incident lifecycle (API / MCP side) ----------------------------------------------------
async def create_incident(
    session: AsyncSession,
    settings: Settings,
    scenario_id: str,
    provider: str | None,
    start_agent: bool = True,
) -> Incident:
    """Inject a fault: the alert fires, an incident opens and (by default) the agent is queued."""
    scenario = get_scenario(scenario_id)
    provider_impl = build_provider(settings, provider) if start_agent else None
    fired = now()
    incident = Incident(
        scenario_id=scenario.id,
        title=alert_title(scenario.alert),
        service=scenario.alert.service,
        severity=scenario.alert.severity,
        status="investigating",
        alert_at=fired,
        created_at=fired,
    )
    session.add(incident)
    await session.flush()
    if provider_impl is not None:
        run = AgentRun(
            incident_id=incident.id,
            provider=provider_impl.name,
            model=provider_impl.model,
            status="queued",
        )
        session.add(run)
        await session.flush()
        jobs.enqueue(session, "investigate", run.id)
    await _incident_changed(session, incident)
    await session.commit()
    log.info("incident_created", incident_id=incident.id, scenario=scenario.id)
    return incident


async def reinvestigate(
    session: AsyncSession, settings: Settings, incident_id: str, provider: str | None
) -> AgentRun:
    incident = await load_incident(session, incident_id)
    if any(r.status in ("queued", "running") for r in incident.runs):
        raise Conflict("an investigation is already in progress")
    provider_impl = build_provider(settings, provider)
    run = AgentRun(
        incident_id=incident.id,
        provider=provider_impl.name,
        model=provider_impl.model,
        status="queued",
    )
    session.add(run)
    await session.flush()
    jobs.enqueue(session, "investigate", run.id)
    if incident.status != "resolved":
        incident.status = "investigating"
    await _incident_changed(session, incident)
    await session.commit()
    return run


async def decide_action(
    session: AsyncSession, action_id: str, approve: bool, decided_by: str
) -> RemediationAction:
    action = await session.get(RemediationAction, action_id, populate_existing=True)
    if action is None:
        raise NotFound(f"action {action_id} not found")
    if action.status != "pending_approval":
        raise Conflict(f"action is {action.status}, not pending_approval")
    # Load the incident (which refreshes its actions) *before* mutating this action.
    incident = await load_incident(session, action.incident_id)
    action.status = "queued" if approve else "rejected"
    action.decided_by = decided_by
    action.decided_at = now()
    if approve:
        jobs.enqueue(session, "execute_action", action.id)
    _refresh_incident_status(incident)
    await _incident_changed(session, incident)
    await session.commit()
    log.info("action_decided", action_id=action.id, approved=approve, by=decided_by)
    return action


def _refresh_incident_status(incident: Incident) -> None:
    if incident.status == "resolved":
        return
    statuses = {a.status for a in incident.actions}
    if "pending_approval" in statuses:
        incident.status = "awaiting_approval"
    elif "queued" in statuses:
        incident.status = "investigating"
    else:
        incident.status = "unresolved"


# ---- worker side ----------------------------------------------------------------------------
async def run_investigation(
    sessionmaker: Sessionmaker, settings: Settings, run_id: str, lease: Lease | None = None
) -> None:
    async with sessionmaker() as session:
        run = await session.get(AgentRun, run_id)
        if run is None or run.status not in ("queued", "running"):
            log.info("investigation_skipped", run_id=run_id, status=run and run.status)
            if lease is not None:
                await lease.complete(session)
                await session.commit()
            return
        if lease is not None:
            await lease.check(session)
        restarted = run.status == "running"  # previous worker lost its lease mid-run
        incident = await load_incident(session, run.incident_id)
        run.status = "running"
        run.started_at = now()
        await notify(session, run_topic(run_id), status="running")
        await session.commit()
        ctx = build_context(incident, list(incident.actions))
        alert_prompt = render_alert(ctx.scenario.alert, incident.alert_at)
        provider_name = run.provider
    if restarted:
        await append_step(
            sessionmaker,
            run_id,
            "note",
            None,
            {"message": "previous worker lost its lease; restarting the investigation"},
            lease,
        )

    provider = build_provider(settings, provider_name)
    cfg = AgentConfig(
        max_steps=settings.agent_max_steps,
        max_tokens_total=settings.agent_max_tokens_total,
        llm_retries=settings.agent_llm_retries,
        tool_timeout_s=settings.agent_tool_timeout_s,
    )
    recorder = DbStepRecorder(sessionmaker, run_id, lease)
    # No session is open here: the agent loop makes network calls to the LLM provider.
    result = await run_agent(provider, ctx, alert_prompt, recorder, cfg)
    await finalize_run(sessionmaker, settings, run_id, result, lease)


async def finalize_run(
    sessionmaker: Sessionmaker,
    settings: Settings,
    run_id: str,
    result: RunResult,
    lease: Lease | None = None,
) -> None:
    """Persist a run's outcome and pass each proposed action through the remediation policy.

    Everything — run outcome, actions, follow-up jobs, policy trace steps and the job's
    completion — commits atomically, fenced by the lease.
    """
    async with sessionmaker() as session:
        run = await session.get(AgentRun, run_id, populate_existing=True)
        if run is None:
            raise NotFound(f"run {run_id} not found")
        incident = await load_incident(session, run.incident_id)
        run.status = result.status
        run.error = result.error
        run.steps = result.steps
        run.tool_calls = result.tool_calls
        run.input_tokens = result.input_tokens
        run.output_tokens = result.output_tokens
        run.latency_ms = result.latency_ms
        run.finished_at = now()
        run.diagnosis = result.diagnosis.model_dump(mode="json") if result.diagnosis else None
        policy_steps: list[dict[str, Any]] = []
        if result.diagnosis is not None:
            for proposed in result.diagnosis.actions:
                decision = decide(proposed, settings.auto_execute_max_risk)
                if not decision.valid:
                    status = "blocked"
                elif decision.auto_execute:
                    status = "queued"
                else:
                    status = "pending_approval"
                action = RemediationAction(
                    incident_id=incident.id,
                    run_id=run.id,
                    type=proposed.type.value,
                    target=proposed.target,
                    params=proposed.params,
                    rationale=proposed.rationale,
                    risk=decision.risk.value,
                    policy_reason=decision.reason,
                    status=status,
                    decided_by="policy" if status == "queued" else None,
                    decided_at=now() if status == "queued" else None,
                )
                session.add(action)
                incident.actions.append(action)
                await session.flush()
                if status == "queued":
                    jobs.enqueue(session, "execute_action", action.id)
                policy_steps.append(
                    {
                        "action_id": action.id,
                        "type": action.type,
                        "target": action.target,
                        "params": action.params,
                        "risk": action.risk,
                        "decision": status,
                        "reason": decision.reason,
                    }
                )
            _refresh_incident_status(incident)
        elif incident.status != "resolved":
            incident.status = "failed"
        seq = int(
            await session.scalar(
                select(func.coalesce(func.max(RunStep.seq), 0)).where(RunStep.run_id == run_id)
            )
            or 0
        )
        for step in policy_steps:
            seq += 1
            session.add(
                RunStep(run_id=run_id, seq=seq, kind="policy", name=step["type"], payload=step)
            )
        await notify(session, run_topic(run_id), seq=seq, status=result.status)
        await _incident_changed(session, incident)
        if lease is not None:
            await lease.complete(session)  # raises LeaseLost => rollback, nothing persisted
        await session.commit()
    log.info(
        "investigation_finished",
        run_id=run_id,
        status=result.status,
        steps=result.steps,
        tokens=result.input_tokens + result.output_tokens,
        latency_ms=result.latency_ms,
    )


async def execute_action(
    sessionmaker: Sessionmaker, settings: Settings, action_id: str, lease: Lease | None = None
) -> None:
    async with sessionmaker() as session:
        action = await session.get(RemediationAction, action_id)
        if action is None or action.status != "queued":
            log.info("execute_skipped", action_id=action_id, status=action and action.status)
            if lease is not None:
                await lease.complete(session)
                await session.commit()
            return
        incident = await load_incident(session, action.incident_id)
        proposed = ProposedAction(
            type=ActionType(action.type), target=action.target, params=action.params
        )
        # Backend approval gate: re-derive risk and refuse anything above the auto-execute
        # threshold that lacks a human decision, regardless of how it got to "queued".
        decision = decide(proposed, settings.auto_execute_max_risk)
        needs_human = RISK_ORDER[decision.risk] > RISK_ORDER[Risk(settings.auto_execute_max_risk)]
        human_approved = action.decided_by not in (None, "policy") and action.decided_at
        if not decision.valid or (needs_human and not human_approved):
            action.status = "blocked"
            action.result = {"error": f"refused by policy gate: {decision.reason}"}
            _refresh_incident_status(incident)
            payload: dict[str, Any] = {"action_id": action.id, **action.result}
        else:
            before = build_context(incident, list(incident.actions))
            action.status = "executed"
            action.executed_at = now()
            after = build_context(incident, list(incident.actions))
            action.result = {
                "effective": after.scenario.is_fix(proposed),
                "fault_resolved": after.is_fixed,
                "target_health_after": (
                    after.health(action.target)["status"] if action.target in SERVICES else None
                ),
                "message": (
                    "Fault cleared: telemetry back to baseline."
                    if after.is_fixed and not before.is_fixed
                    else "Action applied, but the underlying fault persists."
                ),
            }
            if after.is_fixed:
                incident.status = "resolved"
                incident.resolved_at = incident.resolved_at or now()
            else:
                _refresh_incident_status(incident)
            payload = {
                "action_id": action.id,
                "type": action.type,
                "target": action.target,
                "params": action.params,
                "decided_by": action.decided_by,
                **action.result,
            }
        seq = (
            int(
                await session.scalar(
                    select(func.coalesce(func.max(RunStep.seq), 0)).where(
                        RunStep.run_id == action.run_id
                    )
                )
                or 0
            )
            + 1
        )
        session.add(
            RunStep(run_id=action.run_id, seq=seq, kind="action", name=action.type, payload=payload)
        )
        await notify(session, run_topic(action.run_id), seq=seq)
        await _incident_changed(session, incident)
        if lease is not None:
            await lease.complete(session)
        await session.commit()
        log.info(
            "action_finished",
            action_id=action_id,
            status=action.status,
            incident_status=incident.status,
        )


async def on_job_dead(sessionmaker: Sessionmaker, job: jobs.ClaimedJob, worker: str) -> None:
    """A job exhausted its attempts: record the failure on the domain object and bury it."""
    async with sessionmaker() as session:
        message = f"gave up after {job.max_attempts} attempts"
        if job.type == "investigate":
            run = await session.get(AgentRun, job.ref_id)
            if run is not None and run.status in ("queued", "running"):
                run.status = "failed"
                run.error = message
                run.finished_at = now()
                incident = await load_incident(session, run.incident_id)
                if incident.status == "investigating":
                    incident.status = "failed"
                await _incident_changed(session, incident)
        else:
            action = await session.get(RemediationAction, job.ref_id)
            if action is not None and action.status == "queued":
                action.status = "failed"
                action.result = {"error": message}
        await jobs.bury(session, job, worker, message)
        await session.commit()
    log.error("job_dead", job_id=job.id, type=job.type, ref_id=job.ref_id)


# ---- fleet view -----------------------------------------------------------------------------
async def fleet_state(session: AsyncSession) -> dict[str, Any]:
    incidents = (
        await session.scalars(
            select(Incident)
            .where(Incident.status.in_(OPEN_STATUSES))
            .options(selectinload(Incident.actions))
        )
    ).all()
    contexts = [build_context(i, list(i.actions)) for i in incidents]
    rank = {"healthy": 0, "degraded": 1, "critical": 2}
    services = []
    for svc in SERVICES.values():
        status, replicas = "healthy", svc.replicas
        breaches: list[str] = []
        for ctx in contexts:
            h = ctx.health(svc.name)
            replicas = max(replicas, ctx.replicas(svc.name))
            if rank[h["status"]] > rank[status]:
                status = h["status"]
            breaches.extend(b for b in h["breaches"] if b not in breaches)
        services.append(
            {
                "name": svc.name,
                "kind": svc.kind,
                "team": svc.team,
                "replicas": replicas,
                "depends_on": list(svc.depends_on),
                "status": status,
                "breaches": breaches,
            }
        )
    return {"services": services, "open_incidents": len(incidents)}
