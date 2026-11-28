"""Job runner, used two ways:

- worker mode: `python -m helix.worker` runs long-lived slots that claim and finish jobs.
  Any number of workers can run side by side; `FOR UPDATE SKIP LOCKED` hands each job to one.
- serverless mode: `run_slice` claims one job and works on it until a time budget is spent,
  then hands it back (`jobs.release`). POST /api/tick calls it; nothing runs between requests.

While a job runs, a heartbeat task extends its lease; if the lease is lost (or the heartbeat
cannot confirm it for a full lease period) the job task is cancelled. Exceptions are classified:
deterministic ones (bad data, validation) bury the job immediately instead of re-running the
whole investigation; others retry with backoff up to `max_attempts`. One bad job never takes
the process down.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import socket
import time
import uuid

import structlog
from pydantic import ValidationError
from sqlalchemy.exc import DataError, IntegrityError, ProgrammingError

from helix import jobs
from helix.config import Settings, get_settings
from helix.db import Database
from helix.jobs import ClaimedJob, LeaseLost
from helix.observability import configure_logging, configure_tracing, get_logger
from helix.services import (
    Lease,
    NotFound,
    Sessionmaker,
    SliceOutcome,
    execute_action,
    on_job_dead,
    run_investigation,
)

log = get_logger("helix.worker")

# Retrying these cannot help: the same input will fail the same way.
PERMANENT_ERRORS: tuple[type[BaseException], ...] = (
    DataError,
    IntegrityError,
    ProgrammingError,
    ValidationError,
    NotFound,
    KeyError,
    TypeError,
    ValueError,
)


def new_worker_id(prefix: str | None = None) -> str:
    base = prefix or os.environ.get("HELIX_WORKER_ID") or socket.gethostname()
    return f"{base}:{uuid.uuid4().hex[:6]}"


async def _dispatch(
    job: ClaimedJob,
    sessionmaker: Sessionmaker,
    settings: Settings,
    lease: Lease,
    deadline: float | None,
) -> SliceOutcome:
    if job.type == "investigate":
        return await run_investigation(sessionmaker, settings, job.ref_id, lease, deadline)
    if job.type == "execute_action":
        return await execute_action(sessionmaker, settings, job.ref_id, lease)
    raise ValueError(f"unknown job type {job.type}")


async def _heartbeat(
    sessionmaker: Sessionmaker,
    job: ClaimedJob,
    worker: str,
    settings: Settings,
    task: asyncio.Task[SliceOutcome],
) -> None:
    interval = settings.job_lease_s / 3
    last_confirmed = time.monotonic()
    while not task.done():
        await asyncio.sleep(interval)
        try:
            async with sessionmaker() as session:
                owned = await jobs.heartbeat(session, job.id, worker, settings.job_lease_s)
        except Exception as exc:  # DB blip: keep trying, but never run on an unconfirmed lease
            log.warning("heartbeat_failed", job_id=job.id, error=str(exc)[:200])
            if time.monotonic() - last_confirmed >= settings.job_lease_s:
                log.error("lease_unconfirmed_cancelling", job_id=job.id)
                task.cancel()
                return
            continue
        if not owned:
            log.warning("lease_lost", job_id=job.id)
            task.cancel()
            return
        last_confirmed = time.monotonic()


async def process_job(
    job: ClaimedJob,
    sessionmaker: Sessionmaker,
    settings: Settings,
    worker: str,
    deadline: float | None = None,
) -> str:
    """Work on one claimed job. Returns the outcome (for logs and tests)."""
    structlog.contextvars.bind_contextvars(job_id=job.id, job_type=job.type, ref_id=job.ref_id)
    try:
        if job.exhausted:  # re-claimed after too many lost leases / failures
            await on_job_dead(sessionmaker, job, worker)
            return "dead"
        lease = Lease(job.id, worker)
        task = asyncio.create_task(_dispatch(job, sessionmaker, settings, lease, deadline))
        beat = asyncio.create_task(_heartbeat(sessionmaker, job, worker, settings, task))
        try:
            outcome = await task
            if outcome == "yielded":
                async with sessionmaker() as session:
                    released = await jobs.release(session, job, worker)
                return "yielded" if released else "lease_lost"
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
        except PERMANENT_ERRORS as exc:
            log.exception("job_failed_permanently")
            await on_job_dead(
                sessionmaker, job, worker, f"permanent error: {type(exc).__name__}: {exc}"[:500]
            )
            return "failed:dead"
        except Exception as exc:
            log.exception("job_failed", attempts=job.attempts)
            backoff = settings.job_retry_backoff_s * (2 ** (job.attempts - 1))
            async with sessionmaker() as session:
                status = await jobs.fail(session, job, worker, repr(exc), backoff)
            if status == "dead":
                reason = f"gave up after {job.max_attempts} attempts: {exc!r}"[:500]
                await on_job_dead(sessionmaker, job, worker, reason)
            return f"failed:{status}"
        finally:
            beat.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await beat
    finally:
        structlog.contextvars.clear_contextvars()


async def poll_once(
    sessionmaker: Sessionmaker,
    settings: Settings,
    worker: str,
    deadline: float | None = None,
) -> str | None:
    """Claim and work on at most one job. Returns None when the queue was empty."""
    async with sessionmaker() as session:
        job = await jobs.claim(session, worker, settings.job_lease_s)
    if job is None:
        return None
    return await process_job(job, sessionmaker, settings, worker, deadline)


async def run_slice(sessionmaker: Sessionmaker, settings: Settings) -> dict[str, object]:
    """Serverless entry point: spend up to `slice_budget_s` on queued work, then return."""
    worker = new_worker_id("tick")
    deadline = time.monotonic() + settings.slice_budget_s
    outcomes: list[str] = []
    # Always take at least one job, then keep claiming while time is left: short jobs (action
    # executions) can share a slice with an investigation turn.
    while True:
        outcome = await poll_once(sessionmaker, settings, worker, deadline)
        if outcome is None:
            break
        outcomes.append(outcome)
        if outcome == "yielded" or time.monotonic() >= deadline:
            break
    async with sessionmaker() as session:
        more = await jobs.has_pending(session)
    return {"processed": outcomes, "more": more}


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
    worker = new_worker_id()
    db = Database.from_settings(settings)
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
