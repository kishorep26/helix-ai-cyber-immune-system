"""FastAPI dependencies."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from helix.api.visitor import resolve_visitor
from helix.config import Settings
from helix.db import Database
from helix.events import EventBroker


def get_db(request: Request) -> Database:
    db: Database = request.app.state.db
    return db


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    async with get_db(request).sessionmaker() as session:
        yield session


def get_broker(request: Request) -> EventBroker | None:
    """The LISTEN/NOTIFY broker, or None in serverless mode (SSE then polls Postgres)."""
    broker: EventBroker | None = getattr(request.app.state, "broker", None)
    return broker


def get_visitor(request: Request, response: Response) -> str | None:
    return resolve_visitor(request, response, get_app_settings(request))


def get_app_settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


SessionDep = Annotated[AsyncSession, Depends(get_session)]
BrokerDep = Annotated[EventBroker | None, Depends(get_broker)]
VisitorDep = Annotated[str | None, Depends(get_visitor)]
SettingsDep = Annotated[Settings, Depends(get_app_settings)]
DbDep = Annotated[Database, Depends(get_db)]
