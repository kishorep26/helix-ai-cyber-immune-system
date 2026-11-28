"""Postgres-backed job queue with leases, heartbeats, fencing and bounded retries.

Why Postgres instead of Redis: enqueueing happens in the *same transaction* as the domain write
(open incident + queue its investigation; approve action + queue its execution), so there is no
dual-write window where the row commits but the job is lost, or vice versa. Workers claim jobs with
`FOR UPDATE SKIP LOCKED`, so any number of workers can run without double-processing.

Correctness rules (each is covered by tests):
- A claim takes a lease (`lease_expires_at`). A worker heartbeats while a job runs; if the lease
  lapses (worker crashed or hung), another worker may re-claim the job.
- Every claim increments `attempts`, including re-claims of stale leases, and a job past
  `max_attempts` goes to `dead` instead of being retried forever (no poison-job loops).
- Terminal writes are fenced: `complete`/`fail` only apply `WHERE locked_by = me AND
  status = 'running'`, and domain writes that finish a job run in the same transaction as
  `complete`, so a worker that lost its lease cannot overwrite the new owner's results.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from helix.models import Job

JobType = Literal["investigate", "execute_action"]


class LeaseLost(Exception):
    """The worker no longer owns the job (lease expired and/or another worker claimed it)."""


@dataclass(frozen=True)
class ClaimedJob:
    id: int
    type: JobType
    ref_id: str
    attempts: int
    max_attempts: int

    @property
    def exhausted(self) -> bool:
        return self.attempts > self.max_attempts


async def enqueue(
    session: AsyncSession,
    job_type: JobType,
    ref_id: str,
    max_attempts: int = 3,
    dedupe_key: str | None = None,
) -> None:
    """Add a job to the caller's transaction (visible to workers on commit).

    With a `dedupe_key`, enqueueing the same logical job twice is a no-op.
    """
    stmt = (
        insert(Job)
        .values(
            type=job_type,
            ref_id=ref_id,
            status="queued",
            attempts=0,
            max_attempts=max_attempts,
            dedupe_key=dedupe_key,
        )
        .on_conflict_do_nothing(index_elements=["dedupe_key"])
    )
    await session.execute(stmt)


_CLAIM = text(
    """
    WITH next AS (
        SELECT id FROM jobs
        WHERE (status = 'queued' AND run_after <= now())
           OR (status = 'running' AND lease_expires_at < now())
        ORDER BY id
        FOR UPDATE SKIP LOCKED
        LIMIT 1
    )
    UPDATE jobs AS j
    SET status = 'running',
        locked_by = :worker,
        lease_expires_at = now() + make_interval(secs => :lease),
        attempts = j.attempts + 1,
        updated_at = now()
    FROM next
    WHERE j.id = next.id
    RETURNING j.id, j.type, j.ref_id, j.attempts, j.max_attempts
    """
)


async def claim(session: AsyncSession, worker: str, lease_s: float) -> ClaimedJob | None:
    row = (await session.execute(_CLAIM, {"worker": worker, "lease": lease_s})).first()
    await session.commit()
    if row is None:
        return None
    return ClaimedJob(row.id, row.type, row.ref_id, row.attempts, row.max_attempts)


_OWNED = "id = :id AND locked_by = :worker AND status = 'running'"


async def heartbeat(session: AsyncSession, job_id: int, worker: str, lease_s: float) -> bool:
    row = (
        await session.execute(
            text(
                "UPDATE jobs SET lease_expires_at = now() + make_interval(secs => :lease), "
                f"updated_at = now() WHERE {_OWNED} RETURNING id"
            ),
            {"id": job_id, "worker": worker, "lease": lease_s},
        )
    ).first()
    await session.commit()
    return row is not None


async def assert_owned(session: AsyncSession, job_id: int, worker: str) -> None:
    """Fence check for writes made while a job is running (inside the caller's transaction)."""
    row = (
        await session.execute(
            text(f"SELECT id FROM jobs WHERE {_OWNED} FOR SHARE"),
            {"id": job_id, "worker": worker},
        )
    ).first()
    if row is None:
        raise LeaseLost(f"job {job_id} is no longer owned by {worker}")


async def complete(session: AsyncSession, job_id: int, worker: str) -> None:
    """Mark the job done inside the caller's transaction. Raises LeaseLost if fenced out."""
    row = (
        await session.execute(
            text(
                "UPDATE jobs SET status = 'done', lease_expires_at = NULL, updated_at = now() "
                f"WHERE {_OWNED} RETURNING id"
            ),
            {"id": job_id, "worker": worker},
        )
    ).first()
    if row is None:
        raise LeaseLost(f"job {job_id} is no longer owned by {worker}")


async def fail(
    session: AsyncSession, job: ClaimedJob, worker: str, error: str, backoff_s: float
) -> str:
    """Requeue with backoff. Returns "queued", or "dead" when attempts are exhausted — in that
    case the job is left untouched (still ours) so the caller can bury it *and* record the
    failure on the domain object in one fenced transaction (see services.on_job_dead)."""
    if job.attempts >= job.max_attempts:
        return "dead"
    row = (
        await session.execute(
            text(
                "UPDATE jobs SET status = 'queued', locked_by = NULL, lease_expires_at = NULL, "
                "last_error = :error, run_after = now() + make_interval(secs => :backoff), "
                f"updated_at = now() WHERE {_OWNED} RETURNING id"
            ),
            {"id": job.id, "worker": worker, "error": error[:2000], "backoff": backoff_s},
        )
    ).first()
    await session.commit()
    return "queued" if row is not None else "lease_lost"


async def bury(session: AsyncSession, job: ClaimedJob, worker: str, error: str) -> bool:
    """Mark a job dead (fenced), in the caller's transaction. False if we no longer own it."""
    row = (
        await session.execute(
            text(
                "UPDATE jobs SET status = 'dead', lease_expires_at = NULL, last_error = :error, "
                f"updated_at = now() WHERE {_OWNED} RETURNING id"
            ),
            {"id": job.id, "worker": worker, "error": error[:2000]},
        )
    ).first()
    return row is not None


async def release(session: AsyncSession, job: ClaimedJob, worker: str) -> bool:
    """Voluntarily hand a job back after a slice of work (serverless mode).

    The attempt is refunded: yielding is progress, not a failure. Fenced like everything else.
    """
    row = (
        await session.execute(
            text(
                "UPDATE jobs SET status = 'queued', locked_by = NULL, lease_expires_at = NULL, "
                "attempts = GREATEST(attempts - 1, 0), run_after = now(), updated_at = now() "
                f"WHERE {_OWNED} RETURNING id"
            ),
            {"id": job.id, "worker": worker},
        )
    ).first()
    await session.commit()
    return row is not None


async def has_pending(session: AsyncSession) -> bool:
    row = (
        await session.execute(
            text(
                "SELECT 1 FROM jobs WHERE (status = 'queued' AND run_after <= now()) "
                "OR (status = 'running' AND lease_expires_at < now()) LIMIT 1"
            )
        )
    ).first()
    return row is not None
