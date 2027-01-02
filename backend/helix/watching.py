"""What visitors can do with watches: start one, look at it, renew it, get alerts, delete it.

There are no accounts. Whoever has the token of a watch may do everything with it, and whoever has
its public id may look at a few facts. Only a hash of the token is kept, so it cannot be recovered.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import time
from collections.abc import Callable
from contextlib import suppress
from typing import Any

from helix import channels, limits, messages
from helix.channels import Connect, Outcome, SecretBox, connect, send
from helix.checks import Checker
from helix.engine import (
    Hosted,
    NotAllowed,
    full_address,
    host_of,
    kept_silent,
    redact,
    redact_url,
)
from helix.limits import Keys, as_time
from helix.logs import log
from helix.problems import Code, Problem, no_luck, opted_out
from helix.store import Rule, Store, StoreDown
from helix.tick import Ticker, as_watched
from helix.watches import (
    CODE_SECONDS,
    KEEP_ENDED_SECONDS,
    NO_DATA_SECONDS,
    ROUND_SECONDS,
    WATCH_SECONDS,
    Due,
    Watches,
    outcome,
    what_changed,
)

#: The health check fails when no tick has finished for this long.
LATE_SECONDS = 75 * 60

_TOKEN = re.compile(r"[0-9a-f]{64}\Z")
_PUBLIC_ID = re.compile(r"[0-9a-f]{32}\Z")
_CODE = re.compile(r"[0-9]{6}\Z")
_NAMES = {channels.NTFY: "ntfy", channels.DISCORD: "Discord", channels.SLACK: "Slack"}
_VERDICTS = {"working": "working", "broken": "broken", "could not check": "could_not_check"}


class Watching:
    def __init__(
        self,
        store: Store,
        checker: Checker,
        hosted: Hosted,
        salt: str,
        box: SecretBox,
        most: int,
        status_pages: str,
        user_agent: str,
        connect: Connect = connect,
    ) -> None:
        self._store = store
        self._watches = Watches(store)
        self._checker = checker
        self._hosted = hosted
        self._keys = Keys(salt)
        self._box = box
        self._most = most
        self._user_agent = user_agent
        self._connect = connect
        self._ticker = Ticker(store, self._watches, hosted, box, status_pages, user_agent, connect)

    # --- The timer -------------------------------------------------------------------------

    def tick(self, execution: str) -> dict[str, str | int]:
        return _or_problem(lambda: self._ticker.tick(execution))

    def is_late(self) -> bool:
        """Whether somebody is waiting for checks that do not come. May raise StoreDown."""
        now = time.time()
        last = self._watches.last_tick(now)
        return last is not None and now - last > LATE_SECONDS

    # --- Watches ---------------------------------------------------------------------------

    def create(self, typed: str, network: str) -> dict[str, Any]:
        """Check the address like any other visitor's, and keep watching it.

        The token is in the answer, this once.
        """
        try:
            address = full_address(typed, self._hosted)
        except NotAllowed as exc:
            # Counted like any other address that Helix refuses, and in the same words.
            self._checker.check(typed, network)
            raise Problem(Code.ADDRESS_NOT_ALLOWED, f"{exc}.") from None
        host = host_of(address)
        if _hides_something(address, host):
            raise Problem(
                Code.ADDRESS_HAS_SECRET,
                "Helix keeps the address of a watch, so it takes none that may hold a secret. "
                "Leave out everything after the question mark, and any long code in the path.",
            )
        self._refuse_if_full(host)
        seen = as_watched(self._checker.check(address, network).result)  # type: ignore[arg-type]
        if self._checker.robots_refuse(address, network):
            raise Problem(
                Code.ROBOTS_REFUSED,
                "The robots.txt file of this site has a rule for helix-watcher that does not allow "
                "this page. So Helix does not watch it.",
            )
        now = time.time()
        rule = self._keys.new_watch(network)
        place = secrets.token_hex(8)
        self._count(
            [rule],
            Code.WATCH_LIMIT,
            f"You can start {rule.most} watches in 24 hours. "
            "People on the same network are counted together.",
            place,
        )
        token = secrets.token_hex(32)
        due = Due(
            id=secrets.token_hex(16),
            address=address,
            host=host,
            holder=secrets.token_hex(8),
            expires_at=now + WATCH_SECONDS,
        )
        change = what_changed(due, seen, secrets.token_hex(8))
        silent = kept_silent(seen)
        first = outcome(due, seen, change, (), now, silent=silent, robots_at=now)
        try:
            added = _or_problem(
                lambda: self._watches.add(due, _hash(token), self._most, now, first)
            )
            watch = self._read(due.id) if added else None
        except Problem:
            # Perhaps it is there, but its token would never reach anybody.
            with suppress(StoreDown):
                self._watches.delete(due.id)
            raise
        if watch is None:  # somebody else took the last place in the meantime
            with suppress(StoreDown):
                self._store.finish([rule.key], place, now, limits.REUSE_SECONDS, None)
            self._refuse_if_full(host)
            raise no_luck()
        log("watch_started", host=redact(host))
        return {"token": token, "watch": watch}

    def _refuse_if_full(self, host: str) -> None:
        all_, here, idle = _or_problem(lambda: self._watches.room(host, time.time()))
        if all_ > self._most or all_ - min(idle, 1) >= self._most:
            raise Problem(
                Code.WATCHES_FULL,
                f"Helix can watch {self._most} sites at a time, and all places are taken. "
                "You can run Helix yourself, or try again another day.",
            )
        if here >= limits.WATCHES_PER_HOST:
            raise Problem(
                Code.SITE_WATCHES_FULL,
                f"This site already has {limits.WATCHES_PER_HOST} watches, which is the most "
                "for one site.",
            )

    def read(self, token: str | None) -> dict[str, Any]:
        return {"watch": self._read(self._find(token))}

    def renew(self, token: str | None) -> dict[str, Any]:
        watch = self._find(token)
        found = self._load(watch)
        if _or_problem(lambda: self._store.blocked_by(found["host"])) is not None:
            raise opted_out()
        if (
            _or_problem(lambda: self._watches.renew(watch, found["host"], self._most, time.time()))
            is None
        ):
            self._refuse_if_full(found["host"])
            raise no_luck()
        return {"watch": self._read(watch)}

    def pause(self, token: str | None) -> dict[str, Any]:
        """No checks and no alerts until `resume`. The place is kept, and the end stays the same."""
        watch = self._find(token)
        if not _or_problem(lambda: self._watches.pause(watch, time.time())):
            raise _ended()
        return {"watch": self._read(watch)}

    def resume(self, token: str | None) -> dict[str, Any]:
        watch = self._find(token)
        found = self._load(watch)
        if _or_problem(lambda: self._store.blocked_by(found["host"])) is not None:
            raise opted_out()
        if not _or_problem(lambda: self._watches.resume(watch, time.time())):
            raise _ended()
        return {"watch": self._read(watch)}

    def replace_token(self, token: str | None) -> dict[str, Any]:
        """A new token, in the answer this once. The old one stops working at the same moment."""
        self._find(token)
        new = secrets.token_hex(32)

        def replace() -> bool:
            try:
                return self._watches.replace_token(_hash(token or ""), _hash(new))
            except StoreDown:
                # Perhaps only the answer got lost. Then the new token is the only one that works.
                if self._watches.find(_hash(new)) is None:
                    raise
                return True

        if not _or_problem(replace):
            raise _not_valid()
        return {"token": new}

    def delete(self, token: str | None) -> dict[str, Any]:
        watch = self._find(token)
        _or_problem(lambda: self._watches.delete(watch))
        log("watch_deleted")
        return {"deleted": True}

    def _find(self, token: str | None) -> str:
        """The id of the watch that this token opens, or a Problem.

        The store is asked for the hash, and somebody who guesses cannot steer that, so the time
        it takes tells nothing about the token. The last word is a comparison that always takes
        the same time.
        """
        if token is None or not _TOKEN.match(token):
            raise _not_valid()
        wanted = _hash(token)
        found = _or_problem(lambda: self._watches.find(wanted))
        if found is None or not hmac.compare_digest(found[1], wanted):
            raise _not_valid()
        return found[0]

    # --- Channels --------------------------------------------------------------------------

    def add_channel(
        self, token: str | None, kind: str, webhook: str, network: str
    ) -> dict[str, Any]:
        """Send a code to a channel. It gets no alerts before somebody types that code."""
        watch = self._find(token)
        self._refuse_if_ended(watch)
        if kind == channels.NTFY:
            secret: str | None = channels.new_topic()
        elif kind in _NAMES:
            secret = channels.read_webhook(kind, webhook)
        else:
            raise Problem(Code.BAD_REQUEST, "Choose ntfy, Discord or Slack.")
        if secret is None:
            raise Problem(
                Code.WEBHOOK_NOT_VALID,
                f"This is not the address of a {_NAMES[kind]} webhook. Copy it again from "
                f"{_NAMES[kind]}, whole and without changes.",
            )
        channel, digits, locked = secrets.token_hex(8), _new_code(), self._box.lock(secret)
        code_hash = self._keys.code(channel, digits)
        if not _or_problem(
            lambda: self._watches.add_channel(channel, watch, kind, locked, code_hash, time.time())
        ):
            raise Problem(
                Code.CHANNELS_FULL,
                f"A watch can have {limits.CHANNELS_PER_WATCH} channels. Remove one first.",
            )
        try:
            self._count_code(secret, network)
            self._send_code(kind, secret, digits)
        except Problem:
            with suppress(StoreDown):
                self._watches.delete_channel(channel, watch)
            raise
        return {
            "channel": {"id": channel, "kind": kind, "state": "waiting"},
            # Shown this once. Whoever knows the topic can read the alerts.
            "topic": secret if kind == channels.NTFY else None,
            "code_valid_seconds": CODE_SECONDS,
        }

    def send_new_code(self, token: str | None, channel: str, network: str) -> dict[str, Any]:
        watch = self._find(token)
        self._refuse_if_ended(watch)
        found = _or_problem(lambda: self._watches.waiting_channel(channel, watch))
        secret = self._box.unlock(found[1]) if found else None
        if found is None or secret is None:
            raise _no_channel()
        self._count_code(secret, network)  # first, because a refusal must not end the old code
        digits = _new_code()
        code_hash = self._keys.code(channel, digits)
        if not _or_problem(lambda: self._watches.new_code(channel, code_hash, time.time())):
            raise _no_channel()
        self._send_code(found[0], secret, digits)
        return {"code_valid_seconds": CODE_SECONDS}

    def confirm(self, token: str | None, channel: str, typed: str) -> dict[str, Any]:
        watch = self._find(token)
        code = "".join(typed.split())
        if not _CODE.match(code):  # costs no try
            raise Problem(Code.CODE_WRONG, "The code has 6 digits.")
        found = _or_problem(lambda: self._watches.try_code(channel, watch, time.time()))
        if found is None:
            state = _or_problem(lambda: self._watches.channel_state(channel, watch))
            if state == "active":
                return {"watch": self._read(watch)}
            if state != "waiting":
                raise _no_channel()
            raise Problem(Code.CODE_EXPIRED, "This code does not work any more. Ask for a new one.")
        wanted, left = found
        if not hmac.compare_digest(wanted, self._keys.code(channel, code)):
            tries = f"You have {left} more {'try' if left == 1 else 'tries'}."
            raise Problem(
                Code.CODE_WRONG,
                f"This is not the code that Helix sent. {tries if left else 'Ask for a new one.'}",
            )
        if not _or_problem(lambda: self._watches.activate(channel, wanted)):
            raise Problem(Code.CODE_EXPIRED, "This code does not work any more. Ask for a new one.")
        return {"watch": self._read(watch)}

    def delete_channel(self, token: str | None, channel: str) -> dict[str, Any]:
        watch = self._find(token)
        if not _or_problem(lambda: self._watches.delete_channel(channel, watch)):
            raise _no_channel()
        return {"watch": self._read(watch)}

    def _count_code(self, secret: str, network: str) -> None:
        self._count(
            self._keys.codes(network, secret),
            Code.CODE_LIMIT,
            "Too many codes were sent in the last 24 hours. Try again later.",
        )

    def _send_code(self, kind: str, secret: str, digits: str) -> None:
        result = send(kind, secret, messages.code(digits), self._user_agent, self._connect)
        log("code", kind=kind, outcome=result.value)
        if result is Outcome.GONE:
            raise Problem(
                Code.CHANNEL_REFUSED,
                f"{_NAMES[kind]} says that this webhook does not exist. Make a new one there.",
            )
        if result is Outcome.FAILED:
            raise Problem(
                Code.CHANNEL_REFUSED,
                f"{_NAMES[kind]} did not take the message. Try again in a few minutes.",
            )

    def _refuse_if_ended(self, watch: str) -> None:
        if self._load(watch)["expires_at"] <= time.time():
            raise _ended()

    # --- Pages -----------------------------------------------------------------------------

    def status(self, public_id: str) -> dict[str, Any]:
        """What anybody with the public link may see: the name of the site, and never more of its
        address, no evidence, and nothing about alerts."""
        if not _PUBLIC_ID.match(public_id):
            raise _no_page()
        found = _or_problem(lambda: self._watches.read(public_id))
        if found is None:
            raise _no_page()
        if found["ended_by"] in (
            "opted_out",
            "robots",
        ):  # the owner of the site wants no part in this
            found |= {"results": [], "days": [], "incidents": []}
        incidents = [
            incident
            | {"events": [_only(e, "at", "kind", "cause", "summary") for e in incident["events"]]}
            for incident in _incidents(found)
        ]
        return {
            "host": found["host"],
            **_about(found),
            "results": [
                result | {"at": as_time(result["at"]), "verdict": _VERDICTS[result["verdict"]]}
                for result in found["results"]
            ],
            "days": found["days"],
            "incidents": incidents,
            "last_round_at": _time(found["last_tick_at"]),
        }

    def _load(self, watch: str) -> dict[str, Any]:
        found = _or_problem(lambda: self._watches.read(watch))
        if found is None:  # deleted a moment ago
            raise _not_valid()
        return found

    def _read(self, watch: str) -> dict[str, Any]:
        """What the page for managing a watch shows."""
        found = self._load(watch)
        now = time.time()
        live = found["expires_at"] > now
        return {
            "public_id": watch,
            "address": found["address"],
            "host": found["host"],
            **_about(found),
            "next_check_about": as_time(max(now, (found["checked_at"] or now) + ROUND_SECONDS))
            if live and found["paused_at"] is None
            else None,
            "data_deleted_at": as_time(found["expires_at"] + KEEP_ENDED_SECONDS),
            "last_result": found["last"],
            "incidents": _incidents(found),
            "channels": [
                {
                    "id": channel["id"],
                    "kind": channel["kind"],
                    "state": channel["state"],
                    "last_delivery_at": _time(channel["delivered_at"]),
                    "last_failure_at": _time(channel["failed_at"]),
                }
                for channel in found["channels"]
            ],
        }

    def _count(
        self, rules: list[Rule], code: Code, message: str, holder: str | None = None
    ) -> None:
        taken = _or_problem(lambda: self._store.take(rules, time.time(), holder))
        if not taken.granted:
            free_again = [
                use.oldest + rule.seconds
                for rule, use in zip(rules, taken.usage, strict=True)
                if use.used >= rule.most and use.oldest is not None
            ]
            raise Problem(code, message, max(free_again, default=time.time() + 60))


def _about(found: dict[str, Any]) -> dict[str, Any]:
    """What both pages say about a watch as a whole."""
    now = time.time()
    checked, ends = found["checked_at"], found["expires_at"]
    ended = ends <= now
    if ended:
        state = "ended"
    elif found["paused_at"] is not None:
        state = "paused"
    elif checked is None:
        state = "no_checks_yet"
    elif now - checked > NO_DATA_SECONDS:
        state = "no_data"
    else:
        state = _VERDICTS[found["last"]["verdict"]]
    return {
        "state": state,
        "checked_at": _time(checked),
        "started_at": as_time(found["created_at"]),
        "ends_at": as_time(ends),
        "ended_because": (found["ended_by"] or "time") if ended else None,
        "paused_at": None if ended else _time(found["paused_at"]),
    }


def _incidents(found: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "opened_at": as_time(incident["opened_at"]),
            "closed_at": _time(incident["closed_at"]),
            "events": [event | {"at": as_time(event["at"])} for event in incident["events"]],
        }
        for incident in found["incidents"]
    ]


def _only(item: dict[str, Any], *names: str) -> dict[str, Any]:
    return {name: item[name] for name in names}


def _time(at: float | None) -> str | None:
    return None if at is None else as_time(at)


def _hides_something(address: str, host: str) -> bool:
    """Whether the engine would hide a part of this address, not counting the name of the site.

    Helix shows the name of every site it watches, and hosts give out names that look like keys.
    """
    plain = address.replace(host, "site.example", 1)
    return redact_url(plain) != plain


def _hash(token: str) -> str:
    """Without a salt, because nobody can try out 256 random bits."""
    return hashlib.sha256(token.encode()).hexdigest()


def _new_code() -> str:
    return f"{secrets.randbelow(10**6):06}"


def _not_valid() -> Problem:
    return Problem(
        Code.LINK_NOT_VALID,
        "This private link does not work. It was replaced, or the watch was deleted.",
    )


def _ended() -> Problem:
    return Problem(Code.WATCH_ENDED, "This watch has ended. Renew it first.")


def _no_channel() -> Problem:
    return Problem(Code.NO_SUCH_CHANNEL, "This channel is not there any more. Add it again.")


def _no_page() -> Problem:
    return Problem(Code.NOT_FOUND, "There is no status page at this address.")


def _or_problem[T](ask: Callable[[], T]) -> T:
    try:
        return ask()
    except StoreDown as exc:
        log("store_down", reason=str(exc))
        raise no_luck() from None
