"""Application services: incident lifecycle, investigation runs, approvals, action execution.

Shared by the API (inject / approve / reject / tick), the worker and the MCP server.
Rules followed throughout:
- no DB transaction is held open across a network call (LLM requests happen between sessions)
- jobs are enqueued in the same transaction as the domain write that needs them, idempotently
- worker-side writes are fenced by the job lease (`Lease`), so a worker that lost its lease
  cannot clobber the results of the worker that took the job over
- state transitions are single conditional UPDATEs (`... WHERE status = 'x' RETURNING`), never
  read-check-write, so concurrent approvals/rejections/executions cannot both win
- risky actions execute only after a recorded human approval; this is enforced here, not in the UI
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from helix import jobs
from helix.agent.loop import AgentConfig, AgentSession, RunResult
from helix.agent.prompts import alert_title, render_alert
from helix.agent.providers.factory import build_provider
from helix.config import Risk, Settings
from helix.domain import ActionType, ProposedAction
from helix.events import INCIDENTS_TOPIC, notify, run_topic
from helix.models import AgentRun, Incident, RemediationAction, RunStep
from helix.observability import get_logger
from helix.policy import RISK_ORDER, PolicyFacts, decide
from helix.sim.engine import ExecutedAction, SimulationContext
from helix.sim.fleet import SERVICES
from helix.sim.scenarios import get_scenario

log = get_logger("helix.services")
Sessionmaker = async_sessionmaker[AsyncSession]

OPEN_STATUSES = ("investigating", "awaiting_approval", "unresolved")
ACTIVE_RUN_STATUSES = ("queued", "running")
SliceOutcome = Literal["done", "yielded", "skipped"]


class NotFound(Exception):
    pass


class Conflict(Exception):
    pass


class LimitExceeded(Exception):
    """A public-mode quota was hit (HTTP 429)."""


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


# ---- sanitising ---------------------------------------------------------------------------------
def sanitize(value: Any, max_str: int = 20_000) -> Any:
    """Make model-produced data safe for JSONB: no NUL characters, bounded string sizes."""
    if isinstance(value, str):
        cleaned = value.replace("\x00", "")
        return cleaned if len(cleaned) <= max_str else cleaned[:max_str] + "…"
    if isinstance(value, dict):
        return {str(sanitize(k, 200)): sanitize(v, max_str) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [sanitize(v, max_str) for v in value]
    return value


def _short(value: str | None, limit: int = 64) -> str | None:
    if value is None:
        return None
    cleaned = value.replace("\x00", "")
    return cleaned[:limit]


# ---- simulation context -----------------------------------------------------------------------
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


async def load_incident(
    session: AsyncSession, incident_id: str, visitor_id: str | None = None
) -> Incident:
    """Load an incident; in public mode (`visitor_id` given) only the visitor's own."""
    stmt = (
        select(Incident)
        .where(Incident.id == incident_id)
        .options(selectinload(Incident.runs), selectinload(Incident.actions))
        .execution_options(populate_existing=True)
    )
    if visitor_id is not None:
        stmt = stmt.where(Incident.visitor_id == visitor_id)
    incident = await session.scalar(stmt)
    if incident is None:
        raise NotFound(f"incident {incident_id} not found")
    return incident


async def _incident_changed(session: AsyncSession, incident: Incident) -> None:
    await notify(session, INCIDENTS_TOPIC, id=incident.id, status=incident.status)


def _auto_executed_count(incident: Incident) -> int:
    return sum(1 for a in incident.actions if a.decided_by == "policy")


def policy_facts(
    incident: Incident, ctx: SimulationContext, root_cause_service: str | None, settings: Settings
) -> PolicyFacts:
    return PolicyFacts.from_context(
        ctx,
        root_cause_service,
        auto_executed_so_far=_auto_executed_count(incident),
        max_auto_actions=settings.max_auto_actions_per_incident,
    )


# ---- step recording ---------------------------------------------------------------------------
async def _next_seq(session: AsyncSession, run_id: str) -> int:
    current = await session.scalar(
        select(func.coalesce(func.max(RunStep.seq), 0)).where(RunStep.run_id == run_id)
    )
    return int(current or 0) + 1


