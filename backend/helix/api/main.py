"""FastAPI application factory."""

from __future__ import annotations

import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from opentelemetry import propagate, trace
from opentelemetry.trace import SpanKind, Status, StatusCode
from sqlalchemy import text

from helix.api.routes import incidents, stream
from helix.config import Settings, get_settings
from helix.db import Database
from helix.events import EventBroker, asyncpg_dsn
from helix.observability import configure_logging, configure_tracing, get_logger

log = get_logger("helix.api")
CLIENT_HEADER = "x-helix-client"
tracer = trace.get_tracer("helix.api")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings)
    configure_tracing(settings, "api")

    db = Database.from_settings(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        broker: EventBroker | None = None
        if settings.execution_mode == "worker":
            broker = EventBroker(asyncpg_dsn(settings.database_url))
            await broker.start()
        app.state.broker = broker
        log.info(
            "api_started",
            provider=settings.resolved_provider().value,
            mode=settings.execution_mode,
            public=settings.public_mode,
        )
        try:
            yield
        finally:
            if broker is not None:
                await broker.stop()
            await db.dispose()

    app = FastAPI(
        title="Helix",
        version="2.0.0",
        description="Autonomous on-call agent for software systems",
        lifespan=lifespan,
    )
    # Set eagerly (not in lifespan) so serverless runtimes that skip lifespan still work.
    app.state.settings = settings
    app.state.db = db
    app.state.broker = None
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[o.strip() for o in settings.cors_origins.split(",") if o.strip()],
        allow_methods=["GET", "POST"],
        allow_headers=["content-type", CLIENT_HEADER, "last-event-id"],
        allow_credentials=True,
    )

    @app.middleware("http")
    async def require_client_header(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        """CSRF defence: state-changing API calls must carry a custom header. Browsers only
        send custom headers cross-origin after a CORS preflight that our allow-list controls,
        so a malicious page cannot make a visitor's browser inject faults or approve actions."""
        if (
            request.method not in ("GET", "HEAD", "OPTIONS")
            and request.url.path.startswith("/api/")
            and request.headers.get(CLIENT_HEADER) is None
        ):
            return JSONResponse({"detail": f"missing {CLIENT_HEADER} header"}, status_code=403)
        return await call_next(request)

    @app.middleware("http")
    async def trace_and_log(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        """One OTel server span + one structured access log line per request.

        (Hand-rolled because the FastAPI auto-instrumentation package is only published as a
        pre-release.) Honors an incoming W3C `traceparent` header.
        """
        if request.url.path in ("/healthz", "/readyz"):
            return await call_next(request)
        started = time.perf_counter()
        with tracer.start_as_current_span(
            f"{request.method} {request.url.path}",
            context=propagate.extract(dict(request.headers)),
            kind=SpanKind.SERVER,
        ) as span:
            span.set_attribute("http.request.method", request.method)
            span.set_attribute("url.path", request.url.path)
            response = await call_next(request)
            span.set_attribute("http.response.status_code", response.status_code)
            if response.status_code >= 500:
                span.set_status(Status(StatusCode.ERROR))
            log.info(
                "http_request",
                method=request.method,
                path=request.url.path,
                status=response.status_code,
                duration_ms=round((time.perf_counter() - started) * 1000, 1),
            )
        return response

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/readyz")
    @app.get("/readyz")
    async def readyz(request: Request) -> dict[str, str]:
        async with db.engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return {
            "status": "ready",
            "provider": settings.resolved_provider().value,
            "mode": settings.execution_mode,
            "public": str(settings.public_mode).lower(),
        }

    app.include_router(incidents.router)
    app.include_router(stream.router)
    return app


def run() -> None:
    settings = get_settings()
    uvicorn.run("helix.api.main:create_app", factory=True, host=settings.api_host, port=8000)
