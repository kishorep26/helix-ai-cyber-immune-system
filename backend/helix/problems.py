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

    # Only for watching.
    WATCHING_OFF = ("watching_off", 503)
    WATCHING_LATE = ("watching_late", 503)
    NOT_ALLOWED_TO_TICK = ("not_allowed", 401)
    ADDRESS_HAS_SECRET = ("address_has_secret", 422)
    ROBOTS_REFUSED = ("robots_refused", 403)
    WATCHES_FULL = ("watches_full", 409)
    SITE_WATCHES_FULL = ("site_watches_full", 409)
    WATCH_LIMIT = ("watch_limit", 429)
    LINK_NOT_VALID = ("link_not_valid", 404)
    WATCH_ENDED = ("watch_ended", 409)
    NO_SUCH_CHANNEL = ("no_such_channel", 404)
    CHANNELS_FULL = ("channels_full", 409)
    WEBHOOK_NOT_VALID = ("webhook_not_valid", 422)
    CHANNEL_REFUSED = ("channel_refused", 502)
    CODE_LIMIT = ("code_limit", 429)
    CODE_WRONG = ("code_wrong", 422)
    CODE_EXPIRED = ("code_expired", 410)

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


def no_luck() -> Problem:
    """For everything that has nothing to do with checking a site."""
    return Problem(
        Code.UNAVAILABLE,
        "Helix itself has a problem and could not do this. Try again in a few minutes.",
    )
