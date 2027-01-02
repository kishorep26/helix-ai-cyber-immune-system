"""Every way in which Helix says no, in words for the person who asked."""

from __future__ import annotations

from enum import Enum


class Code(Enum):
    """What the page can tell apart, and the HTTP status that goes with it."""

    BAD_REQUEST = ("bad_request", 400)
    CROSS_SITE = ("cross_site", 403)
    NOT_FOUND = ("not_found", 404)
    ADDRESS_NOT_ALLOWED = ("address_not_allowed", 422)
    OPTED_OUT = ("opted_out", 403)
    VISITOR_LIMIT = ("visitor_limit", 429)
    SITE_LIMIT = ("site_limit", 429)
    DAILY_LIMIT = ("daily_limit", 429)
    BUSY = ("busy", 503)
    PAUSED = ("paused", 503)
    UNAVAILABLE = ("unavailable", 503)

    @property
    def status(self) -> int:
        return self.value[1]


class Problem(Exception):
    def __init__(self, code: Code, message: str, retry_at: float | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        #: Seconds since 1970, when it makes sense to say when to try again.
        self.retry_at = retry_at


def paused() -> Problem:
    return Problem(
        Code.PAUSED, "Helix is paused. It makes no checks until it is switched on again."
    )


def opted_out() -> Problem:
    return Problem(Code.OPTED_OUT, "The owner of this site has asked Helix not to visit it.")


def unavailable() -> Problem:
    return Problem(
        Code.UNAVAILABLE,
        "Helix itself has a problem and did not check the site. This says nothing about the site. "
        "Try again in a few minutes.",
    )
