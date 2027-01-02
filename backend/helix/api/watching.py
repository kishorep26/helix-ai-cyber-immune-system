"""The addresses for watching. What they do is in `helix.watching`.

The token of a watch comes in a header and never in an address, which would end up in logs.
"""

from __future__ import annotations

import hmac
import re
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI, Request, Response
from fastapi.concurrency import run_in_threadpool

from helix.api.wire import Json, need_client, read_body, text_field
from helix.problems import Code, Problem, paused
from helix.settings import MIN_SECRET_CHARS, Settings

if TYPE_CHECKING:
    from helix.watching import Watching

TOKEN_HEADER = "x-helix-token"
#: The platform gives every run of its schedule an id of its own here.
EXECUTION_HEADER = "ce-id"
#: A page that many people open is answered from the platform's cache for this long.
STATUS_SECONDS = 30


def add_routes(
    app: FastAPI,
    settings: Settings,
    watching: Watching | None,
    network_of: Callable[[Request], str],
) -> None:
    def service() -> Watching:
        if watching is None:
            raise Problem(Code.WATCHING_OFF, "Helix does not watch sites at the moment.")
        return watching

    def sending() -> Watching:
        """For everything that makes Helix send a request to somebody."""
        if settings.paused:
            raise paused()
        return service()

    @app.post("/api/tick")
    async def tick(request: Request) -> Response:
        if not may_tick(request.headers.get("authorization"), settings.cron_secret):
            raise Problem(Code.NOT_ALLOWED_TO_TICK, "Only Helix's own timer may do this.")
        if watching is None or settings.paused:
            return Json({"status": "paused" if watching else "off", "checked": 0, "sent": 0})
        execution = request.headers.get(EXECUTION_HEADER, "")
        if not re.fullmatch(r"[!-~]{1,200}", execution):
            raise Problem(Code.BAD_REQUEST, f"The header {EXECUTION_HEADER} is missing.")
        return Json(await run_in_threadpool(watching.tick, execution))

    @app.post("/api/watches")
    async def create(request: Request) -> Response:
        helix = sending()
        need_client(request)
        hint = "Type the address of a site, such as https://example.com."
        typed = text_field(await read_body(request), "address", hint)
        return Json(await run_in_threadpool(helix.create, typed, network_of(request)), 201)

    @app.get("/api/watch")
    def read(request: Request) -> Response:
        return Json(service().read(_token(request)))

    @app.post("/api/watch/renew")
    def renew(request: Request) -> Response:
        return Json(service().renew(_token(request)))

    @app.post("/api/watch/pause")
    def pause(request: Request) -> Response:
        return Json(service().pause(_token(request)))

    @app.post("/api/watch/resume")
    def resume(request: Request) -> Response:
        return Json(service().resume(_token(request)))

    @app.post("/api/watch/token")
    def replace_token(request: Request) -> Response:
        return Json(service().replace_token(_token(request)))

    @app.delete("/api/watch")
    def delete(request: Request) -> Response:
        return Json(service().delete(_token(request)))

    @app.post("/api/watch/channels")
    async def add_channel(request: Request) -> Response:
        helix = sending()
        data = await read_body(request)
        kind = text_field(data, "kind", "Choose ntfy, Discord or Slack.")
        webhook = data.get("webhook")
        answer = await run_in_threadpool(
            helix.add_channel,
            _token(request),
            kind,
            webhook if isinstance(webhook, str) else "",
            network_of(request),
        )
        return Json(answer, 201)

    @app.post("/api/watch/channels/{channel}/code")
    def send_new_code(request: Request, channel: str) -> Response:
        return Json(sending().send_new_code(_token(request), channel, network_of(request)))

    @app.post("/api/watch/channels/{channel}/confirm")
    async def confirm(request: Request, channel: str) -> Response:
        helix = service()
        code = text_field(await read_body(request), "code", "Type the code that Helix sent.")
        return Json(await run_in_threadpool(helix.confirm, _token(request), channel, code))

    @app.delete("/api/watch/channels/{channel}")
    def delete_channel(request: Request, channel: str) -> Response:
        return Json(service().delete_channel(_token(request), channel))

    @app.get("/api/status/{public_id}")
    def status(public_id: str) -> Response:
        answer: dict[str, Any] = service().status(public_id)
        cache = f"public, max-age=0, s-maxage={STATUS_SECONDS}"
        return Json(answer, headers={"Cache-Control": cache, "X-Robots-Tag": "noindex"})


def may_tick(authorization: str | None, secret: str) -> bool:
    """Whether the timer is asking. Takes the same time for every wrong secret."""
    if len(secret) < MIN_SECRET_CHARS:
        return False
    sent = (authorization or "").encode("utf-8", "surrogateescape")
    return hmac.compare_digest(sent, f"Bearer {secret}".encode())


def _token(request: Request) -> str | None:
    return request.headers.get(TOKEN_HEADER)