async def append_step(
    sessionmaker: Sessionmaker,
    run_id: str,
    kind: str,
    name: str | None,
    payload: dict[str, Any],
    lease: Lease | None = None,
) -> int:
    """Append one step to a run's trace (seq = max+1) and ring the doorbell. Returns seq."""
    payload = sanitize(payload)
    for attempt in range(5):
        async with sessionmaker() as session:
            if lease is not None:
                await lease.check(session)
            seq = await _next_seq(session, run_id)
            session.add(
                RunStep(run_id=run_id, seq=seq, kind=kind, name=_short(name), payload=payload)
            )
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


# ---- quotas (public mode) ---------------------------------------------------------------------
async def check_daily_budget(session: AsyncSession, settings: Settings) -> None:
    since = now() - timedelta(days=1)
    runs, tokens = (
        await session.execute(
            select(
                func.count(AgentRun.id),
                func.coalesce(func.sum(AgentRun.input_tokens + AgentRun.output_tokens), 0),
            ).where(AgentRun.created_at >= since, AgentRun.provider != "fake")
        )
    ).one()
    if runs >= settings.daily_run_budget:
        raise LimitExceeded("the demo's daily run budget is used up; try again tomorrow")
    if tokens >= settings.daily_token_budget:
        raise LimitExceeded("the demo's daily token budget is used up; try again tomorrow")


async def check_incident_quotas(
    session: AsyncSession, settings: Settings, visitor_id: str, client_hash: str | None
) -> None:
    hour_ago = now() - timedelta(hours=1)
    by_visitor = await session.scalar(
        select(func.count(Incident.id)).where(
            Incident.visitor_id == visitor_id, Incident.created_at >= hour_ago
        )
    )
    if (by_visitor or 0) >= settings.limit_incidents_per_visitor_per_hour:
        raise LimitExceeded("too many incidents from this browser in the last hour")
    if client_hash is not None:
        by_ip = await session.scalar(
            select(func.count(Incident.id)).where(
                Incident.client_hash == client_hash, Incident.created_at >= hour_ago
            )
        )
        if (by_ip or 0) >= settings.limit_incidents_per_ip_per_hour:
            raise LimitExceeded("too many incidents from this network in the last hour")
    open_count = await session.scalar(
        select(func.count(Incident.id)).where(
            Incident.visitor_id == visitor_id, Incident.status.in_(OPEN_STATUSES)
        )
    )
    if (open_count or 0) >= settings.limit_open_incidents_per_visitor:
        raise LimitExceeded("resolve or wait out your open incidents before injecting more")


