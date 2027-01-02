"""The words of every alert. Plain text, which `channels` makes safe for each service.

Nothing in them was typed by a visitor or written by the checked site, apart from the name of the
site: causes and next steps are fixed sentences of the engine.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from helix.engine import WebResult

#: Discord takes 2,000 characters and ntfy 4,096 bytes. What is made here is far shorter.
MAX_CHARS = 1500


@dataclass(frozen=True)
class Notice:
    text: str
    #: The one that comes a week before the end of a watch.
    about_the_end: bool = False


def opened(host: str, seen: WebResult, page: str) -> Notice:
    return _notice(
        f"{host} is broken.",
        f"{seen['summary']}.",
        f"Helix saw this at {_when(_at(seen))}{', in two tries' if seen['tries'] == 2 else ''}.",
        _next(seen),
        page,
    )


def new_cause(host: str, seen: WebResult, page: str) -> Notice:
    return _notice(
        f"{host} is still broken, but for another reason now.",
        f"{seen['summary']}.",
        f"Helix saw this at {_when(_at(seen))}.",
        _next(seen),
        page,
    )


def recovered(host: str, since: float, seen: WebResult, page: str) -> Notice:
    at = _at(seen)
    return _notice(
        f"{host} works again.",
        f"Helix first saw it broken at {_when(since)}, and working at {_when(at)}. "
        f"That is {_length(at - since)}.",
        "Helix looks about every half hour, so the real times can differ.",
        page,
    )


def ending(host: str, ends_at: float, page: str) -> Notice:
    text = _notice(
        f"Helix will stop watching {host} on {_when(ends_at)}.",
        "To keep it going, open your private link and renew the watch.",
        page,
    ).text
    return Notice(text, about_the_end=True)


def stopped(host: str) -> Notice:
    return _notice(
        f"Helix has stopped watching {host}.",
        "The owner of this site has asked Helix not to visit it. You will get no more alerts.",
    )


def stopped_by_robots(host: str) -> Notice:
    return _notice(
        f"Helix has stopped watching {host}.",
        "The robots.txt file of this site has a rule for helix-watcher that does not allow this "
        "page. You will get no more alerts.",
    )


def code(digits: str) -> str:
    """Names no site: whoever gets this may not know the person who asked for it."""
    return (
        f"Your Helix code is {digits}.\n"
        "Type it on the Helix page to get alerts here. It works for 15 minutes.\n"
        "If you did not ask for it, do nothing. Helix then sends no alerts."
    )


def _notice(*lines: str) -> Notice:
    return Notice("\n".join(line for line in lines if line)[:MAX_CHARS])


def _next(seen: WebResult) -> str:
    return f"What to do: {seen['next_step']}" if seen["next_step"] else ""


def _at(seen: WebResult) -> float:
    return datetime.fromisoformat(seen["checked_at"]).timestamp()


def _when(at: float) -> str:
    return f"{datetime.fromtimestamp(at, UTC):%Y-%m-%d %H:%M} UTC"


def _length(seconds: float) -> str:
    minutes = max(1, round(seconds / 60))
    days, rest = divmod(minutes, 24 * 60)
    hours, minutes = divmod(rest, 60)
    parts = [(days, "day"), (hours, "hour"), (minutes, "minute")]
    # Minutes say nothing after a day.
    words = [f"{n} {name}{'' if n == 1 else 's'}" for n, name in parts if n][: 2 if days else 3]
    return " and ".join(words)
