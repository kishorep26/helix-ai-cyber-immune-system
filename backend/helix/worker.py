"""Background worker: claims jobs from the Postgres queue and runs them.

Run with `python -m helix.worker`. Any number of workers (and `WORKER_CONCURRENCY` slots per
worker) can run side by side; `FOR UPDATE SKIP LOCKED` hands each job to exactly one of them.

While a job runs, a heartbeat task extends its lease. If the heartbeat finds the lease was lost,
the job task is cancelled. Any exception in a job is caught, recorded on the job (with backoff
and an attempt cap), and the loop carries on: one bad job never takes the process down.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import socket
import uuid

import structlog
from sqlalchemy.exc import SQLAlchemyError

from helix import jobs
from helix.config import Settings, get_settings
from helix.db import Database
from helix.jobs import ClaimedJob, LeaseLost
from helix.observability import configure_logging, configure_tracing, get_logger
from helix.services import Lease, Sessionmaker, execute_action, on_job_dead, run_investigation

log = get_logger("helix.worker")


async def _dispatch(
    job: ClaimedJob, sessionmaker: Sessionmaker, settings: Settings, lease: Lease
) -> None:
    if job.type == "investigate":
        await run_investigation(sessionmaker, settings, job.ref_id, lease)
    elif job.type == "execute_action":
        await execute_action(sessionmaker, settings, job.ref_id, lease)
    else:  # pragma: no cover - guarded by the JobType literal
        raise ValueError(f"unknown job type {job.type}")


async def _heartbeat(
    sessionmaker: Sessionmaker,
    job: ClaimedJob,
    worker: str,
    settings: Settings,
    task: asyncio.Task[None],
) -> None:
    interval = settings.job_lease_s / 3
    while not task.done():
        await asyncio.sleep(interval)
        try:
            async with sessionmaker() as session:
                owned = await jobs.heartbeat(session, job.id, worker, settings.job_lease_s)
        except (SQLAlchemyError, OSError) as exc:
            log.warning("heartbeat_failed", job_id=job.id, error=str(exc))
            continue
        if not owned:
            log.warning("lease_lost", job_id=job.id)
            task.cancel()
            return


async def process_job(
    job: ClaimedJob, sessionmaker: Sessionmaker, settings: Settings, worker: str
) -> str:
    """Run one claimed job to completion. Returns the outcome (for logs and tests)."""
    structlog.contextvars.bind_contextvars(job_id=job.id, job_type=job.type, ref_id=job.ref_id)
    try:
        if job.exhausted:  # re-claimed after too many lost leases / failures
            await on_job_dead(sessionmaker, job, worker)
            return "dead"
        lease = Lease(job.id, worker)
        task = asyncio.create_task(_dispatch(job, sessionmaker, settings, lease))
        beat = asyncio.create_task(_heartbeat(sessionmaker, job, worker, settings, task))
        try:
            await task
            return "done"
        except LeaseLost:
            log.warning("job_abandoned_lease_lost")
            return "lease_lost"
        except asyncio.CancelledError:
            me = asyncio.current_task()
            if me is not None and me.cancelling():  # we are being shut down: propagate
                task.cancel()
                raise
            log.warning("job_abandoned_lease_lost")  # heartbeat cancelled the job task
            return "lease_lost"
        except Exception as exc:
            log.exception("job_failed", attempts=job.attempts)
            backoff = settings.job_retry_backoff_s * (2 ** (job.attempts - 1))
            async with sessionmaker() as session:
                status = await jobs.fail(session, job, worker, repr(exc), backoff)
            if status == "dead":
                await on_job_dead(sessionmaker, job, worker)
            return f"failed:{status}"
        finally:
            beat.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await beat
    finally:
        structlog.contextvars.clear_contextvars()


async def poll_once(sessionmaker: Sessionmaker, settings: Settings, worker: str) -> str | None:
    """Claim and process at most one job. Returns None when the queue was empty."""
    async with sessionmaker() as session:
        job = await jobs.claim(session, worker, settings.job_lease_s)
    if job is None:
        return None
    return await process_job(job, sessionmaker, settings, worker)


async def _slot(
    sessionmaker: Sessionmaker, settings: Settings, worker: str, stop: asyncio.Event
) -> None:
    while not stop.is_set():
        try:
            outcome = await poll_once(sessionmaker, settings, worker)
        except Exception:  # DB unavailable, etc. Never let the slot die.
            log.exception("worker_loop_error")
            outcome = None
            await asyncio.sleep(2.0)
        if outcome is None:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=settings.worker_poll_interval_s)


async def run_worker(stop: asyncio.Event | None = None) -> None:
    settings = get_settings()
    configure_logging(settings)
    configure_tracing(settings, "worker")
    worker = f"{os.environ.get('HELIX_WORKER_ID') or socket.gethostname()}:{uuid.uuid4().hex[:6]}"
    db = Database(settings.database_url)
    stop = stop or asyncio.Event()
    log.info(
        "worker_started",
        worker=worker,
        concurrency=settings.worker_concurrency,
        provider=settings.resolved_provider().value,
    )
    try:
        await asyncio.gather(
            *(
                _slot(db.sessionmaker, settings, worker, stop)
                for _ in range(settings.worker_concurrency)
            )
        )
    finally:
        await db.dispose()
        log.info("worker_stopped", worker=worker)


def main() -> None:
    async def _main() -> None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, stop.set)
        await run_worker(stop)

    asyncio.run(_main())


if __name__ == "__main__":
    main()
