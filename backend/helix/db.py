"""Async database engine and session factory."""

from __future__ import annotations

from collections.abc import AsyncIterator
from uuid import uuid4

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from helix.config import Settings


class Database:
    def __init__(self, url: str, pgbouncer: bool = False) -> None:
        if pgbouncer:
            # PgBouncer transaction pooling (e.g. Neon's pooled endpoint): server-side prepared
            # statements can't be relied on across transactions, and the pooler already pools,
            # so keep no client-side pool either.
            self.engine: AsyncEngine = create_async_engine(
                url,
                poolclass=NullPool,
                connect_args={
                    "statement_cache_size": 0,
                    "prepared_statement_name_func": lambda: f"__asyncpg_{uuid4()}__",
                },
            )
        else:
            self.engine = create_async_engine(url, pool_pre_ping=True, pool_size=10)
        self.sessionmaker = async_sessionmaker(self.engine, expire_on_commit=False)

    @classmethod
    def from_settings(cls, settings: Settings) -> Database:
        return cls(settings.async_database_url, pgbouncer=settings.uses_pgbouncer)

    async def session(self) -> AsyncIterator[AsyncSession]:
        async with self.sessionmaker() as session:
            yield session

    async def dispose(self) -> None:
        await self.engine.dispose()
