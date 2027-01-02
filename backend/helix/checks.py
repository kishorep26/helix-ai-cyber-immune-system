"""Count first, then let the engine look.

The engine asks `Hosted.vet_url` about every address just before it opens it: the typed one, and
each one a redirect leads to. Then it asks `Hosted.vet_addresses` about the servers that the name
leads to, just before it connects to one of them. `_Counting` uses both moments to count, so nobody
can get around the limits with a redirect, or with a name server that changes its answers.
"""

from __future__ import annotations

import secrets
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, fields, replace
from typing import Any
from urllib.parse import urlsplit

from helix import robots
from helix.engine import (
    DEFAULT_CONTROL_URLS,
    Check,
    Hosted,
    NotAllowed,
    WebResult,
    check_address,
    probe,
    redact,
)
from helix.limits import REUSE_SECONDS, Keys, refusal
from helix.logs import log
from helix.opt_out import OptOutAnswer, file_address, read_wish
from helix.problems import Code, Problem, opted_out, unavailable
from helix.store import Rule, Store, StoreDown, Taken, Usage

#: How many visitors over their limit are remembered without asking the store.
MAX_REMEMBERED = 10_000


@dataclass(frozen=True)
class Answer:
    result: dict[str, Any]
    #: True when this is the result of an earlier check of the same address.
    reused: bool
    #: What the visitor has left: in these ten minutes, and in these 24 hours.
    remaining: tuple[int, int]


class _Reused(Exception):
    def __init__(self, result: dict[str, Any]) -> None:
        self.result = result


@dataclass(frozen=True, kw_only=True)
class _Counting(Hosted):
    before_opening: Callable[[str], None]
    before_connecting: Callable[[str, tuple[str, ...]], None]

    def vet_url(self, url: str) -> None:
        super().vet_url(url)
        self.before_opening(url)

    def vet_addresses(self, url: str, addresses: tuple[str, ...]) -> None:
        self.before_connecting(url, addresses)


class Checker:
    def __init__(self, store: Store, hosted: Hosted, salt: str) -> None:
        self._store = store
        self._hosted = hosted
        self._keys = Keys(salt)
        #: Visitors who are over their limit, and the answer they get until it ends.
        self._over: dict[str, Problem] = {}
        self._lock = threading.Lock()

    def check(self, typed: str, network: str) -> Answer:
        """Check an address for the visitor in this network, or raise a Problem that says why not.

        Blocks for as long as the check takes.
        """
        started = time.monotonic()
        remaining = self._count_visitor(network)
        gate = self._gate(network)
        result: WebResult | None = None
        try:
            result = check_address(typed, self._counting(gate, gate.before_opening))
        except _Reused as earlier:
            log("check", outcome="reused")
            return Answer(earlier.result, True, remaining)
        finally:
            gate.close(result)
        if gate.stopped is not None:  # the engine took it for a fault of its own
            raise gate.stopped
        log(
            "check",
            outcome=result["verdict"],
            cause=result["cause"]["name"] if result["cause"] else None,
            # Never for a refused address, and never more than the name of the site.
            host=_shown_host(result["address"]),
            status=result["status"],
            tries=result["tries"],
            seconds=round(time.monotonic() - started, 2),
        )
        if result["verdict"] == "not allowed":
            raise Problem(Code.ADDRESS_NOT_ALLOWED, f"{result['summary']}.")
        return Answer(dict(result), False, remaining)

    def opt_out(self, typed: str, network: str) -> OptOutAnswer:
        """Read the one file in which a site's owner can ask Helix to stay away, or to come back.

        The file is the proof: nobody else can put it there. So it is asked for on the site's own
        name and without following a redirect, which could lead to somebody else's file.
        """
        remaining = self._count_visitor(network)
        host, url = file_address(typed)
        gate = self._gate(network)
        hosted = replace(self._counting(gate, gate.before_opening_the_file), max_redirects=0)
        try:
            seen = probe(Check("opt-out", url, hosted.seconds_per_try), hosted)
        finally:
            gate.close(None)
        wish = read_wish(seen)
        try:
            if wish.blocked is None:
                blocked_by = self._store.blocked_by(host)
            else:
                blocked_by = self._store.set_blocked(host, wish.blocked, time.time())
        except StoreDown as exc:
            log("store_down", reason=str(exc))
            raise unavailable() from None
        log("opt_out", host=redact(host), wish=wish.blocked, status=seen.status)
        return OptOutAnswer(host, wish, blocked_by, self._store.lasting, remaining)

    def robots_refuse(self, address: str, network: str) -> bool:
        """Whether the robots.txt of a site keeps Helix from watching this address.

        For a visitor who was counted already. Counts like a check for everything else.
        """
        gate = self._gate(network)  # takes no place among the checks that run at once
        return robots.refuse(address, self._counting(gate, gate.before_opening_robots))

    def _gate(self, network: str) -> _Gate:
        return _Gate(self._store, self._keys, self._take, network, self._hosted)

    def _counting(self, gate: _Gate, before_opening: Callable[[str], None]) -> _Counting:
        same = {field.name: getattr(self._hosted, field.name) for field in fields(Hosted)}
        return _Counting(
            **same, before_opening=before_opening, before_connecting=gate.before_connecting
        )

    def _count_visitor(self, network: str) -> tuple[int, int]:
        """Count a request and say how many are left, in ten minutes and in a day.

        Comes before anything is known about the address, so that trying out what Helix refuses
        is not free either. Who goes on asking over the limit is answered from memory: a flood of
        refusals must not turn into as many questions to the store.
        """
        known = self._over.get(network)
        if known is not None and known.retry_at is not None and time.time() < known.retry_at:
            raise Problem(known.code, known.message, known.retry_at)
        rules = self._keys.visitor(network)
        try:
            usage = self._take(rules)
        except Problem as problem:
            if problem.code is Code.VISITOR_LIMIT:
                with self._lock:
                    if len(self._over) >= MAX_REMEMBERED:
                        self._over.clear()
                    # A copy, because the one that is raised keeps hold of everything on its way.
                    self._over[network] = Problem(problem.code, problem.message, problem.retry_at)
            raise
        ten_minutes, day = (
            max(0, rule.most - use.used) for rule, use in zip(rules, usage, strict=True)
        )
        return ten_minutes, day

    def _take(self, rules: list[Rule], holder: str | None = None) -> list[Usage]:
        now = time.time()
        try:
            taken: Taken = self._store.take(rules, now, holder)
        except StoreDown as exc:
            log("store_down", reason=str(exc))
            raise unavailable() from None
        if not taken.granted:
            problem = refusal(rules, taken, now)
            log("refused", code=problem.code.value[0])
            raise problem
        return taken.usage


