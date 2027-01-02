"""Check every site, and be sure before calling one broken.

A failure counts only when it repeats: each failing check is tried again, with a pause, inside
the same run. When a try got no complete response, well-known control addresses are asked too, so
trouble with the runner's own network is reported as "could not check" and not as an outage.
"""

from __future__ import annotations

import errno
import threading
import time
from collections.abc import Callable, Collection, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from enum import StrEnum

from helix_watcher.causes import Basis, Cause, CauseName, bot_challenge, find_cause
from helix_watcher.config import Check, Config, Host, Site
from helix_watcher.probe import ErrorKind, Observation, probe

#: Pauses before the second and third try. A sleeping Render service that turns the first
#: request away needs up to about 90 seconds to wake.
RETRY_PAUSES = {
    Host.VERCEL: (10.0, 20.0),
    Host.RENDER: (30.0, 60.0),
    Host.GENERIC: (10.0, 20.0),
}
CONTROL_TIMEOUT_SECONDS = 10.0
#: One answer about the runner's network is good for this long.
CONTROL_FRESH_SECONDS = 5.0
#: Failing tries, made while the runner's network was fine, needed to call a check broken.
FAILURES_NEEDED = 2

type Probe = Callable[[Check], Observation]
type Sleep = Callable[[float], None]


class Status(StrEnum):
    OK = "ok"
    FAILING = "failing"
    NOT_CHECKED = "could not check"


@dataclass(frozen=True)
class CheckResult:
    check: Check
    status: Status
    tries: tuple[Observation, ...] = ()
    failed_tries: int = 0
    #: Both set when the check is failing: why, and the try that shows it.
    cause: Cause | None = None
    failure: Observation | None = None
    #: Why the check could not be done, or something worth knowing about a passing one.
    note: str | None = None
    #: The check was not done because of trouble on the watcher's side, not the site's.
    watcher_failed: bool = False

    @property
    def last(self) -> Observation | None:
        return self.tries[-1] if self.tries else None


@dataclass(frozen=True)
class SiteResult:
    site: Site
    checks: tuple[CheckResult, ...]

    @property
    def status(self) -> Status:
        statuses = {c.status for c in self.checks}
        for status in (Status.FAILING, Status.NOT_CHECKED):
            if status in statuses:
                return status
        return Status.OK

    @property
    def failing(self) -> tuple[CheckResult, ...]:
        return tuple(c for c in self.checks if c.status is Status.FAILING)

    @property
    def main_cause(self) -> Cause | None:
        """The cause to lead with: the first named one, else the first."""
        causes = [c.cause for c in self.failing if c.cause is not None]
        named = [c for c in causes if c.name is not CauseName.UNKNOWN]
        return next(iter(named + causes), None)


class Control:
    """Answers "does the runner itself have a working network right now?"."""

    def __init__(
        self, urls: tuple[str, ...], ask: Probe = probe, *, allow_private: bool = False
    ) -> None:
        self._checks = [
            Check("control", url, CONTROL_TIMEOUT_SECONDS, allow_private=allow_private)
            for url in urls
        ]
        self._ask = ask
        self._lock = threading.Lock()
        self._answer: tuple[float, bool] | None = None

    def network_works(self) -> bool:
        with self._lock:
            now = time.monotonic()
            if self._answer is None or now - self._answer[0] > CONTROL_FRESH_SECONDS:
                works = any(self._ask(c).got_response for c in self._checks)
                self._answer = (time.monotonic(), works)
            return self._answer[1]


def check_sites(
    config: Config,
    open_sites: Collection[str] = (),
    *,
    ask: Probe = probe,
    control: Control | None = None,
    sleep: Sleep = time.sleep,
) -> list[SiteResult]:
    """Check all sites side by side. `open_sites` are the names of sites with an open incident."""
    jobs = [(site, check) for site in config.sites for check in site.checks]
    # A runner that looks after private sites may have only private addresses to compare with.
    private = any(check.allow_private for _, check in jobs)
    control = control or Control(config.control_urls, allow_private=private)

    def run(job: tuple[Site, Check]) -> CheckResult:
        site, check = job
        try:
            return run_check(
                check,
                site.host,
                control,
                had_incident=site.name in open_sites,
                ask=ask,
                sleep=sleep,
            )
        except Exception as exc:  # one site's trouble must not stop the others
            note = f"the watcher itself failed on this check ({type(exc).__name__})"
            return CheckResult(check, Status.NOT_CHECKED, note=note, watcher_failed=True)

    # All at once, so that slow sites cannot add up to more than the time limit of the job. The
    # settings file holds at most MAX_CHECKS checks.
    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        results = list(pool.map(run, jobs))
    by_site: dict[str, list[CheckResult]] = {site.name: [] for site in config.sites}
    for (site, _), result in zip(jobs, results, strict=True):
        by_site[site.name].append(result)
    return [SiteResult(site, tuple(by_site[site.name])) for site in config.sites]