# ---- incident lifecycle (API / MCP side) ------------------------------------------------------
async def create_incident(
    session: AsyncSession,
    settings: Settings,
    scenario_id: str,
    provider: str | None,
    start_agent: bool = True,
    visitor_id: str | None = None,
    client_hash: str | None = None,
) -> Incident:
    """Inject a fault: the alert fires, an incident opens and (by default) the agent is queued."""
    scenario = get_scenario(scenario_id)
    provider_impl = build_provider(settings, provider) if start_agent else None
    if settings.public_mode and visitor_id is not None:
        await check_incident_quotas(session, settings, visitor_id, client_hash)
        if provider_impl is not None and provider_impl.name != "fake":
            await check_daily_budget(session, settings)
    fired = now()
    incident = Incident(
        scenario_id=scenario.id,
        title=alert_title(scenario.alert),
        service=scenario.alert.service,
        severity=scenario.alert.severity,
        status="investigating",
        visitor_id=visitor_id,
        client_hash=client_hash,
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
        await jobs.enqueue(session, "investigate", run.id, dedupe_key=f"run:{run.id}")
    await _incident_changed(session, incident)
    await session.commit()
    log.info("incident_created", incident_id=incident.id, scenario=scenario.id)
    return incident


async def reinvestigate(
    session: AsyncSession,
    settings: Settings,
    incident_id: str,
    provider: str | None,
    visitor_id: str | None = None,
) -> AgentRun:
    incident = await load_incident(session, incident_id, visitor_id)
    provider_impl = build_provider(settings, provider)
    if settings.public_mode:
        if len(incident.runs) >= settings.limit_runs_per_incident:
            raise LimitExceeded(
                f"at most {settings.limit_runs_per_incident} investigations per incident"
            )
        if provider_impl.name != "fake":
            await check_daily_budget(session, settings)
    run = AgentRun(
        incident_id=incident.id,
        provider=provider_impl.name,
        model=provider_impl.model,
        status="queued",
    )
    session.add(run)
    try:
        await session.flush()  # the partial unique index rejects a second active run
    except IntegrityError as exc:
        await session.rollback()
        raise Conflict("an investigation is already in progress") from exc
    await jobs.enqueue(session, "investigate", run.id, dedupe_key=f"run:{run.id}")
    if incident.status != "resolved":
        incident.status = "investigating"
    await _incident_changed(session, incident)
    await session.commit()
    return run


async def decide_action(
    session: AsyncSession,
    action_id: str,
    approve: bool,
    decided_by: str,
    visitor_id: str | None = None,
) -> RemediationAction:
    """Approve or reject atomically: exactly one decision can ever win."""
    owner = select(RemediationAction.id).join(Incident).where(RemediationAction.id == action_id)
    if visitor_id is not None:
        owner = owner.where(Incident.visitor_id == visitor_id)
    if await session.scalar(owner) is None:
        raise NotFound(f"action {action_id} not found")
    decided = await session.scalar(
        update(RemediationAction)
        .where(RemediationAction.id == action_id, RemediationAction.status == "pending_approval")
        .values(
            status="queued" if approve else "rejected",
            decided_by=_short(decided_by),
            decided_at=now(),
        )
        .returning(RemediationAction.id)
    )
    if decided is None:
        await session.rollback()
        current = await session.scalar(
            select(RemediationAction.status).where(RemediationAction.id == action_id)
        )
        raise Conflict(f"action is {current}, not pending_approval")
    if approve:
        await jobs.enqueue(session, "execute_action", action_id, dedupe_key=f"exec:{action_id}")
    action = await session.get(RemediationAction, action_id, populate_existing=True)
    assert action is not None
    incident = await load_incident(session, action.incident_id)
    _refresh_incident_status(incident)
    await _incident_changed(session, incident)
    await session.commit()
    log.info("action_decided", action_id=action_id, approved=approve, by=decided_by)
    return action


def _refresh_incident_status(incident: Incident) -> None:
    if incident.status == "resolved":
        return
    statuses = {a.status for a in incident.actions}
    if any(r.status in ACTIVE_RUN_STATUSES for r in incident.runs):
        incident.status = "investigating"
    elif "pending_approval" in statuses:
        incident.status = "awaiting_approval"
    elif statuses & {"queued", "executing"}:
        incident.status = "investigating"
    else:
        incident.status = "unresolved"


# ---- worker side ------------------------------------------------------------------------------
def agent_config(settings: Settings) -> AgentConfig:
    return AgentConfig(
        max_steps=settings.agent_max_steps,
        max_tokens_total=settings.agent_max_tokens_total,
        llm_retries=settings.agent_llm_retries,
        retry_max_delay_s=settings.agent_retry_max_delay_s,
        tool_timeout_s=settings.agent_tool_timeout_s,
        max_run_s=settings.agent_max_run_s,
    )


async def _save_session(
    sessionmaker: Sessionmaker, run_id: str, agent: AgentSession, lease: Lease | None
) -> None:
    c = agent.c
    async with sessionmaker() as session:
        if lease is not None:
            await lease.check(session)
        await session.execute(
            update(AgentRun)
            .where(AgentRun.id == run_id)
            .values(
                state=sanitize(agent.dump(), max_str=1_000_000),
                steps=c.steps,
                tool_calls=c.tool_calls,
                input_tokens=c.input_tokens,
                output_tokens=c.output_tokens,
                latency_ms=c.active_ms,
                retries=c.retries,
            )
        )
        await session.commit()


async def run_investigation(
    sessionmaker: Sessionmaker,
    settings: Settings,
    run_id: str,
    lease: Lease | None = None,
    deadline: float | None = None,
) -> SliceOutcome:
    """Advance an investigation. With a `deadline` (time.monotonic) it stops between LLM turns
    once the deadline passes and returns "yielded"; the persisted session resumes next time."""
    async with sessionmaker() as session:
        run = await session.get(AgentRun, run_id)
        if run is None or run.status not in ACTIVE_RUN_STATUSES:
            log.info("investigation_skipped", run_id=run_id, status=run and run.status)
            if lease is not None:
                await lease.complete(session)
                await session.commit()
            return "skipped"
        if lease is not None:
            await lease.check(session)
        incident = await load_incident(session, run.incident_id)
        first_slice = run.status == "queued"
        if first_slice:
            run.status = "running"
            run.started_at = now()
            await notify(session, run_topic(run_id), status="running")
        state = run.state
        provider_name = run.provider
        spent = (run.steps, run.tool_calls, run.input_tokens, run.output_tokens, run.latency_ms)
        visitor_id = incident.visitor_id
        await session.commit()
        ctx = build_context(incident, list(incident.actions))
        alert_prompt = render_alert(ctx.scenario.alert, incident.alert_at)

    if settings.public_mode and visitor_id is not None and provider_name != "fake":
        async with sessionmaker() as session:
            try:
                await check_daily_budget(session, settings)
            except LimitExceeded as exc:
                stopped = RunResult("failed", None, *spent, str(exc))
                await finalize_run(sessionmaker, settings, run_id, stopped, lease)
                return "done"

    provider = build_provider(settings, provider_name)
    recorder = DbStepRecorder(sessionmaker, run_id, lease)
    cfg = agent_config(settings)
    if state is None:
        agent = AgentSession.start(provider, ctx, alert_prompt, recorder, cfg)
    else:
        agent = AgentSession.resume(provider, ctx, recorder, cfg, state)
        if not first_slice and deadline is None:  # worker mode: recovering after a crash
            await recorder.record("note", None, {"message": f"resumed at turn {agent.c.steps}"})

    # No DB session is open while the loop runs: it makes network calls to the LLM provider.
    while True:
        result = await agent.step()
        if result is not None:
            await finalize_run(sessionmaker, settings, run_id, result, lease)
            return "done"
        await _save_session(sessionmaker, run_id, agent, lease)
        if deadline is not None and time.monotonic() >= deadline:
            return "yielded"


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
        ctx = build_context(incident, list(incident.actions))
        run.status = result.status
        run.error = _short(result.error, 2000)
        run.steps = result.steps
        run.tool_calls = result.tool_calls
        run.input_tokens = result.input_tokens
        run.output_tokens = result.output_tokens
        run.latency_ms = result.latency_ms
        run.retries = result.retries
        run.finished_at = now()
        run.state = None  # the trace is in run_steps; the conversation is no longer needed
        served = [m for m in result.served_by if m != run.model]
        if served:
            run.model = _short(f"{run.model} (fallback: {', '.join(served)})") or run.model
        run.diagnosis = (
            sanitize(result.diagnosis.model_dump(mode="json")) if result.diagnosis else None
        )
        policy_steps: list[dict[str, Any]] = []
        if result.diagnosis is not None:
            for proposed in result.diagnosis.actions:
                facts = policy_facts(incident, ctx, result.diagnosis.root_cause_service, settings)
                decision = decide(proposed, settings.auto_execute_max_risk, facts)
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
                    target=_short(proposed.target) or "",
                    params=sanitize(proposed.params),
                    rationale=sanitize(proposed.rationale, 500),
                    risk=decision.risk.value,
                    policy_reason=sanitize(decision.reason, 500),
                    status=status,
                    decided_by="policy" if status == "queued" else None,
                    decided_at=now() if status == "queued" else None,
                )
                session.add(action)
                incident.actions.append(action)
                await session.flush()
                if status == "queued":
                    await jobs.enqueue(
                        session, "execute_action", action.id, dedupe_key=f"exec:{action.id}"
                    )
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
        seq = await _next_seq(session, run_id) - 1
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
) -> SliceOutcome:
    async with sessionmaker() as session:
        # Claim: only one executor can move queued -> executing (the row lock serialises racers).
        claimed = await session.scalar(
            update(RemediationAction)
            .where(RemediationAction.id == action_id, RemediationAction.status == "queued")
            .values(status="executing")
            .returning(RemediationAction.id)
        )
        if claimed is None:
            await session.rollback()
            log.info("execute_skipped", action_id=action_id)
            if lease is not None:
                await lease.complete(session)
                await session.commit()
            return "skipped"
        action = await session.get(RemediationAction, action_id, populate_existing=True)
        assert action is not None
        incident = await load_incident(session, action.incident_id)
        proposed = ProposedAction(
            type=ActionType(action.type), target=action.target, params=action.params
        )
        # Backend approval gate: the stricter of the recorded risk and a fresh assessment must
        # be within the auto-execute threshold, or a human must have decided.
        ctx = build_context(incident, list(incident.actions))
        diagnosed = next(
            (
                (r.diagnosis or {}).get("root_cause_service")
                for r in incident.runs
                if r.id == action.run_id
            ),
            None,
        )
        facts = PolicyFacts.from_context(ctx, diagnosed)
        decision = decide(proposed, settings.auto_execute_max_risk, facts)
        try:
            recorded = Risk(action.risk)
        except ValueError:
            recorded = Risk.HIGH
        risk = max(decision.risk, recorded, key=lambda r: RISK_ORDER[r])
        needs_human = RISK_ORDER[risk] > RISK_ORDER[Risk(settings.auto_execute_max_risk)]
        human_approved = action.decided_by not in (None, "policy") and action.decided_at
        if not decision.valid or (needs_human and not human_approved):
            action.status = "blocked"
            action.result = {"error": f"refused by policy gate: {decision.reason}"}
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
            payload = {
                "action_id": action.id,
                "type": action.type,
                "target": action.target,
                "params": action.params,
                "decided_by": action.decided_by,
                **action.result,
            }
        _refresh_incident_status(incident)
        seq = await _next_seq(session, action.run_id)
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
    return "done"


