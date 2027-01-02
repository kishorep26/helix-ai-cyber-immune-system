"""The web service: three addresses, one shape for every error, and nothing kept about visitors."""

from __future__ import annotations

import json
import math
import threading
import time
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from fastapi import FastAPI, Request, Response
from fastapi.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException

from helix import limits, opt_out
from helix.api.visitor import visitor_network
from helix.checks import Checker
from helix.engine import MAX_BODY_BYTES_HOSTED, Hosted, user_agent
from helix.logs import log, log_fault
from helix.problems import Code, Problem, paused, unavailable
from helix.settings import Settings
from helix.store import Store, StoreDown

#: Browsers let another site send this header only after asking, and nobody here says yes. So no
#: other page can spend a visitor's checks.
CLIENT_HEADER = "x-helix-client"
#: Room for the longest address the engine accepts, even when every character is written as \uXXXX.
MAX_BODY_BYTES = 32 * 1024
#: How long one answer of the health check is good for, so that it cannot be used to make work.
HEALTH_SECONDS = 30

_HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Referrer-Policy": "no-referrer",
    "Strict-Transport-Security": "max-age=63072000",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
}


class _Json(Response):
    """JSON in plain ASCII without `<`, so that nothing in it can ever be read as a page."""

    media_type = "application/json"

    def render(self, content: Any) -> bytes:
        text = json.dumps(content, allow_nan=False, separators=(",", ":"))
        return text.replace("<", "\\u003c").encode("ascii")


def _problem(problem: Problem) -> Response:
    error: dict[str, Any] = {
        "code": problem.code.value[0],
        "message": problem.message,
        "retry_at": None,
        "retry_after_seconds": None,
    }
    headers: Mapping[str, str] = {}
    if problem.retry_at is not None:
        wait = max(1, math.ceil(round(problem.retry_at - time.time(), 3)))
        error["retry_at"] = limits.as_time(time.time() + wait)
        error["retry_after_seconds"] = wait
        headers = {"Retry-After": str(wait)}
    return _Json({"error": error}, problem.code.status, headers)


