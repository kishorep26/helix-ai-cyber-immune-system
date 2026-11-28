"""Postgres job queue: exclusivity, leases, fencing, attempt caps, worker resilience."""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import select, text

from helix import jobs
from helix.config import Settings
from helix.db import Database
from helix.jobs import LeaseLost
from helix.models import AgentRun, Incident, Job
from helix.services import create_incident
from helix.worker import poll_once

pytestmark = pytest.mark.integration


async def _enqueue(db: Database, n: int = 1) -> None:
    async with db.sessionmaker() as s:
        for i in range(n):
            jobs.enqueue(s, "execute_action", f"ref-{i}")
        await s.commit()


async def test_skip_locked_gives_each_job_to_one_worker(db: Database) -> None:
    await _enqueue(db, 5)

    async def claim(worker: str) -> jobs.ClaimedJob | None:
        async with db.sessionmaker() as s:
            return await jobs.claim(s, worker, 30)

    claimed = await asyncio.gather(*(claim(f"w{i}") for i in range(8)))
    got = [c for c in claimed if c is not None]
    assert len(got) == 5 and len({c.id for c in got}) == 5


async def test_expired_lease_is_reclaimed_and_old_owner_is_fenced(db: Database) -> None:
    await _enqueue(db)
    async with db.sessionmaker() as s:
        first = await jobs.claim(s, "w1", 30)
    assert first is not None and first.attempts == 1
    async with db.sessionmaker() as s:
        assert await jobs.claim(s, "w2", 30) is None  # lease still valid
        await s.execute(text("UPDATE jobs SET lease_expires_at = now() - interval '1 second'"))
        await s.commit()
    async with db.sessionmaker() as s:
        second = await jobs.claim(s, "w2", 30)
    assert second is not None and second.id == first.id and second.attempts == 2
    async with db.sessionmaker() as s:
        assert not await jobs.heartbeat(s, first.id, "w1", 30)
        with pytest.raises(LeaseLost):
            await jobs.complete(s, first.id, "w1")
        await s.rollback()
        await jobs.complete(s, second.id, "w2")
        await s.commit()
        assert (await s.get(Job, first.id)).status == "done"  # type: ignore[union-attr]


async def test_stale_requeues_are_capped(db: Database, settings: Settings) -> None:
    async with db.sessionmaker() as s:
        incident = await create_incident(s, settings, "checkout-bad-deploy", "fake")
        await s.execute(text("UPDATE jobs SET attempts = max_attempts"))
        await s.commit()
    # Next claim pushes attempts past the cap: the job is buried, the run marked failed.
    assert await poll_once(db.sessionmaker, settings, "w1") == "dead"
    async with db.sessionmaker() as s:
        job = await s.scalar(select(Job))
        run = await s.scalar(select(AgentRun))
        inc = await s.get(Incident, incident.id)
        assert job is not None and job.status == "dead"
        assert run is not None and run.status == "failed"
        assert inc is not None and inc.status == "failed"
    assert await poll_once(db.sessionmaker, settings, "w1") is None


async def test_handler_exception_is_retried_then_dead_and_worker_survives(
    db: Database, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    import helix.worker as worker

    async def boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("provider exploded")

    monkeypatch.setattr(worker, "run_investigation", boom)
    async with db.sessionmaker() as s:
        await create_incident(s, settings, "search-disk-full", "fake")
    outcomes = [await poll_once(db.sessionmaker, settings, "w1") for _ in range(3)]
    assert outcomes == ["failed:queued", "failed:queued", "failed:dead"]
    async with db.sessionmaker() as s:
        job = await s.scalar(select(Job))
        assert job is not None and job.status == "dead" and "exploded" in (job.last_error or "")
        run = await s.scalar(select(AgentRun))
        assert run is not None and run.status == "failed"


async def test_worker_that_lost_its_lease_cannot_write(db: Database, settings: Settings) -> None:
    from helix.models import RunStep
    from helix.services import Lease, run_investigation

    async with db.sessionmaker() as s:
        await create_incident(s, settings, "checkout-bad-deploy", "fake")
    async with db.sessionmaker() as s:
        job = await jobs.claim(s, "w1", 30)
        assert job is not None
        await s.execute(text("UPDATE jobs SET locked_by = 'w2'"))  # another worker took over
        await s.commit()
    with pytest.raises(LeaseLost):
        await run_investigation(db.sessionmaker, settings, job.ref_id, Lease(job.id, "w1"))
    async with db.sessionmaker() as s:
        assert (await s.scalars(select(RunStep))).all() == []
        run = await s.get(AgentRun, job.ref_id)
        assert run is not None and run.status == "queued"
