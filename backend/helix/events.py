"""Live updates via Postgres LISTEN/NOTIFY.

Notifications are *doorbells*, not data: they carry only a topic and a pointer (run id + step seq,
or incident id). Readers always fetch the actual rows from Postgres, so a dropped notification
costs latency, never correctness (SSE handlers also re-poll on a timer). `pg_notify` is issued in
the same transaction as the write it announces, so listeners are only woken after commit.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections import defaultdict
from collections.abc import AsyncIterator
from typing import Any

import asyncpg
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from helix.observability import get_logger

CHANNEL = "helix_events"
INCIDENTS_TOPIC = "incidents"
log = get_logger("helix.events")


def run_topic(run_id: str) -> str:
    return f"run:{run_id}"


async def notify(session: AsyncSession, topic: str, **data: Any) -> None:
    """Queue a notification in the caller's transaction (delivered on commit)."""
    payload = json.dumps({"topic": topic, **data}, default=str)
    await session.execute(
        text("SELECT pg_notify(:channel, :payload)"),
        {
            "channel": CHANNEL,
            "payload": payload,
        },
    )


def asyncpg_dsn(sqlalchemy_url: str) -> str:
    return sqlalchemy_url.replace("postgresql+asyncpg://", "postgresql://", 1)


class EventBroker:
    """One LISTEN connection per API process, fanned out to in-process subscribers."""

    def __init__(self, dsn: str) -> None:
        self.dsn = dsn
        self._subscribers: dict[str, set[asyncio.Queue[dict[str, Any]]]] = defaultdict(set)
        self._conn: asyncpg.Connection | None = None
        self._watchdog: asyncio.Task[None] | None = None

    async def start(self) -> None:
        await self._connect()
        self._watchdog = asyncio.create_task(self._keepalive())

    async def stop(self) -> None:
        if self._watchdog:
            self._watchdog.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._watchdog
        if self._conn is not None and not self._conn.is_closed():
            await self._conn.close()

    async def _connect(self) -> None:
        self._conn = await asyncpg.connect(self.dsn)
        await self._conn.add_listener(CHANNEL, self._on_notify)

    async def _keepalive(self) -> None:
        while True:
            await asyncio.sleep(5)
            try:
                if self._conn is None or self._conn.is_closed():
                    log.warning("event_listener_reconnecting")
                    await self._connect()
                else:
                    await asyncio.wait_for(self._conn.execute("SELECT 1"), timeout=5)
            except (TimeoutError, OSError, asyncpg.PostgresError) as exc:
                log.warning("event_listener_unavailable", error=str(exc) or type(exc).__name__)
                if self._conn is not None:
                    self._conn.terminate()  # force a fresh connection on the next tick

    def _on_notify(self, _conn: object, _pid: int, _channel: str, payload: str) -> None:
        try:
            event = json.loads(payload)
        except json.JSONDecodeError:
            return
        for queue in list(self._subscribers.get(event.get("topic", ""), ())):
            with contextlib.suppress(asyncio.QueueFull):
                queue.put_nowait(event)  # full => subscriber re-syncs from the DB anyway

    @contextlib.asynccontextmanager
    async def subscribe(self, topic: str) -> AsyncIterator[asyncio.Queue[dict[str, Any]]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=256)
        self._subscribers[topic].add(queue)
        try:
            yield queue
        finally:
            self._subscribers[topic].discard(queue)
            if not self._subscribers[topic]:
                self._subscribers.pop(topic, None)
