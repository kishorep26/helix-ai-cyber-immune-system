"""One round of watching: check what is due, write it down, then send the alerts.

The platform may start two rounds at once, deliver the same one twice, or end one at any moment.
Nothing here relies on the memory of a process: see `watches`.
"""

from __future__ import annotations

import secrets
import time
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field, fields
from urllib.parse import urlsplit

from helix import messages, robots
from helix.channels import Connect, Outcome, SecretBox, connect, send
from helix.engine import (
    DEFAULT_CONTROL_URLS,
    Hosted,
    NotAllowed,
    WebResult,
    check_address,
    kept_silent,
    redact,
)
from helix.limits import SLEEPING_AT_ONCE
from helix.logs import log, log_fault
from helix.messages import Notice
from helix.store import Statement, Store, StoreDown
from helix.watches import (
    ROBOTS_SECONDS,
    TELL_BEFORE_END_SECONDS,
    Alert,
    Due,
    Watches,
    after_silence,
    not_now,
    outcome,
    stopped,
    what_changed,
)

AT_ONCE = 10
#: Seconds after the start of a round.
CLAIM_UNTIL = 120
STOP_AT = 240
#: Checks that end within this time of each other are written down together.
GATHER_SECONDS = 1.0

BLOCKED_ON_THE_WAY = "this site leads to another one, whose owner has asked Helix not to visit it"


@dataclass(frozen=True, kw_only=True)
class _Watching(Hosted):
    """The rules for strangers, and the opt-outs, for every address on the way."""

    blocked: Callable[[str], bool]

    def vet_url(self, url: str) -> None:
        super().vet_url(url)
        if url not in DEFAULT_CONTROL_URLS and self.blocked(_host(url)):
            raise NotAllowed(BLOCKED_ON_THE_WAY)


#: The same address with the same question is asked once in a round, for all who watch it.
type Question = tuple[str, bool, bool]


@dataclass(frozen=True)
class _Look:
    """None as a result means that robots.txt does not allow the page, so it was not opened."""

    seen: WebResult | None
    #: When robots.txt was read, if this was the time for it.
    robots_at: float | None


@dataclass
class _Round:
    began: float
    checked: int = 0
    sent: int = 0
    asked: dict[Question, Future[_Look]] = field(default_factory=dict)
    waiting: dict[Future[_Look], list[Due]] = field(default_factory=dict)
    #: Checks of sites that were silent before, which may take two minutes each, and the watches
    #: that wait for such a check to start.
    long: set[Future[_Look]] = field(default_factory=set)
    later: list[Due] = field(default_factory=list)
    #: Hosts whose owners were already asked about.
    blocked: dict[str, bool] = field(default_factory=dict)