def create_app(settings: Settings, store: Store | None = None) -> FastAPI:
    store = store or settings.open_store()
    hosted = Hosted(contact=settings.contact, own_hosts=settings.own_hosts)
    checker = Checker(store, hosted, settings.salt)
    health = _Health(store)
    app = FastAPI(
        title="Helix", docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False
    )
    log("start", store=settings.store, production=settings.production, paused=settings.paused)

    @app.middleware("http")
    async def protect(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        try:
            response = await call_next(request)
        except Exception as exc:
            log_fault("fault", exc)
            response = _problem(unavailable())
        for name, value in _HEADERS.items():
            response.headers.setdefault(name, value)
        return response

    @app.exception_handler(Problem)
    async def on_problem(request: Request, exc: Problem) -> Response:
        return _problem(exc)

    @app.exception_handler(HTTPException)
    async def on_http_error(request: Request, exc: HTTPException) -> Response:
        if exc.status_code == 404:
            return _problem(Problem(Code.NOT_FOUND, "There is nothing at this address."))
        response = _problem(Problem(Code.BAD_REQUEST, "This address does not work that way."))
        response.status_code = exc.status_code
        response.headers.update(exc.headers or {})
        return response

    async def read_question(request: Request, name: str, hint: str) -> tuple[str, str]:
        """What was typed and the visitor's network, or a Problem."""
        if settings.paused:
            raise paused()
        if not request.headers.get(CLIENT_HEADER):
            raise Problem(
                Code.CROSS_SITE,
                f"This can only be started from Helix's own page (no {CLIENT_HEADER} header).",
            )
        typed = await _read_field(request, name, hint)
        network = visitor_network(request, settings.production)
        if network is None:
            log("visitor_unknown")
            raise unavailable()
        return typed, network

    @app.post("/api/check")
    async def check(request: Request) -> Response:
        question = await read_question(
            request, "address", "Type the address of a site, such as https://example.com."
        )
        answer = await run_in_threadpool(checker.check, *question)
        return _Json(
            {
                "result": answer.result,
                "reused": answer.reused,
                "remaining": _remaining(answer.remaining),
            }
        )

    @app.post("/api/opt-out")
    async def ask_to_stay_away(request: Request) -> Response:
        question = await read_question(
            request, "host", "Type the name of the site, such as example.com."
        )
        answer = await run_in_threadpool(checker.opt_out, *question)
        return _Json(
            {
                "host": answer.host,
                "changed": answer.wish.blocked is not None,
                "blocked": answer.blocked_by is not None,
                "message": answer.message,
                "remaining": _remaining(answer.remaining),
            }
        )

    @app.get("/api/health")
    def read_health() -> Response:
        if settings.paused:
            return _Json({"status": "paused"})
        if not health.works():
            raise unavailable()
        return _Json({"status": "ok"})

    about = {
        "user_agent": user_agent(settings.contact),
        "contact": settings.contact,
        "region": settings.region,
        "limits": {
            "visitor_per_10_minutes": limits.VISITOR_PER_TEN_MINUTES,
            "visitor_per_day": limits.VISITOR_PER_DAY,
            "site_per_10_minutes": limits.HOST_PER_TEN_MINUTES,
            "server_per_10_minutes": limits.IP_PER_TEN_MINUTES,
            "everyone_per_day": limits.EVERYONE_PER_DAY,
            "at_once": limits.AT_ONCE,
            "visitor_at_once": limits.VISITOR_AT_ONCE,
            "sleeping_at_once": limits.SLEEPING_AT_ONCE,
            "same_result_for_seconds": limits.REUSE_SECONDS,
        },
        "seconds": {
            "per_try": hosted.seconds_per_try,
            "in_total": hosted.seconds_in_total,
            "before_second_try": hosted.retry_pause,
            "in_total_for_sleeping_sites": hosted.wake_seconds_in_total,
        },
        "max_redirects": hosted.max_redirects,
        "max_page_kilobytes": MAX_BODY_BYTES_HOSTED // 1024,
        "opt_out": {
            "path": opt_out.PATH,
            "stay_away_line": opt_out.OUT,
            "come_back_line": opt_out.IN,
            "rule": opt_out.RULE,
            # False with the stop-gap store, which forgets them when the service restarts.
            "lasting": store.lasting,
        },
    }

    @app.get("/api/about")
    async def read_about() -> Response:
        # The same until the next release, so the platform's cache can answer without any work.
        return _Json(about, headers={"Cache-Control": "public, max-age=0, s-maxage=3600"})

    return app


def _remaining(left: tuple[int, int]) -> dict[str, int]:
    return {"ten_minutes": left[0], "day": left[1]}


async def _read_field(request: Request, name: str, hint: str) -> str:
    body = b""
    async for piece in request.stream():
        body += piece
        if len(body) > MAX_BODY_BYTES:
            raise Problem(Code.BAD_REQUEST, "The request is too large.")
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        data = None
    value = data.get(name) if isinstance(data, dict) else None
    if not isinstance(value, str) or not value.strip():
        raise Problem(Code.BAD_REQUEST, hint)
    return value


class _Health:
    """Whether the counters can be read and written. Without them every check is refused."""

    def __init__(self, store: Store) -> None:
        self._store = store
        self._lock = threading.Lock()
        self._asked = -math.inf
        self._works = False

    def works(self) -> bool:
        with self._lock:
            if time.monotonic() - self._asked >= HEALTH_SECONDS:
                try:
                    # Also deletes old rows on days when nobody checks anything.
                    self._store.sweep(time.time(), limits.REUSE_SECONDS)
                    self._works = True
                except StoreDown as exc:
                    log("store_down", reason=str(exc))
                    self._works = False
                self._asked = time.monotonic()
            return self._works
