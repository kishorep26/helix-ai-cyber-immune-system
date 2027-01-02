"""Where Helix counts, so that no limit can be passed by asking many times at once.

Everything is written as plain SQLite statements, which run on a local file, in memory, and on
Turso. Each decision is ONE statement: SQLite runs writing statements one after the other, so two
requests can never both take the last place, whichever server they arrive at. What belongs
together without being one decision goes through `transact`.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from abc import ABC, abstractmethod
from collections.abc import Sequence
from typing import Any, NamedTuple

type Value = str | int | float | None
type Statement = tuple[str, Sequence[Value]]
type Row = tuple[Value, ...]

#: Nothing is kept longer than this. The longest limit looks back 24 hours.
KEEP_SECONDS = 48 * 3600

_SCHEMA = (
    # One row for each counted use. Keys are salted hashes, or a fixed word such as "everyone".
    "CREATE TABLE IF NOT EXISTS counter (key TEXT NOT NULL, at REAL NOT NULL, holder TEXT)",
    "CREATE INDEX IF NOT EXISTS counter_key_at ON counter (key, at)",
    "CREATE INDEX IF NOT EXISTS counter_at ON counter (at)",
    "CREATE TABLE IF NOT EXISTS recent_result"
    " (key TEXT PRIMARY KEY, at REAL NOT NULL, result TEXT NOT NULL)",
    # Sites whose owners asked Helix to stay away. Kept until they ask it back, and in plain text,
    # so that a new salt does not forget them.
    "CREATE TABLE IF NOT EXISTS blocked_host (host TEXT PRIMARY KEY, at REAL NOT NULL)",
)


class StoreDown(Exception):
    """The counters could not be read or written. Whoever asked must be refused."""


class Rule(NamedTuple):
    """At most `most` uses of `key` in any stretch of `seconds`."""

    key: str
    most: int
    seconds: float


class Usage(NamedTuple):
    used: int
    oldest: float | None


class Taken(NamedTuple):
    granted: bool
    #: One for each rule, in the same order, after the decision.
    usage: list[Usage]


class Store(ABC):
    """The counters. The three kinds differ only in how they run statements."""

    #: Whether what is written outlives the process.
    lasting = True

    def __init__(self) -> None:
        self._ready = False

    @abstractmethod
    def _run(self, statements: Sequence[Statement]) -> list[list[Row]]:
        """Run statements in order, each on its own, or raise StoreDown."""

    def _run_together(self, statements: Sequence[Statement]) -> list[list[Row]]:
        """Run statements as one transaction: all of them or, with StoreDown, none.

        After a timeout nobody knows which of the two it was.
        """
        raise NotImplementedError

    def ask(self, *statements: Statement) -> list[list[Row]]:
        """Run statements in order, each on its own, in one round trip."""
        return self._ask(*statements)

    def transact(self, *statements: Statement) -> list[list[Row]]:
        """Run statements as one transaction, in one round trip."""
        if not self._ready:
            self._ask()
        return self._run_together(statements)

    def _ask(self, *statements: Statement) -> list[list[Row]]:
        # The tables are made with the first question, which saves a round trip at every start.
        first = [] if self._ready else [(sql, ()) for sql in _SCHEMA]
        rows = self._run([*first, *statements])[len(first) :]
        self._ready = True
        return rows

    def take(self, rules: Sequence[Rule], now: float, holder: str | None = None) -> Taken:
        """Count one use under every rule, or under none of them if any is used up.

        `holder` marks the use that `finish` takes away again.
        """
        marks = ", ".join("(?, ?, ?)" for _ in rules)
        decide: list[Value] = []
        report: list[Value] = []
        for number, rule in enumerate(rules):
            decide += (rule.key, rule.most, now - rule.seconds)
            report += (number, rule.key, now - rule.seconds)
        added, usage = self._ask(
            (
                "INSERT INTO counter (key, at, holder)"
                f" WITH asked (key, most, since) AS (VALUES {marks})"
                " SELECT DISTINCT key, ?, ? FROM asked WHERE NOT EXISTS ("
                "SELECT 1 FROM asked AS a WHERE ("
                "SELECT count(*) FROM counter AS c WHERE c.key = a.key AND c.at > a.since"
                ") >= a.most) RETURNING key",
                [*decide, now, holder],
            ),
            (
                f"WITH asked (number, key, since) AS (VALUES {marks})"
                " SELECT"
                " (SELECT count(*) FROM counter AS c WHERE c.key = a.key AND c.at > a.since),"
                " (SELECT min(at) FROM counter AS c WHERE c.key = a.key AND c.at > a.since)"
                " FROM asked AS a ORDER BY number",
                report,
            ),
        )
        return Taken(
            bool(added),
            [
                Usage(int(used or 0), None if oldest is None else float(oldest))
                for used, oldest in usage
            ],
        )

    def blocked_by(self, host: str) -> str | None:
        """The host, or the one above it, whose owner asked Helix to stay away."""
        (rows,) = self._ask(_blocked_by(host))
        return str(rows[0][0]) if rows else None

    def set_blocked(self, host: str, blocked: bool, now: float) -> str | None:
        """Block or unblock a host, and return what `blocked_by` says afterwards."""
        change: Statement = ("DELETE FROM blocked_host WHERE host = ?", (host,))
        if blocked:
            change = ("INSERT OR REPLACE INTO blocked_host (host, at) VALUES (?, ?)", (host, now))
        _, rows = self._ask(change, _blocked_by(host))
        return str(rows[0][0]) if rows else None

    def look(
        self, host: str, key: str | None, since: float
    ) -> tuple[str | None, dict[str, Any] | None]:
        """In one round trip: what `blocked_by` says, and the result kept under a key."""
        blocked, results = self._ask(
            _blocked_by(host),
            ("SELECT result FROM recent_result WHERE key = ? AND at > ?", (key, since)),
        )
        return (
            str(blocked[0][0]) if blocked else None,
            json.loads(str(results[0][0])) if results else None,
        )

    def finish(
        self,
        places: Sequence[str],
        holder: str,
        now: float,
        keep: float,
        result: tuple[str, Any] | None,
    ) -> None:
        """End a check in one round trip: give its places back, keep its result under its key."""
        statements: list[Statement] = [
            ("DELETE FROM counter WHERE key = ? AND holder = ?", (place, holder))
            for place in places
        ]
        if result is not None:
            statements.append(
                (
                    "INSERT OR REPLACE INTO recent_result (key, at, result) VALUES (?, ?, ?)",
                    (result[0], now, json.dumps(result[1])),
                )
            )
        self._ask(*statements, *_sweep(now, keep))

    def sweep(self, now: float, keep: float) -> None:
        """Delete old counts, and results older than `keep` seconds.

        It writes, so it also shows that writing works.
        """
        self._ask(*_sweep(now, keep))


def _blocked_by(host: str) -> Statement:
    labels = host.split(".")
    names = [".".join(labels[start:]) for start in range(len(labels))]
    marks = ", ".join("?" for _ in names)
    return (
        f"SELECT host FROM blocked_host WHERE host IN ({marks}) ORDER BY length(host) LIMIT 1",
        names,
    )


def _sweep(now: float, keep: float) -> tuple[Statement, Statement]:
    return (
        ("DELETE FROM counter WHERE at <= ?", (now - KEEP_SECONDS,)),
        ("DELETE FROM recent_result WHERE at <= ?", (now - keep,)),
    )


class SqliteStore(Store):
    """A file on this machine, for tests and local use. Several processes may share it."""

    def __init__(self, path: str) -> None:
        super().__init__()
        self._path = path
        self._lock = threading.Lock()
        self._connection: sqlite3.Connection | None = None

    def _run(self, statements: Sequence[Statement]) -> list[list[Row]]:
        with self._lock:
            try:
                return self._each(self._open(), statements)
            except sqlite3.Error as exc:
                raise StoreDown(f"sqlite: {type(exc).__name__}") from None

    def _run_together(self, statements: Sequence[Statement]) -> list[list[Row]]:
        with self._lock:
            try:
                connection = self._open()
                # At once the right to write, so that no other process changes what is read here.
                connection.execute("BEGIN IMMEDIATE")
                try:
                    rows = self._each(connection, statements)
                    connection.execute("COMMIT")
                finally:
                    if connection.in_transaction:
                        connection.execute("ROLLBACK")
                return rows
            except sqlite3.Error as exc:
                raise StoreDown(f"sqlite: {type(exc).__name__}") from None

    def _open(self) -> sqlite3.Connection:
        if self._connection is None:
            self._connection = sqlite3.connect(
                self._path, timeout=5, isolation_level=None, check_same_thread=False
            )
        return self._connection

    @staticmethod
    def _each(connection: sqlite3.Connection, statements: Sequence[Statement]) -> list[list[Row]]:
        return [connection.execute(sql, args).fetchall() for sql, args in statements]

    def close(self) -> None:
        with self._lock:
            if self._connection is not None:
                self._connection.close()
                self._connection = None


class StopGapStore(SqliteStore):
    """STOP-GAP: counts in the memory of one process, for a first release without a database.

    The platform may run several processes at once and ends them when it likes. Each one starts
    from zero, so every limit, also the daily one that protects the shared hosting allowance, can
    be passed several times over. It also forgets which sites asked Helix to stay away. It has to
    be chosen by name in the settings.
    """

    lasting = False

    def __init__(self) -> None:
        super().__init__(":memory:")
