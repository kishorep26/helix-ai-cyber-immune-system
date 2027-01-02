"""The web service: its addresses, one shape for every error, and nothing kept about visitors."""

from __future__ import annotations

import math
import threading
import time
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from fastapi import FastAPI, Request, Response
from fastapi.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException

from helix import limits, opt_out
from helix.api.visitor import visitor_network
from helix.api.watching import add_routes
from helix.api.wire import CLIENT_HEADER, Json, need_client, problem_answer, read_body, text_field
from helix.checks import Checker
from helix.engine import MAX_BODY_BYTES_HOSTED, Hosted, user_agent
from helix.logs import log, log_fault
from helix.problems import Code, Problem, paused, unavailable
from helix.settings import Settings, SettingsError
from helix.store import Store, StoreDown

if TYPE_CHECKING:
    from helix.channels import Connect
    from helix.watching import Watching

__all__ = ["CLIENT_HEADER", "create_app"]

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


def create_app(
    settings: Settings, store: Store | None = None, connect: Connect | None = None
) -> FastAPI:
    """`connect` opens connections to the services for alerts. Only tests bring their own."""
    store = store or settings.open_store()
    hosted = Hosted(contact=settings.contact, own_hosts=settings.own_hosts)
    checker = Checker(store, hosted, settings.salt)
    watching = _open_watching(settings, store, checker, hosted, connect)
    health = _Health(store)
    app = FastAPI(
        title="Helix", docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False
    )
    app.state.watching = watching
    log(
        "start",
        store=settings.store,
        production=settings.production,
        paused=settings.paused,
        watching=settings.watching,
    )

    @app.middleware("http")
    async def protect(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        try:
            response = await call_next(request)
        except Exception as exc:
            log_fault("fault", exc)
            response = problem_answer(unavailable())
        for name, value in _HEADERS.items():
            response.headers.setdefault(name, value)
        return response

    @app.exception_handler(Problem)
    async def on_problem(request: Request, exc: Problem) -> Response:
        return problem_answer(exc)

    @app.exception_handler(HTTPException)
    async def on_http_error(request: Request, exc: HTTPException) -> Response:
        if exc.status_code == 404:
            return problem_answer(Problem(Code.NOT_FOUND, "There is nothing at this address."))
        response = problem_answer(Problem(Code.BAD_REQUEST, "This address does not work that way."))
        response.status_code = exc.status_code
        response.headers.update(exc.headers or {})
        return response

    def network_of(request: Request) -> str:
        network = visitor_network(request, settings.production)
        if network is None:
            log("visitor_unknown")
            raise unavailable()
        return network

    async def read_question(request: Request, name: str, hint: str) -> tuple[str, str]:
        """What was typed and the visitor's network, or a Problem."""
        if settings.paused:
            raise paused()
        need_client(request)
        typed = text_field(await read_body(request), name, hint)
        return typed, network_of(request)

    @app.post("/api/check")
    async def check(request: Request) -> Response:
        question = await read_question(
            request, "address", "Type the address of a site, such as https://example.com."
        )
        answer = await run_in_threadpool(checker.check, *question)
        return Json(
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
        return Json(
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
            return Json({"status": "paused"})
        if not health.works():
            raise unavailable()
        if watching is not None and health.is_late(watching):
            raise Problem(
                Code.WATCHING_LATE,
                "Helix has not finished a round of checks for more than 75 minutes. "
                "The sites it watches are not being checked.",
            )
        return Json({"status": "ok"})

    add_routes(app, settings, watching, network_of)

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
        "watching": {
            "on": settings.watching,
            "most": settings.max_watches,
            "per_site": limits.WATCHES_PER_HOST,
            "visitor_per_day": limits.WATCHES_PER_VISITOR_PER_DAY,
            "channels_per_watch": limits.CHANNELS_PER_WATCH,
        },
    }

    @app.get("/api/about")
    async def read_about() -> Response:
        # The same until the next release, so the platform's cache can answer without any work.
        return Json(about, headers={"Cache-Control": "public, max-age=0, s-maxage=3600"})

    return app


def _open_watching(
    settings: Settings, store: Store, checker: Checker, hosted: Hosted, connect: Connect | None
) -> Watching | None:
    if not settings.watching:
        return None
    if not store.lasting:
        raise SettingsError("Helix cannot start: watching needs a store that lasts")
    # Only here, because the library for encryption makes every start slower.
    from helix.channels import SecretBox
    from helix.channels import connect as connect_safely
    from helix.watching import Watching

    return Watching(
        store,
        checker,
        hosted,
        settings.salt,
        SecretBox(settings.channel_keys),
        settings.max_watches,
        settings.status_pages,
        user_agent(settings.contact),
        connect or connect_safely,
    )


def _remaining(left: tuple[int, int]) -> dict[str, int]:
    return {"ten_minutes": left[0], "day": left[1]}


class _Health:
    """Whether the counters can be read and written. Without them every check is refused."""

    def __init__(self, store: Store) -> None:
        self._store = store
        self._lock = threading.Lock()
        self._asked = -math.inf
        self._works = False
        self._asked_late = -math.inf
        self._late = False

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

    def is_late(self, watching: Watching) -> bool:
        with self._lock:
            if time.monotonic() - self._asked_late >= HEALTH_SECONDS:
                try:
                    self._late = watching.is_late()
                except StoreDown as exc:
                    log("store_down", reason=str(exc))
                    raise unavailable() from None
                self._asked_late = time.monotonic()
            return self._late