async def on_job_dead(
    sessionmaker: Sessionmaker, job: jobs.ClaimedJob, worker: str, reason: str | None = None
) -> None:
    """A job is out of attempts (or failed permanently): bury it, then record the failure.

    Fenced: if another worker owns the job now, nothing is written.
    """
    message = reason or f"gave up after {job.max_attempts} attempts"
    async with sessionmaker() as session:
        if not await jobs.bury(session, job, worker, message):
            await session.rollback()
            log.warning("bury_skipped_lease_lost", job_id=job.id)
            return
        if job.type == "investigate":
            run = await session.get(AgentRun, job.ref_id)
            if run is not None and run.status in ACTIVE_RUN_STATUSES:
                run.status = "failed"
                run.error = _short(message, 2000)
                run.finished_at = now()
                run.state = None
                incident = await load_incident(session, run.incident_id)
                if incident.status == "investigating":
                    incident.status = "failed"
                await _incident_changed(session, incident)
        else:
            action = await session.get(RemediationAction, job.ref_id)
            if action is not None and action.status in ("queued", "executing"):
                action.status = "failed"
                action.result = {"error": message}
        await session.commit()
    log.error("job_dead", job_id=job.id, type=job.type, ref_id=job.ref_id, reason=message)


# ---- fleet view -------------------------------------------------------------------------------
async def fleet_state(session: AsyncSession, visitor_id: str | None = None) -> dict[str, Any]:
    stmt = (
        select(Incident)
        .where(Incident.status.in_(OPEN_STATUSES))
        .options(selectinload(Incident.actions))
    )
    if visitor_id is not None:
        stmt = stmt.where(Incident.visitor_id == visitor_id)
    incidents = (await session.scalars(stmt)).all()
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
