from __future__ import annotations

import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime

import pytest

from helix.config import Settings

ALERT_AT = datetime(2026, 1, 15, 14, 0, tzinfo=UTC)
TEST_DB_URL = os.environ.get("HELIX_TEST_DATABASE_URL")


@pytest.fixture
def settings() -> Settings:
    return Settings(
        database_url=TEST_DB_URL or "postgresql+asyncpg://unused/unused",
        llm_provider="fake",
        anthropic_api_key=None,
        groq_api_key=None,
        openai_compat_api_key=None,
        job_lease_s=5.0,
        job_retry_backoff_s=0.0,
        log_json=False,
        log_level="WARNING",
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if TEST_DB_URL:
        return
    skip = pytest.mark.skip(reason="set HELIX_TEST_DATABASE_URL to run integration tests")
    for item in items:
        if "integration" in item.keywords:
            item.add_marker(skip)


@pytest.fixture(scope="session")
async def database() -> AsyncIterator[object]:
    """Migrated test database (Alembic upgrade head), shared for the session."""
    assert TEST_DB_URL
    from alembic.config import Config
    from sqlalchemy import text

    from alembic import command
    from helix.db import Database

    db = Database(TEST_DB_URL)
    async with db.engine.begin() as conn:
        await conn.execute(text("DROP SCHEMA public CASCADE"))
        await conn.execute(text("CREATE SCHEMA public"))
    cfg = Config(os.path.join(os.path.dirname(__file__), "..", "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", TEST_DB_URL)

    def upgrade() -> None:
        command.upgrade(cfg, "head")

    import asyncio

    await asyncio.to_thread(upgrade)
    yield db
    await db.dispose()


@pytest.fixture
async def db(database: object) -> AsyncIterator[object]:
    from sqlalchemy import text

    from helix.db import Database

    assert isinstance(database, Database)
    async with database.engine.begin() as conn:
        await conn.execute(
            text("TRUNCATE jobs, run_steps, remediation_actions, agent_runs, incidents CASCADE")
        )
    yield database
