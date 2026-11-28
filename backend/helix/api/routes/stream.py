"""Server-Sent Events: live run timelines and fleet-wide incident updates.

The run stream subscribes to the in-process broker *first*, then reads steps from Postgres with
`seq > last_seq`. Each notification (or a periodic timer, in case one was dropped) triggers the
same incremental read, so the browser sees every step exactly once and in order.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy import select

from helix.api.deps import BrokerDep, DbDep
from helix.db import Database
from helix.events import INCIDENTS_TOPIC, run_topic
from helix.models import AgentRun, RunStep

router = APIRouter(prefix="/api")
RESYNC_S = 5.0
KEEPALIVE_S = 15.0
SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


def sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


def _step_event(s: RunStep) -> dict[str, Any]:
    return {
        "run_id": s.run_id,
        "seq": s.seq,
        "kind": s.kind,
        "name": s.name,
        "payload": s.payload,
        "created_at": s.created_at.isoformat(),
    }


async def _read_since(db: Database, run_id: str, last_seq: int) -> tuple[list[RunStep], str]:
    async with db.sessionmaker() as session:
        steps = (
            await session.scalars(
                select(RunStep)
                .where(RunStep.run_id == run_id, RunStep.seq > last_seq)
                .order_by(RunStep.seq)
            )
        ).all()
        run = await session.get(AgentRun, run_id)
        return list(steps), run.status if run else "unknown"


@router.get("/runs/{run_id}/stream")
async def stream_run(
    run_id: str, request: Request, db: DbDep, broker: BrokerDep
) -> StreamingResponse:
    async with db.sessionmaker() as session:
        if await session.get(AgentRun, run_id) is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"run {run_id} not found")

    async def gen() -> AsyncIterator[str]:
        async with broker.subscribe(run_topic(run_id)) as queue:  # 1. subscribe first
            last_seq, last_status, idle = 0, "", 0.0
            while not await request.is_disconnected():
                steps, run_status = await _read_since(db, run_id, last_seq)  # 2. then read
                for s in steps:
                    last_seq = s.seq
                    yield sse("step", _step_event(s))
                if run_status != last_status:
                    last_status = run_status
                    yield sse("run", {"id": run_id, "status": run_status})
                try:  # 3. wait for a doorbell (or re-sync on a timer)
                    await asyncio.wait_for(queue.get(), timeout=RESYNC_S)
                    idle = 0.0
                    with contextlib.suppress(asyncio.QueueEmpty):
                        while True:  # coalesce bursts into one read
                            queue.get_nowait()
                except TimeoutError:
                    idle += RESYNC_S
                    if idle >= KEEPALIVE_S:
                        idle = 0.0
                        yield ": keepalive\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream", headers=SSE_HEADERS)


@router.get("/events")
async def stream_events(request: Request, broker: BrokerDep) -> StreamingResponse:
    """Incident created/changed notifications; the UI refetches the list on each."""

    async def gen() -> AsyncIterator[str]:
        async with broker.subscribe(INCIDENTS_TOPIC) as queue:
            yield sse("ready", {})
            while not await request.is_disconnected():
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=KEEPALIVE_S)
                except TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                yield sse("incident", {"id": event.get("id"), "status": event.get("status")})

    return StreamingResponse(gen(), media_type="text/event-stream", headers=SSE_HEADERS)