class Ticker:
    def __init__(
        self,
        store: Store,
        watches: Watches,
        hosted: Hosted,
        box: SecretBox,
        status_pages: str,
        user_agent: str,
        connect: Connect = connect,
    ) -> None:
        self._store = store
        self._watches = watches
        self._hosted = hosted
        self._box = box
        self._pages = status_pages
        self._user_agent = user_agent
        self._connect = connect

    def tick(self, execution: str) -> dict[str, str | int]:
        """Do one round, or nothing if this execution was here before. May raise StoreDown."""
        if not self._watches.start_tick(execution, time.time()):
            log("tick", outcome="repeat")
            return {"status": "repeat", "checked": 0, "sent": 0}
        this = _Round(time.monotonic())
        self._check_all(this)
        self._send_all(this)
        self._watches.finish_tick(execution, this.checked, this.sent, time.time())
        log(
            "tick",
            outcome="done",
            checked=this.checked,
            sent=this.sent,
            seconds=round(time.monotonic() - this.began, 2),
        )
        return {"status": "done", "checked": this.checked, "sent": this.sent}

    # --- Checks ----------------------------------------------------------------------------

    def _check_all(self, this: _Round) -> None:
        pool = ThreadPoolExecutor(AT_ONCE)
        more = True
        try:
            while True:
                self._start_later(this, pool)
                free = AT_ONCE - len(this.waiting)
                # Not for every single free place, because each question to the store costs time.
                if more and free >= AT_ONCE // 2 and _since(this.began) < CLAIM_UNTIL:
                    more = self._claim(this, pool, free)
                    continue
                if not this.waiting:
                    return
                done, _ = wait(this.waiting, max(0, STOP_AT - _since(this.began)), FIRST_COMPLETED)
                if not done:
                    # The leases run out, and a later tick takes these watches again.
                    log("tick_cut_short", unfinished=len(this.waiting))
                    return
                gathered, _ = wait(this.waiting, GATHER_SECONDS)
                self._save(this, done | gathered)
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
            if this.later:
                log("not_now", watches=len(this.later))
                self._write([not_now(due, time.time()) for due in this.later])

    def _claim(self, this: _Round, pool: ThreadPoolExecutor, most: int) -> bool:
        """Start checks, and say whether more watches may be due."""
        try:
            claimed = self._watches.claim(secrets.token_hex(8), most, time.time())
        except StoreDown as exc:
            log("store_down", reason=str(exc), during="claim")
            return False
        left = []
        for due in claimed:
            this.blocked[due.host] = due.blocked
            if due.blocked:
                notice = messages.stopped(due.host)
                left += stopped(due, "opted_out", notice, time.time())
                log("watch_ended", host=redact(due.host), reason="opted out")
                continue
            if due.silent_at is None:
                self._start(this, pool, due)
            else:
                this.later.append(due)
        self._write(left)
        return len(claimed) == most

    def _start_later(self, this: _Round, pool: ThreadPoolExecutor) -> None:
        """Start the long checks that fit in now. What never fits is left for the next round."""
        for due in list(this.later):
            room = (
                len(this.long & this.waiting.keys()) < SLEEPING_AT_ONCE
                and len(this.waiting) < AT_ONCE
                and _since(this.began) < CLAIM_UNTIL
            )
            if room or _question(due) in this.asked:
                this.later.remove(due)
                this.long.add(self._start(this, pool, due))

    def _start(self, this: _Round, pool: ThreadPoolExecutor, due: Due) -> Future[_Look]:
        question = _question(due)
        if question not in this.asked:
            now = time.time()
            # Not at the very end, where it could take the time that the check itself needs.
            read = (
                now - due.robots_at >= ROBOTS_SECONDS
                and _since(this.began) < CLAIM_UNTIL - robots.SECONDS
            )
            this.asked[question] = pool.submit(self._look, this, question, now if read else None)
        future = this.asked[question]
        this.waiting.setdefault(future, []).append(due)
        return future

    def _look(self, this: _Round, question: Question, robots_at: float | None) -> _Look:
        address, had_incident, patient = question

        def blocked(host: str) -> bool:
            if host not in this.blocked:  # a redirect has led to a host that nobody watches
                this.blocked[host] = self._store.blocked_by(host) is not None
            return this.blocked[host]

        same = {item.name: getattr(self._hosted, item.name) for item in fields(Hosted)}
        hosted = _Watching(**same, blocked=blocked)
        if robots_at is not None and robots.refuse(address, hosted):
            return _Look(None, robots_at)
        seen = check_address(address, hosted, had_incident=had_incident, patient=patient)
        return _Look(seen, robots_at)

    def _save(self, this: _Round, done: set[Future[_Look]]) -> None:
        statements: list[Statement] = []
        number = 0
        for future in done:
            for due in this.waiting.pop(future):
                try:
                    statements += self._outcome(due, future.result())
                except Exception as exc:  # one watch must not stop the others
                    log_fault("check_fault", exc)
                    continue
                number += 1
        if self._write(statements):
            this.checked += number

    def _outcome(self, due: Due, look: _Look) -> list[Statement]:
        now = time.time()
        if look.seen is None:
            log("watch_ended", host=redact(due.host), reason="robots.txt")
            return stopped(due, "robots", messages.stopped_by_robots(due.host), now)
        silent = kept_silent(look.seen)
        seen = after_silence(due, as_watched(look.seen))
        page = self._pages + due.id
        change = what_changed(due, seen, secrets.token_hex(8))
        notices: list[Notice] = []
        if change is not None:
            if change.kind == "opened":
                notices.append(messages.opened(due.host, seen, page))
            elif change.kind == "new_cause":
                notices.append(messages.new_cause(due.host, seen, page))
            else:
                since = change.incident.opened_at
                notices.append(messages.recovered(due.host, since, seen, page))
        if not due.end_told and due.expires_at - now <= TELL_BEFORE_END_SECONDS:
            notices.append(messages.ending(due.host, due.expires_at, page))
        log(
            "watched",
            host=redact(due.host),
            outcome=seen["verdict"],
            cause=seen["cause"]["name"] if seen["cause"] else None,
            change=change.kind if change else None,
        )
        return outcome(due, seen, change, notices, now, silent=silent, robots_at=look.robots_at)

    def _write(self, statements: list[Statement]) -> bool:
        if not statements:
            return True
        try:
            self._watches.save(statements)
        except StoreDown as exc:
            # All or nothing was written. If nothing, a later tick takes these watches again.
            log("store_down", reason=str(exc), during="save")
            return False
        return True

    # --- Alerts ----------------------------------------------------------------------------

    def _send_all(self, this: _Round) -> None:
        with ThreadPoolExecutor(AT_ONCE) as pool:
            while _since(this.began) < STOP_AT:
                try:
                    alerts = self._watches.claim_alerts(secrets.token_hex(8), AT_ONCE, time.time())
                except StoreDown as exc:
                    log("store_down", reason=str(exc), during="alerts")
                    return
                if not alerts:
                    return
                this.sent += sum(pool.map(self._send, alerts))

    def _send(self, alert: Alert) -> bool:
        secret = self._box.unlock(alert.secret)
        result = Outcome.GONE
        if secret is None:
            log("channel_unreadable", kind=alert.kind)
        else:
            result = send(alert.kind, secret, alert.text, self._user_agent, self._connect)
        log("alert", kind=alert.kind, outcome=result.value, tries=alert.tries)

        def note() -> None:
            if result is Outcome.SENT:
                self._watches.delivered(alert, time.time())
            elif result is Outcome.GONE:
                self._watches.turn_off(alert.channel, time.time())
            else:
                self._watches.not_delivered(alert, time.time())

        # If this is not written down, a later tick sends the same alert once more.
        for pause in (0.2, 1.0, 0.0):
            try:
                note()
                break
            except StoreDown as exc:
                log("store_down", reason=str(exc), during="alert")
                time.sleep(pause)
        return result is Outcome.SENT


def as_watched(seen: WebResult) -> WebResult:
    """A watch has three states. What Helix may not open is a site that it could not check."""
    if seen["verdict"] != "not allowed":
        return seen
    changed = seen.copy()
    changed["verdict"] = "could not check"
    return changed


def _question(due: Due) -> Question:
    return due.address, due.incident is not None, due.silent_at is not None


def _since(began: float) -> float:
    return time.monotonic() - began


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").removesuffix(".")
