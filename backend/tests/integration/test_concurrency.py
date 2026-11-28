"""Races on approvals and executions are decided by the database, not by luck."""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import func, select

from helix.config import Settings
from helix.db import Database
from helix.models import Job, RemediationAction, RunStep
from helix.services import Conflict, create_incident, decide_action, execute_action
from helix.worker import poll_once

pytestmark = pytest.mark.integration


async def _pending_action(db: Database, settings: Settings) -> str:
    async with db.sessionmaker() as s:
        await create_incident(s, settings, "checkout-bad-deploy", "fake")
    assert await poll_once(db.sessionmaker, settings, "w") == "done"
    async with db.sessionmaker() as s:
        action = await s.scalar(select(RemediationAction))
        assert action is not None and action.status == "pending_approval"
        return action.id


async def _decide(db: Database, action_id: str, approve: bool) -> str:
    async with db.sessionmaker() as s:
        try:
            await decide_action(s, action_id, approve, "kp")
            return "ok"
        except Conflict:
            return "conflict"


async def test_concurrent_approve_and_reject_have_exactly_one_winner(
    db: Database, settings: Settings
) -> None:
    action_id = await _pending_action(db, settings)
    outcomes = await asyncio.gather(
        _decide(db, action_id, True), _decide(db, action_id, False), _decide(db, action_id, True)
    )
    assert sorted(outcomes) == ["conflict", "conflict", "ok"]
    async with db.sessionmaker() as s:
        action = await s.get(RemediationAction, action_id)
        jobs = await s.scalar(
            select(func.count()).select_from(Job).where(Job.type == "execute_action")
        )
        assert action is not None
        assert jobs == (1 if action.status == "queued" else 0)


async def test_a_rejection_cannot_be_overturned(db: Database, settings: Settings) -> None:
    action_id = await _pending_action(db, settings)
    assert await _decide(db, action_id, False) == "ok"
    assert await _decide(db, action_id, True) == "conflict"
    assert await poll_once(db.sessionmaker, settings, "w") is None  # nothing to execute


async def test_concurrent_executions_apply_the_action_once(
    db: Database, settings: Settings
) -> None:
    action_id = await _pending_action(db, settings)
    assert await _decide(db, action_id, True) == "ok"
    results = await asyncio.gather(
        *(execute_action(db.sessionmaker, settings, action_id) for _ in range(4))
    )
    assert sorted(results) == ["done", "skipped", "skipped", "skipped"]
    async with db.sessionmaker() as s:
        action_steps = await s.scalar(
            select(func.count()).select_from(RunStep).where(RunStep.kind == "action")
        )
        assert action_steps == 1