def _about_the_watcher(seen: Observation, host: Host) -> str | None:
    """Why a failed try may only mean that the watcher cannot see what visitors see."""
    if seen.error is not None:
        if seen.error.kind is ErrorKind.CONNECTION and seen.error.code == errno.ENETUNREACH:
            if seen.hosted:
                return "Helix found no route to the site's address"
            return (
                "the runner has no route to the site's address; GitHub's runners cannot reach "
                "a site that only has an IPv6 address"
            )
        return None
    if seen.status == 429 and find_cause(seen, host).basis is Basis.NONE:
        who = "Helix" if seen.hosted else "the watcher"
        return f"the site answered 429 (too many requests), which may only apply to {who}"
    if seen.hosted and seen.status in (401, 403) and find_cause(seen, host).basis is Basis.NONE:
        # In helix.yml the owner says which status is right. A stranger cannot be asked.
        return (
            f"the site answered {seen.status}, which means it wants a login or turns Helix away. "
            "Visitors may see a working page"
        )
    return None


def run_check(
    check: Check,
    host: Host,
    control: Control,
    *,
    had_incident: bool = False,
    ask: Probe = probe,
    sleep: Sleep = time.sleep,
    pauses: Sequence[float] | None = None,
) -> CheckResult:
    """Try a check until its state is certain.

    Normally one good answer is enough. While an incident is open it takes two in a row, so a
    site that works every other time does not close and reopen its incident all day.
    """
    pauses = RETRY_PAUSES[host] if pauses is None else pauses
    good_needed = 2 if had_incident else 1
    tries: list[Observation] = []
    trusted_failures: list[Observation] = []
    turned_away: str | None = None
    good_in_a_row = 0
    for number in range(len(pauses) + 1):
        if number:
            sleep(pauses[number - 1])
        seen = ask(check)
        tries.append(seen)
        if seen.ok:
            good_in_a_row += 1
            if good_in_a_row >= good_needed:
                note = None
                if trusted_failures:
                    note = f"failed at first ({trusted_failures[-1].problems[0]}), then passed"
                return CheckResult(check, Status.OK, tuple(tries), len(trusted_failures), note=note)
            continue
        good_in_a_row = 0
        if seen.error is not None and seen.error.kind in (
            ErrorKind.NOT_ALLOWED,
            ErrorKind.NOT_POSSIBLE,
        ):
            return CheckResult(
                check,
                Status.NOT_CHECKED,
                tuple(tries),
                note=seen.error.message,
                # A private address in helix.yml is for its owner to sort out.
                watcher_failed=not seen.hosted,
            )
        note = seen.unsure
        if challenge := bot_challenge(seen):
            who = "Helix" if seen.hosted else "the watcher"
            note = f"a firewall stopped {who}, so it cannot see the site ({challenge})"
        if note:
            return CheckResult(check, Status.NOT_CHECKED, tuple(tries), note=note)
        if reason := _about_the_watcher(seen, host):
            turned_away = reason
        elif (seen.got_response and seen.error is None) or control.network_works():
            trusted_failures.append(seen)

    # Good and bad tries can only be mixed here while an incident is open. That is not a repair.
    mixed = any(seen.ok for seen in tries)
    if len(trusted_failures) < (1 if mixed else FAILURES_NEEDED):
        return CheckResult(
            check,
            Status.NOT_CHECKED,
            tuple(tries),
            len(trusted_failures),
            note=turned_away
            or f"{'Helix' if tries[-1].hosted else 'the runner'}'s own network was not working, "
            "so this says nothing about the site",
            watcher_failed=turned_away is None,
        )
    return CheckResult(
        check,
        Status.FAILING,
        tuple(tries),
        len(trusted_failures),
        cause=find_cause(trusted_failures[-1], host),
        failure=trusted_failures[-1],
        note="passes on some tries and fails on others" if mixed else None,
    )
