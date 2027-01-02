"""Everything that watching writes down, and the statements that do it.

A tick may be cut off at any moment, two ticks may run at once, and a visitor may delete a watch
while it is being checked. So whoever checks a watch first takes a lease on it, and everything
that follows from a check is written in one transaction, in which every statement asks whether
that lease still holds. Alerts are written there too, and are sent afterwards.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from helix.engine import WebResult, kept_silent
from helix.limits import CHANNELS_PER_WATCH, WATCHES_PER_HOST
from helix.messages import Notice
from helix.store import Row, Statement, Store, Value

DAY = 24 * 3600
#: A watch ends after this time unless it is renewed.
WATCH_SECONDS = 90 * DAY
#: What belongs to an ended watch is kept for this long, in case it is renewed after all.
KEEP_ENDED_SECONDS = 30 * DAY
#: A watch that tells nobody, because it has no confirmed channel, keeps its place for sure only
#: this long after it was started or renewed. Then it goes when somebody needs the place.
IDLE_SECONDS = 7 * DAY
KEEP_RESULTS_SECONDS = 90 * DAY
KEEP_INCIDENTS_SECONDS = 365 * DAY
KEEP_TICKS_SECONDS = 30 * DAY
TELL_BEFORE_END_SECONDS = 7 * DAY
#: Longer than a tick may take, so a lease only runs out when its tick is gone.
LEASE_SECONDS = 300
#: How long a watch rests after a check. Ticks are planned every 30 minutes and may each be up to
#: 15 minutes late, so two can be 15 minutes apart. Any that are closer find nothing to do.
REST_SECONDS = 12 * 60
#: How often the schedule asks for a tick.
ROUND_SECONDS = 30 * 60
NO_DATA_SECONDS = 60 * 60
#: Two silent checks count as one after the other only if they are no further apart than this. A
#: round that has no time for the second one gives it this long once more.
SILENCE_SECONDS = NO_DATA_SECONDS
ROBOTS_SECONDS = DAY
#: A code can be typed for this long, and this many times.
CODE_SECONDS = 15 * 60
CODE_TRIES = 5
#: A channel whose code was never typed is forgotten this long after the code ran out.
FORGET_WAITING_SECONDS = 3600
#: How often an alert is tried, and the pause between two tries. Together about four hours.
ALERT_TRIES = 8
ALERT_PAUSE_SECONDS = 10 * 60
RESULTS_SHOWN = 96
INCIDENTS_SHOWN = 20

_SCHEMA = (
    # `id` is the public one. `expires_at` in the past means that the watch has ended, and
    # `ended_by` says why if it was not just time: opted_out, robots or place.
    "CREATE TABLE IF NOT EXISTS watch (id TEXT PRIMARY KEY, token_hash TEXT NOT NULL UNIQUE,"
    " address TEXT NOT NULL, host TEXT NOT NULL, created_at REAL NOT NULL,"
    " expires_at REAL NOT NULL, end_told INTEGER NOT NULL DEFAULT 0,"
    " ended_by TEXT, next_due REAL NOT NULL,"
    " lease_until REAL NOT NULL DEFAULT 0, lease_holder TEXT, checked_at REAL, last_result TEXT,"
    # When the last check met only silence and until when that counts, when the visitor paused the
    # watch, and when robots.txt was last read.
    " silent_at REAL, silent_until REAL, paused_at REAL, robots_at REAL NOT NULL DEFAULT 0)",
    "CREATE TABLE IF NOT EXISTS result (watch TEXT NOT NULL, at REAL NOT NULL,"
    " verdict TEXT NOT NULL, cause TEXT, status INTEGER, stopped_at TEXT, tries INTEGER NOT NULL,"
    " timings TEXT)",
    "CREATE INDEX IF NOT EXISTS result_watch_at ON result (watch, at)",
    "CREATE INDEX IF NOT EXISTS result_at ON result (at)",
    # Counts for each day in UTC, so that showing 90 days does not read thousands of rows.
    "CREATE TABLE IF NOT EXISTS day (watch TEXT NOT NULL, day TEXT NOT NULL,"
    " working INTEGER NOT NULL, broken INTEGER NOT NULL, unclear INTEGER NOT NULL,"
    " PRIMARY KEY (watch, day))",
    "CREATE TABLE IF NOT EXISTS incident (id TEXT PRIMARY KEY, watch TEXT NOT NULL,"
    " opened_at REAL NOT NULL, closed_at REAL, announced TEXT NOT NULL)",
    "CREATE INDEX IF NOT EXISTS incident_watch ON incident (watch, opened_at)",
    "CREATE UNIQUE INDEX IF NOT EXISTS incident_open ON incident (watch) WHERE closed_at IS NULL",
    "CREATE TABLE IF NOT EXISTS incident_event (incident TEXT NOT NULL, at REAL NOT NULL,"
    " kind TEXT NOT NULL, cause TEXT, confidence TEXT, summary TEXT, next_step TEXT,"
    " evidence TEXT)",
    "CREATE INDEX IF NOT EXISTS incident_event_at ON incident_event (incident, at)",
    # `secret` is encrypted. `state` is waiting (for its code), active or off.
    "CREATE TABLE IF NOT EXISTS channel (id TEXT PRIMARY KEY, watch TEXT NOT NULL,"
    " kind TEXT NOT NULL, secret TEXT NOT NULL, state TEXT NOT NULL, created_at REAL NOT NULL,"
    " code_hash TEXT, code_until REAL NOT NULL, code_tries INTEGER NOT NULL DEFAULT 0,"
    " delivered_at REAL, failed_at REAL)",
    "CREATE INDEX IF NOT EXISTS channel_watch ON channel (watch)",
    "CREATE TABLE IF NOT EXISTS outbox (id INTEGER PRIMARY KEY AUTOINCREMENT,"
    " watch TEXT NOT NULL, channel TEXT NOT NULL, text TEXT NOT NULL, created_at REAL NOT NULL,"
    " tries INTEGER NOT NULL DEFAULT 0, next_try REAL NOT NULL,"
    " lease_until REAL NOT NULL DEFAULT 0, lease_holder TEXT)",
    "CREATE INDEX IF NOT EXISTS outbox_channel ON outbox (channel, id)",
    "CREATE TABLE IF NOT EXISTS tick (id TEXT PRIMARY KEY, started_at REAL NOT NULL,"
    " finished_at REAL, checked INTEGER, sent INTEGER)",
    "CREATE INDEX IF NOT EXISTS tick_finished ON tick (finished_at)",
)

#: Columns of `watch` that were added after its first version. SQLite has no "add it if it is not
#: there", so the database is asked what it has.
_LATER_COLUMNS = {
    "silent_at": "REAL",
    "silent_until": "REAL",
    "paused_at": "REAL",
    "robots_at": "REAL NOT NULL DEFAULT 0",
}

#: Whether this tick still has the watch. Takes the id of the watch and the holder.
_HELD = "EXISTS (SELECT 1 FROM watch WHERE id = ? AND lease_holder = ?)"


@dataclass(frozen=True)
class Incident:
    id: str
    opened_at: float
    #: The causes that were already told, each once.
    announced: tuple[str, ...]


@dataclass(frozen=True)
class Due:
    """A watch that this process may check now."""

    id: str
    address: str
    host: str
    holder: str
    expires_at: float
    end_told: bool = False
    #: The owner of the site has asked Helix to stay away.
    blocked: bool = False
    incident: Incident | None = None
    #: When the site kept silent in the last check, if that still counts.
    silent_at: float | None = None
    robots_at: float = 0


@dataclass(frozen=True)
class Alert:
    id: int
    holder: str
    channel: str
    kind: str
    secret: str
    text: str
    tries: int


@dataclass(frozen=True)
class Change:
    """What a result means for the incident of a watch."""

    #: opened, new_cause or recovered
    kind: str
    incident: Incident


class Watches:
    def __init__(self, store: Store) -> None:
        self._store = store
        self._ready = False

    def _ask(self, *statements: Statement) -> list[list[Row]]:
        self._prepare()
        return self._store.ask(*statements)

    def _transact(self, *statements: Statement) -> list[list[Row]]:
        self._prepare()
        return self._store.transact(*statements)

    def _prepare(self) -> None:
        """Make the tables, once in a process, or bring those of an older build up to date."""
        if self._ready:
            return
        *_, ((made_with,),) = self._store.ask(
            *((sql, ()) for sql in _SCHEMA),
            ("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'watch'", ()),
        )
        there = re.findall(r"\w+", str(made_with))
        missing = [
            (f"ALTER TABLE watch ADD COLUMN {name} {kind}", ())
            for name, kind in _LATER_COLUMNS.items()
            if name not in there
        ]
        if missing:
            self._store.transact(*missing)
        self._ready = True

    # --- Watches ---------------------------------------------------------------------------

    def room(self, host: str, now: float) -> tuple[int, int, int]:
        """How many watches are live: all, those of this host, and those that would make room."""
        ((row,),) = self._ask(
            (
                f"SELECT {_LIVE}, {_LIVE_HERE}, (SELECT count(*) FROM watch WHERE {_IDLE})",
                (now, now, host, now, _idle_until(now)),
            )
        )
        return _int(row[0]), _int(row[1]), _int(row[2])

    def add(
        self,
        due: Due,
        token_hash: str,
        most: int,
        now: float,
        first: Sequence[Statement],
    ) -> bool:
        """Create a watch if there is room, together with its first result."""
        _, *rows = self._transact(
            _make_room(due.host, most, now),
            (
                "INSERT INTO watch (id, token_hash, address, host, created_at, expires_at,"
                " next_due, lease_holder) SELECT ?, ?, ?, ?, ?, ?, ?, ?"
                f" WHERE {_LIVE} < ? AND {_LIVE_HERE} < ? RETURNING id",
                (due.id, token_hash, due.address, due.host, now, due.expires_at, now, due.holder,
                 now, most, now, due.host, WATCHES_PER_HOST),
            ),
            *first,
        )  # fmt: skip
        return bool(rows[0])

    def find(self, token_hash: str) -> tuple[str, str] | None:
        """The id of the watch with this token, and the hash that is really stored."""
        (rows,) = self._ask(
            ("SELECT id, token_hash FROM watch WHERE token_hash = ?", (token_hash,))
        )
        return (str(rows[0][0]), str(rows[0][1])) if rows else None

    def renew(self, watch: str, host: str, most: int, now: float) -> float | None:
        """Start the 90 days again. An ended watch needs room, as a new one does."""
        rows = self._transact(
            _make_room(host, most, now, ended=watch),
            (
                "UPDATE watch SET expires_at = ?, end_told = 0, ended_by = NULL,"
                " next_due = CASE WHEN expires_at > ? THEN next_due ELSE ? END"
                f" WHERE id = ? AND (expires_at > ? OR ({_LIVE} < ? AND (SELECT count(*) FROM"
                " watch AS w WHERE w.expires_at > ? AND w.host = watch.host) < ?))"
                " RETURNING expires_at",
                (now + WATCH_SECONDS, now, now, watch, now, now, most, now, WATCHES_PER_HOST),
            ),
        )[1]
        return _float(rows[0][0]) if rows else None

    def pause(self, watch: str, now: float) -> bool:
        """Stop checks and alerts. A check that is under way loses its lease, and with it the right
        to write anything down. Returns False if the watch has ended."""
        rows = self._transact(
            (
                "UPDATE watch SET paused_at = coalesce(paused_at, ?), silent_at = NULL,"
                " silent_until = NULL,"
                " lease_until = 0, lease_holder = NULL WHERE id = ? AND expires_at > ?"
                " RETURNING id",
                (now, watch, now),
            ),
            (
                "DELETE FROM outbox WHERE watch IN"
                " (SELECT id FROM watch WHERE id = ? AND paused_at IS NOT NULL)",
                (watch,),
            ),
        )
        return bool(rows[0])

    def resume(self, watch: str, now: float) -> bool:
        """The next round takes it, but not sooner after a check than without the pause."""
        (rows,) = self._ask(
            (
                "UPDATE watch SET paused_at = NULL WHERE id = ? AND expires_at > ? RETURNING id",
                (watch, now),
            )
        )
        return bool(rows)

    def replace_token(self, old_hash: str, new_hash: str) -> bool:
        (rows,) = self._ask(
            (
                "UPDATE watch SET token_hash = ? WHERE token_hash = ? RETURNING id",
                (new_hash, old_hash),
            )
        )
        return bool(rows)

    def delete(self, watch: str) -> None:
        self._transact(*_delete("= ?", (watch,)))

    # --- What the pages show ---------------------------------------------------------------

    def read(self, watch: str) -> dict[str, Any] | None:
        """Everything about a watch that any page may need, in one round trip."""
        rows = self._ask(
            (
                "SELECT address, host, created_at, expires_at, ended_by, paused_at, checked_at,"
                " last_result FROM watch WHERE id = ?",
                (watch,),
            ),
            (
                "SELECT at, verdict, stopped_at, timings FROM result WHERE watch = ?"
                " ORDER BY at DESC LIMIT ?",
                (watch, RESULTS_SHOWN),
            ),
            (
                "SELECT day, working, broken, unclear FROM day WHERE watch = ? ORDER BY day",
                (watch,),
            ),
            (
                "SELECT id, opened_at, closed_at FROM incident WHERE watch = ?"
                " ORDER BY opened_at DESC LIMIT ?",
                (watch, INCIDENTS_SHOWN),
            ),
            (
                "SELECT incident, at, kind, cause, confidence, summary, next_step, evidence"
                " FROM incident_event WHERE incident IN (SELECT id FROM incident WHERE watch = ?"
                " ORDER BY opened_at DESC LIMIT ?) ORDER BY at, rowid",
                (watch, INCIDENTS_SHOWN),
            ),
            (
                "SELECT id, kind, state, created_at, code_until, delivered_at, failed_at"
                " FROM channel WHERE watch = ? ORDER BY created_at, id",
                (watch,),
            ),
            ("SELECT max(finished_at) FROM tick", ()),
        )
        if not rows[0]:
            return None
        facts = ("address", "host", "created_at", "expires_at", "ended_by", "paused_at",
                 "checked_at", "last")  # fmt: skip
        found: dict[str, Any] = dict(zip(facts, rows[0][0], strict=True))
        found["last"] = json.loads(found["last"]) if found["last"] else None
        found["results"] = [
            {"at": at, "verdict": verdict, "stopped_at": step, "timings_ms": _loads(timings)}
            for at, verdict, step, timings in rows[1]
        ]
        found["days"] = [
            dict(zip(("day", "working", "broken", "could_not_check"), row, strict=True))
            for row in rows[2]
        ]
        found["incidents"] = [
            {
                "opened_at": opened,
                "closed_at": closed,
                "events": [_event(event[1:]) for event in rows[4] if event[0] == incident],
            }
            for incident, opened, closed in rows[3]
        ]
        names = ("id", "kind", "state", "created_at", "code_until", "delivered_at", "failed_at")
        found["channels"] = [dict(zip(names, row, strict=True)) for row in rows[5]]
        found["last_tick_at"] = rows[6][0][0]
        return found

    # --- Channels --------------------------------------------------------------------------

    def add_channel(
        self, channel: str, watch: str, kind: str, secret: str, code_hash: str, now: float
    ) -> bool:
        rows = self._transact(
            *_forget_waiting(now),
            (
                "INSERT INTO channel (id, watch, kind, secret, state, created_at, code_hash,"
                " code_until) SELECT ?, id, ?, ?, 'waiting', ?, ?, ? FROM watch WHERE id = ?"
                " AND (SELECT count(*) FROM channel AS c WHERE c.watch = watch.id) < ?"
                " RETURNING id",
                (channel, kind, secret, now, code_hash, now + CODE_SECONDS, watch,
                 CHANNELS_PER_WATCH),
            ),
        )  # fmt: skip
        return bool(rows[-1])

    def waiting_channel(self, channel: str, watch: str) -> tuple[str, str] | None:
        """The kind and the encrypted secret of a channel that waits for its code."""
        (rows,) = self._ask(
            (
                "SELECT kind, secret FROM channel WHERE id = ? AND watch = ? AND state = 'waiting'",
                (channel, watch),
            )
        )
        return (str(rows[0][0]), str(rows[0][1])) if rows else None

    def new_code(self, channel: str, code_hash: str, now: float) -> bool:
        (rows,) = self._ask(
            (
                "UPDATE channel SET code_hash = ?, code_until = ?, code_tries = 0"
                " WHERE id = ? AND state = 'waiting' RETURNING id",
                (code_hash, now + CODE_SECONDS, channel),
            )
        )
        return bool(rows)

    def try_code(self, channel: str, watch: str, now: float) -> tuple[str, int] | None:
        """Use up one try, before anybody knows whether the code is right.

        Returns what to compare with and the tries that are left.
        """
        (rows,) = self._ask(
            (
                "UPDATE channel SET code_tries = code_tries + 1 WHERE id = ? AND watch = ?"
                " AND state = 'waiting' AND code_until > ? AND code_tries < ?"
                " RETURNING code_hash, code_tries",
                (channel, watch, now, CODE_TRIES),
            )
        )
        return (str(rows[0][0]), CODE_TRIES - _int(rows[0][1])) if rows else None

    def channel_state(self, channel: str, watch: str) -> str | None:
        (rows,) = self._ask(
            ("SELECT state FROM channel WHERE id = ? AND watch = ?", (channel, watch))
        )
        return str(rows[0][0]) if rows else None

    def activate(self, channel: str, code_hash: str) -> bool:
        (rows,) = self._ask(
            (
                "UPDATE channel SET state = 'active', code_hash = NULL"
                " WHERE id = ? AND state = 'waiting' AND code_hash = ? RETURNING id",
                (channel, code_hash),
            )
        )
        return bool(rows)

    def delete_channel(self, channel: str, watch: str) -> bool:
        rows = self._transact(
            ("DELETE FROM outbox WHERE channel = ? AND watch = ?", (channel, watch)),
            ("DELETE FROM channel WHERE id = ? AND watch = ? RETURNING id", (channel, watch)),
        )
        return bool(rows[1])

    # --- Ticks -----------------------------------------------------------------------------

    def start_tick(self, execution: str, now: float) -> bool:
        """Note an execution, or return False if it was already noted."""
        (rows,) = self._ask(
            (
                "INSERT INTO tick (id, started_at) VALUES (?, ?) ON CONFLICT DO NOTHING"
                " RETURNING id",
                (execution, now),
            )
        )
        return bool(rows)

    def finish_tick(self, execution: str, checked: int, sent: int, now: float) -> None:
        """Delete what is too old, and note the end, which the health check looks at."""
        ended = "IN (SELECT id FROM watch WHERE expires_at <= ?)"
        old_incidents = "closed_at <= ?"
        self._transact(
            *_delete(ended, (now - KEEP_ENDED_SECONDS,)),
            ("DELETE FROM result WHERE at <= ?", (now - KEEP_RESULTS_SECONDS,)),
            ("DELETE FROM day WHERE day < ?", (_day(now - KEEP_RESULTS_SECONDS),)),
            (
                "DELETE FROM incident_event WHERE incident IN"
                f" (SELECT id FROM incident WHERE {old_incidents})",
                (now - KEEP_INCIDENTS_SECONDS,),
            ),
            (f"DELETE FROM incident WHERE {old_incidents}", (now - KEEP_INCIDENTS_SECONDS,)),
            *_forget_waiting(now),
            ("DELETE FROM tick WHERE started_at <= ?", (now - KEEP_TICKS_SECONDS,)),
            (
                "UPDATE tick SET finished_at = ?, checked = ?, sent = ? WHERE id = ?",
                (now, checked, sent, execution),
            ),
        )

    def last_tick(self, now: float) -> float | None:
        """When a tick last finished, or None if no watch waits for one.

        Before the first tick, the time since which one was needed.
        """
        ((row,),) = self._ask(
            (
                "SELECT (SELECT max(finished_at) FROM tick),"
                " (SELECT min(created_at) FROM watch WHERE expires_at > ? AND paused_at IS NULL)",
                (now,),
            )
        )
        finished, needed_since = row
        if needed_since is None:
            return None
        return _float(needed_since if finished is None else finished)

    def claim(self, holder: str, most: int, now: float) -> list[Due]:
        """Take a lease on watches that are due. No other tick gets them while it lasts."""
        _, rows = self._transact(
            (
                "UPDATE watch SET lease_until = ?, lease_holder = ? WHERE id IN (SELECT id FROM"
                " watch WHERE (next_due <= ? OR next_due > ?) AND expires_at > ?"
                " AND (lease_until <= ? OR lease_until > ?) AND paused_at IS NULL"
                " ORDER BY next_due, id LIMIT ?)",
                # No time is ever set this far ahead, unless a clock was wrong for a moment.
                (
                    now + LEASE_SECONDS,
                    holder,
                    now,
                    now + 2 * REST_SECONDS,
                    now,
                    now,
                    now + 2 * LEASE_SECONDS,
                    most,
                ),
            ),
            (
                "SELECT w.id, w.address, w.host, w.expires_at, w.end_told,"
                " EXISTS (SELECT 1 FROM blocked_host AS b"
                " WHERE substr('.' || w.host, -length(b.host) - 1) = '.' || b.host),"
                " i.id, i.opened_at, i.announced,"
                " CASE WHEN w.silent_until >= ? THEN w.silent_at END,"
                # Who watches the same address need not read the same file again.
                " (SELECT max(r.robots_at) FROM watch AS r"
                " WHERE r.address = w.address AND r.ended_by IS NULL)"
                " FROM watch AS w"
                " LEFT JOIN incident AS i ON i.watch = w.id AND i.closed_at IS NULL"
                " WHERE w.lease_holder = ? ORDER BY w.next_due, w.id",
                (now, holder),
            ),
        )
        return [_due(row, holder) for row in rows]

    def save(self, statements: Sequence[Statement]) -> None:
        """Write what `outcome` and `stopped` made, for one watch or for several."""
        self._transact(*statements)

    # --- Alerts ----------------------------------------------------------------------------

    def claim_alerts(self, holder: str, most: int, now: float) -> list[Alert]:
        """Take a lease on alerts that are due, only ever the oldest one of each channel.

        So nobody reads "works again" before "is broken".
        """
        _, rows = self._transact(
            (
                "UPDATE outbox SET tries = tries + 1, lease_until = ?, lease_holder = ?"
                " WHERE id IN (SELECT o.id FROM outbox AS o WHERE o.next_try <= ?"
                " AND o.lease_until <= ? AND NOT EXISTS (SELECT 1 FROM outbox AS p"
                " WHERE p.channel = o.channel AND p.id < o.id) ORDER BY o.id LIMIT ?)",
                (now + LEASE_SECONDS, holder, now, now, most),
            ),
            (
                "SELECT o.id, o.channel, c.kind, c.secret, o.text, o.tries FROM outbox AS o"
                " JOIN channel AS c ON c.id = o.channel WHERE o.lease_holder = ? ORDER BY o.id",
                (holder,),
            ),
        )
        return [
            Alert(_int(id_), holder, str(channel), str(kind), str(secret), str(text), _int(tries))
            for id_, channel, kind, secret, text, tries in rows
        ]

    def delivered(self, alert: Alert, now: float) -> None:
        self._transact(
            ("UPDATE channel SET delivered_at = ? WHERE id = ?", (now, alert.channel)),
            _done_with(alert),
        )

    def not_delivered(self, alert: Alert, now: float) -> None:
        """Try again on a later tick, or give up after the last try."""
        later: Statement = (
            "UPDATE outbox SET next_try = ?, lease_until = 0, lease_holder = NULL"
            " WHERE id = ? AND lease_holder = ?",
            (now + ALERT_PAUSE_SECONDS, alert.id, alert.holder),
        )
        self._transact(
            ("UPDATE channel SET failed_at = ? WHERE id = ?", (now, alert.channel)),
            _done_with(alert) if alert.tries >= ALERT_TRIES else later,
        )

    def turn_off(self, channel: str, now: float) -> None:
        self._transact(
            (
                "UPDATE channel SET state = 'off', failed_at = ? WHERE id = ?",
                (now, channel),
            ),
            ("DELETE FROM outbox WHERE channel = ?", (channel,)),
        )


_LIVE = "(SELECT count(*) FROM watch WHERE expires_at > ?)"
_LIVE_HERE = "(SELECT count(*) FROM watch WHERE expires_at > ? AND host = ?)"
#: Takes the time and `_idle_until`.
_IDLE = (
    "expires_at > ? AND expires_at <= ? AND NOT EXISTS"
    " (SELECT 1 FROM channel AS c WHERE c.watch = watch.id AND c.state = 'active')"
)


def _idle_until(now: float) -> float:
    return now + WATCH_SECONDS - IDLE_SECONDS


def _make_room(host: str, most: int, now: float, ended: str | None = None) -> Statement:
    """If all places are taken, end the watch that has told nobody for the longest time.

    Only when that makes the next statement work: for a new watch, or for `ended` to come back.
    """
    comes_back = ""
    args: list[Value] = [now, now, _idle_until(now), now, most, now, host, WATCHES_PER_HOST]
    if ended is not None:
        comes_back = " AND EXISTS (SELECT 1 FROM watch WHERE id = ? AND expires_at <= ?)"
        args += (ended, now)
    return (
        "UPDATE watch SET expires_at = ?, ended_by = 'place', lease_until = 0, lease_holder = NULL"
        f" WHERE id = (SELECT id FROM watch WHERE {_IDLE} ORDER BY expires_at, id LIMIT 1)"
        f" AND {_LIVE} = ? AND {_LIVE_HERE} < ?{comes_back}",
        args,
    )


# --- What follows from a check ---------------------------------------------------------------


def not_now(due: Due, now: float) -> Statement:
    """Give a watch back unchecked, and still due. That says nothing about its site, so the silence
    of the last check goes on counting until the next one."""
    return (
        "UPDATE watch SET lease_until = 0, lease_holder = NULL, silent_until = ?"
        " WHERE id = ? AND lease_holder = ?",
        (now + SILENCE_SECONDS, due.id, due.holder),
    )


def after_silence(due: Due, seen: WebResult) -> WebResult:
    """Call a site broken that was silent in the last check, and now through a long wait too.

    A single check cannot tell it from one that is asleep. What is said is only what was seen.
    """
    if not kept_silent(seen) or due.silent_at is None:
        return seen
    at = datetime.fromisoformat(seen["checked_at"]).timestamp()
    waited = round((seen["timings_ms"] or {}).get("total", 0) / 1000)
    minutes = max(1, round((at - due.silent_at) / 60))
    changed = seen.copy()
    changed["verdict"] = "broken"
    changed["summary"] = (
        "The site took the request and did not answer, in two checks one after the other, "
        f"about {minutes} minute{'' if minutes == 1 else 's'} apart. "
        f"The second time Helix waited {waited} seconds"
    )
    changed["cause"] = {
        "name": "timeout",
        "confidence": "high",
        "basis": "Helix waited and got no answer. Why the site is silent cannot be seen from "
        "outside",
    }
    changed["next_step"] = (
        "Look in the app's logs for requests that hang. If the site goes to sleep while nobody "
        "visits it, look there for why it does not wake up."
    )
    return changed


def what_changed(due: Due, seen: WebResult, new_id: str) -> Change | None:
    """The rules of the engine's own incidents: open once, tell each cause once, close when the
    site works. "Could not check" changes nothing."""
    at = datetime.fromisoformat(seen["checked_at"]).timestamp()
    open_ = due.incident
    if seen["verdict"] == "working" and open_ is not None:
        return Change("recovered", open_)
    if seen["verdict"] != "broken":
        return None
    cause = seen["cause"]["name"] if seen["cause"] else "unknown"
    if open_ is None:
        return Change("opened", Incident(new_id, at, (cause,)))
    if cause in open_.announced:
        return None
    return Change("new_cause", Incident(open_.id, open_.opened_at, (*open_.announced, cause)))


def outcome(
    due: Due,
    seen: WebResult,
    change: Change | None,
    notices: Sequence[Notice],
    now: float,
    *,
    silent: bool,
    robots_at: float | None,
) -> list[Statement]:
    """Everything that one check leaves behind. The last statement gives the lease back.

    `robots_at` is None if robots.txt was not read this time.
    """
    held = (due.id, due.holder)
    at = datetime.fromisoformat(seen["checked_at"]).timestamp()
    cause = seen["cause"]
    statements: list[Statement] = [
        (
            "INSERT INTO result (watch, at, verdict, cause, status, stopped_at, tries, timings)"
            f" SELECT ?, ?, ?, ?, ?, ?, ?, ? WHERE {_HELD}",
            (due.id, at, seen["verdict"], cause["name"] if cause else None, seen["status"],
             seen["stopped_at"], seen["tries"], json.dumps(seen["timings_ms"]), *held),
        ),
        (
            "INSERT INTO day (watch, day, working, broken, unclear)"
            f" SELECT ?, ?, ?, ?, ? WHERE {_HELD} ON CONFLICT (watch, day) DO UPDATE SET"
            " working = working + excluded.working, broken = broken + excluded.broken,"
            " unclear = unclear + excluded.unclear",
            (due.id, _day(at), *(int(seen["verdict"] == verdict) for verdict in
             ("working", "broken", "could not check")), *held),
        ),
    ]  # fmt: skip
    if change is not None:
        incident = change.incident
        announced = json.dumps(incident.announced)
        if change.kind == "opened":
            statements.append(
                (
                    "INSERT INTO incident (id, watch, opened_at, announced)"
                    f" SELECT ?, ?, ?, ? WHERE {_HELD}",
                    (incident.id, due.id, incident.opened_at, announced, *held),
                )
            )
        else:
            closed_at = at if change.kind == "recovered" else None
            statements.append(
                (
                    f"UPDATE incident SET announced = ?, closed_at = ? WHERE id = ? AND {_HELD}",
                    (announced, closed_at, incident.id, *held),
                )
            )
        statements.append(
            (
                "INSERT INTO incident_event (incident, at, kind, cause, confidence, summary,"
                f" next_step, evidence) SELECT ?, ?, ?, ?, ?, ?, ?, ? WHERE {_HELD}",
                (incident.id, at, change.kind, cause["name"] if cause else None,
                 cause["confidence"] if cause else None, seen["summary"], seen["next_step"],
                 json.dumps(seen["evidence"]), *held),
            )
        )  # fmt: skip
    statements += [_tell(due, notice, now) for notice in notices]
    if any(notice.about_the_end for notice in notices):
        statements.append(
            (
                "UPDATE watch SET end_told = EXISTS (SELECT 1 FROM channel WHERE watch = ?"
                " AND state = 'active') WHERE id = ? AND lease_holder = ?",
                (due.id, *held),
            )
        )
    statements.append(
        (
            "UPDATE watch SET checked_at = ?, last_result = ?, next_due = ?, silent_at = ?,"
            " silent_until = ?, robots_at = coalesce(?, robots_at), lease_until = 0,"
            " lease_holder = NULL WHERE id = ? AND lease_holder = ?",
            (
                at,
                json.dumps(seen),
                now + REST_SECONDS,
                at if silent else None,
                now + SILENCE_SECONDS if silent else None,
                robots_at,
                *held,
            ),
        )
    )
    return statements


def stopped(due: Due, why: str, notice: Notice, now: float) -> list[Statement]:
    """End a watch whose site has asked Helix to stay away: "opted_out" or "robots"."""
    return [
        _tell(due, notice, now),
        (
            "UPDATE watch SET expires_at = ?, ended_by = ?, lease_until = 0, lease_holder = NULL"
            " WHERE id = ? AND lease_holder = ?",
            (now, why, due.id, due.holder),
        ),
    ]


def _tell(due: Due, notice: Notice, now: float) -> Statement:
    """One alert for each channel that is active at this moment."""
    return (
        "INSERT INTO outbox (watch, channel, text, created_at, next_try)"
        f" SELECT ?, id, ?, ?, ? FROM channel WHERE watch = ? AND state = 'active' AND {_HELD}",
        (due.id, notice.text, now, now, due.id, due.id, due.holder),
    )


def _done_with(alert: Alert) -> Statement:
    return ("DELETE FROM outbox WHERE id = ? AND lease_holder = ?", (alert.id, alert.holder))


def _forget_waiting(now: float) -> tuple[Statement]:
    return (
        (
            "DELETE FROM channel WHERE state = 'waiting' AND code_until <= ?",
            (now - FORGET_WAITING_SECONDS,),
        ),
    )


def _delete(which: str, args: Sequence[Value]) -> list[Statement]:
    """Delete watches and everything that belongs to them, the watches themselves last."""
    incidents = f"(SELECT id FROM incident WHERE watch {which})"
    return [
        (f"DELETE FROM incident_event WHERE incident IN {incidents}", args),
        *(
            (f"DELETE FROM {table} WHERE watch {which}", args)
            for table in ("incident", "result", "day", "outbox", "channel")
        ),
        (f"DELETE FROM watch WHERE id {which}", args),
    ]


def _due(row: Row, holder: str) -> Due:
    id_, address, host, expires_at, end_told, blocked, *more = row
    incident, opened, announced, silent_at, robots_at = more
    return Due(
        id=str(id_),
        address=str(address),
        host=str(host),
        holder=holder,
        expires_at=_float(expires_at),
        end_told=bool(end_told),
        blocked=bool(blocked),
        incident=None
        if incident is None
        else Incident(str(incident), _float(opened), tuple(json.loads(str(announced)))),
        silent_at=None if silent_at is None else _float(silent_at),
        robots_at=_float(robots_at),
    )


def _event(row: Row) -> dict[str, Any]:
    at, kind, cause, confidence, summary, next_step, evidence = row
    return {
        "at": at,
        "kind": kind,
        "cause": None if cause is None else {"name": cause, "confidence": confidence},
        "summary": summary,
        "next_step": next_step,
        "evidence": _loads(evidence) or [],
    }


def _day(at: float) -> str:
    return datetime.fromtimestamp(at, UTC).date().isoformat()


def _loads(text: Value) -> Any:
    return None if text is None else json.loads(str(text))


def _int(value: Value) -> int:
    return int(value or 0)


def _float(value: Value) -> float:
    return float(value or 0)