class _Gate:
    """What one check has counted so far."""

    def __init__(
        self,
        store: Store,
        keys: Keys,
        take: Callable[[list[Rule], str | None], list[Usage]],
        network: str,
        hosted: Hosted,
    ) -> None:
        self._store = store
        self._keys = keys
        self._take = take
        self._holder = secrets.token_hex(8)
        self._address: str | None = None
        self._network = network
        self._hosted = hosted
        self._hosts: set[str] = set()
        self._ips: set[str] = set()
        self._places: list[Rule] = []
        #: Why the check was ended on the way. Nothing was sent to the address that caused it.
        self.stopped: Problem | None = None

    def before_opening(self, url: str) -> None:
        first = self._address is None
        host = _host(url)
        if not first and (host in self._hosts or url in DEFAULT_CONTROL_URLS):
            # A second try, a redirect within the site, or Helix testing its own network.
            return
        with self._noting():
            if first:
                self._address = self._keys.address(url)
            blocked_by, result = self._store.look(
                host, self._address if first else None, time.time() - REUSE_SECONDS
            )
            if blocked_by is not None:
                raise opted_out()
            if result is not None:
                raise _Reused(result)
            self._count(url, first)

    def before_opening_the_file(self, url: str) -> None:
        """Also for a blocked site, because its owner may want to lift that."""
        self._count(url, first=True)

    def before_opening_robots(self, url: str) -> None:
        host = _host(url)
        if host in self._hosts:
            return
        with self._noting():
            if self._store.blocked_by(host) is not None:  # only ever on the way to the file
                raise NotAllowed("this leads to a site that Helix does not visit")
            rules = [self._keys.host(host)]
            if not self._hosts:
                rules.append(self._keys.everyone())
            self._take(rules, self._holder)
            self._hosts.add(host)

    def before_connecting(self, url: str, addresses: tuple[str, ...]) -> None:
        """Count every server once that one of these connections may go to."""
        new = [ip for ip in addresses if ip not in self._ips]
        if not new or _host(url) not in self._hosts:  # the second is Helix testing its own network
            return
        with self._noting():
            self._take(self._keys.servers(new), self._holder)
            self._ips.update(new)

    @contextmanager
    def _noting(self) -> Iterator[None]:
        """Keep the reason, because the engine takes what is raised here for a fault of its own."""
        try:
            yield
        except StoreDown as exc:
            log("store_down", reason=str(exc))
            self.stopped = unavailable()
            raise self.stopped from None
        except Problem as problem:
            self.stopped = problem
            raise

    def _count(self, url: str, first: bool) -> None:
        host = _host(url)
        rules = [self._keys.host(host)]
        places: list[Rule] = []
        if first:
            sleeping = self._hosted.total_seconds(url) > self._hosted.seconds_in_total
            places = self._keys.places(self._network, sleeping and self._address is not None)
            rules = [self._keys.everyone(), *rules, *places]
        try:
            self._take(rules, self._holder)
        except Problem as problem:
            if problem.code is Code.UNAVAILABLE:  # nobody knows whether it was counted
                self._places += places
            raise
        self._hosts.add(host)
        self._places += places

    def close(self, result: WebResult | None) -> None:
        """Give the place back, and keep the result for the next minute."""
        if not self._places:
            return
        # A fault in Helix and a limit are about now and not about the site.
        worth_keeping = (
            result is not None
            and self.stopped is None
            and result["verdict"] != "not allowed"
            and not (result["note"] or "").startswith("internal error")
        )
        keep = (self._address, result) if worth_keeping and self._address else None
        try:
            self._store.finish(
                [rule.key for rule in self._places],
                self._holder,
                time.time(),
                REUSE_SECONDS,
                keep,
            )
        except StoreDown as exc:
            # The check was counted and is done. The place frees itself after a while.
            log("store_down", reason=str(exc), after_check=True)


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").removesuffix(".")


def _shown_host(address: str | None) -> str | None:
    """The name of the site, unless the engine has hidden it because it looks like a key."""
    try:
        return redact(_host(address or "")) or None
    except ValueError:  # "[hidden]" is not a name
        return None
