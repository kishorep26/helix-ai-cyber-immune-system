"""Server-Sent Events: live run timelines and fleet-wide incident updates.

Postgres is the source of truth. The run stream reads `seq > last_seq` from the database,
then waits for a doorbell: a LISTEN/NOTIFY notification in worker mode, or simply a short poll
interval in serverless mode (pooled serverless connections can't LISTEN). Either way every step
reaches the browser exactly once and in order:

- each step is sent with `id: <seq>`, and a reconnecting EventSource sends `Last-Event-ID`, so
  the stream resumes where it left off
- in serverless mode the stream closes itself after `STREAM_MAX_S` (functions have a duration
  limit) and the browser reconnects transparently
- once the run is finished and the incident has no pending/queued actions, the stream sends
  `event: end` and closes, so idle tabs don't hold connections open
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy import select

from helix.api.deps import BrokerDep, DbDep, SettingsDep, VisitorDep
from helix.db import Database
from helix.events import INCIDENTS_TOPIC, run_topic
from helix.models import AgentRun, Incident, RemediationAction, RunStep

router = APIRouter(prefix="/api")
POLL_S = 1.0  # serverless doorbell interval
RESYNC_S = 5.0  # worker mode: re-read even without a notification
KEEPALIVE_S = 15.0
TERMINAL = {"completed", "failed", "budget_exceeded"}
OPEN_ACTION_STATUSES = ("pending_approval", "queued", "executing")
SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


def sse(event: str, data: dict[str, Any], event_id: int | None = None) -> str:
    prefix = f"id: {event_id}\n" if event_id is not None else ""
    return f"{prefix}event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


def _step_event(s: RunStep) -> dict[str, Any]:
    return {
        "run_id": s.run_id,
        "seq": s.seq,
        "kind": s.kind,
        "name": s.name,
        "payload": s.payload,
        "created_at": s.created_at.isoformat(),
    }


async def _read_since(db: Database, run_id: str, last_seq: int) -> tuple[list[RunStep], str, bool]:
    """New steps, the run status, and whether anything can still happen on this run."""
    async with db.sessionmaker() as session:
        steps = (
            await session.scalars(
                select(RunStep)
                .where(RunStep.run_id == run_id, RunStep.seq > last_seq)
                .order_by(RunStep.seq)
            )
        ).all()
        run = await session.get(AgentRun, run_id)
        run_status = run.status if run else "unknown"
        open_actions = await session.scalar(
            select(RemediationAction.id)
            .where(
                RemediationAction.run_id == run_id,
                RemediationAction.status.in_(OPEN_ACTION_STATUSES),
            )
            .limit(1)
        )
        live = run_status not in TERMINAL or open_actions is not None
        return list(steps), run_status, live


def _last_event_id(request: Request) -> int:
    raw = request.headers.get("last-event-id", "0")
    try:
        return max(int(raw), 0)
    except ValueError:
        return 0


@router.get("/runs/{run_id}/stream")
async def stream_run(
    run_id: str,
    request: Request,
    db: DbDep,
    broker: BrokerDep,
    settings: SettingsDep,
    visitor: VisitorDep,
) -> StreamingResponse:
    async with db.sessionmaker() as session:
        stmt = select(AgentRun.id).join(Incident).where(AgentRun.id == run_id)
        if visitor is not None:
            stmt = stmt.where(Incident.visitor_id == visitor)
        if await session.scalar(stmt) is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"run {run_id} not found")

    async def gen() -> AsyncIterator[str]:
        started = time.monotonic()
        last_seq, last_status, idle = _last_event_id(request), "", 0.0
        doorbell: contextlib.AbstractAsyncContextManager[asyncio.Queue[dict[str, Any]] | None]
        if broker is not None:
            doorbell = broker.subscribe(run_topic(run_id))  # 1. subscribe first
        else:
            doorbell = contextlib.nullcontext(None)
        async with doorbell as queue:
            while not await request.is_disconnected():
                steps, run_status, live = await _read_since(db, run_id, last_seq)  # 2. read
                for s in steps:
                    last_seq = s.seq
                    yield sse("step", _step_event(s), s.seq)
                if run_status != last_status:
                    last_status = run_status
                    yield sse("run", {"id": run_id, "status": run_status})
                if not live:
                    yield sse("end", {"id": run_id, "status": run_status})
                    return
                if settings.stream_max_s and time.monotonic() - started >= settings.stream_max_s:
                    return  # serverless: the browser reconnects with Last-Event-ID
                wait = RESYNC_S if queue is not None else POLL_S
                try:  # 3. wait for a doorbell (or poll)
                    if queue is None:
                        await asyncio.sleep(wait)
                        raise TimeoutError
                    await asyncio.wait_for(queue.get(), timeout=wait)
                    idle = 0.0
                    with contextlib.suppress(asyncio.QueueEmpty):
                        while True:  # coalesce bursts into one read
                            queue.get_nowait()
                except TimeoutError:
                    idle += wait
                    if idle >= KEEPALIVE_S:
                        idle = 0.0
                        yield ": keepalive\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream", headers=SSE_HEADERS)


@router.get("/events")
async def stream_events(
    request: Request, broker: BrokerDep, settings: SettingsDep
) -> StreamingResponse:
    """Tells the UI when to refetch the incident list.

    Every (re)connection starts with a `resync` event, so nothing is missed while disconnected.
    In serverless mode there is no LISTEN, so `resync` is sent periodically instead.
    """

    async def gen() -> AsyncIterator[str]:
        started = time.monotonic()
        doorbell: contextlib.AbstractAsyncContextManager[asyncio.Queue[dict[str, Any]] | None]
        if broker is not None:
            doorbell = broker.subscribe(INCIDENTS_TOPIC)
        else:
            doorbell = contextlib.nullcontext(None)
        async with doorbell as queue:
            yield "retry: 3000\n\n"
            yield sse("resync", {})
            while not await request.is_disconnected():
                if settings.stream_max_s and time.monotonic() - started >= settings.stream_max_s:
                    return
                if queue is None:
                    await asyncio.sleep(RESYNC_S)
                    yield sse("resync", {})
                    continue
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=KEEPALIVE_S)
                except TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                if settings.public_mode:  # don't leak other visitors' incident ids
                    yield sse("resync", {})
                else:  # only ids and statuses cross the wire; the UI refetches the rest
                    yield sse("incident", {"id": event.get("id"), "status": event.get("status")})

    return StreamingResponse(gen(), media_type="text/event-stream", headers=SSE_HEADERS)
