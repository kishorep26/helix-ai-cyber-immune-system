"""The one shape of every answer and every error, and how a question is read."""

from __future__ import annotations

import json
import math
import time
from collections.abc import Mapping
from typing import Any

from fastapi import Request, Response

from helix import limits
from helix.problems import Code, Problem

#: Browsers let another site send this header only after asking, and nobody here says yes. So no
#: other page can spend a visitor's checks.
CLIENT_HEADER = "x-helix-client"
#: Room for the longest address the engine accepts, even when every character is written as \uXXXX.
MAX_BODY_BYTES = 32 * 1024


class Json(Response):
    """JSON in plain ASCII without `<`, so that nothing in it can ever be read as a page."""

    media_type = "application/json"

    def render(self, content: Any) -> bytes:
        text = json.dumps(content, allow_nan=False, separators=(",", ":"))
        return text.replace("<", "\\u003c").encode("ascii")


def problem_answer(problem: Problem) -> Response:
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
    return Json({"error": error}, problem.code.status, headers)


def need_client(request: Request) -> None:
    if not request.headers.get(CLIENT_HEADER):
        raise Problem(
            Code.CROSS_SITE,
            f"This can only be started from Helix's own page (no {CLIENT_HEADER} header).",
        )


async def read_body(request: Request) -> dict[str, Any]:
    """The JSON object in a request. Anything else counts as an empty one."""
    body = b""
    async for piece in request.stream():
        body += piece
        if len(body) > MAX_BODY_BYTES:
            raise Problem(Code.BAD_REQUEST, "The request is too large.")
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        data = None
    return data if isinstance(data, dict) else {}


def text_field(data: dict[str, Any], name: str, hint: str) -> str:
    value = data.get(name)
    if not isinstance(value, str) or not value.strip():
        raise Problem(Code.BAD_REQUEST, hint)
    return value
