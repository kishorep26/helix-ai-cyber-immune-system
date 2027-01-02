"""A visitor of the website has no helix.yml, no runner and no watcher, so none is mentioned."""

from __future__ import annotations

import errno
import re
from dataclasses import replace
from pathlib import Path

import pytest

from helix_watcher.causes import Basis, find_cause
from helix_watcher.check import CheckResult, Status, run_check
from helix_watcher.config import Check, Host
from helix_watcher.probe import ErrorKind, Observation, ProbeError, Step
from tests.conftest import (
    DNS_ERROR,
    FIXTURES,
    GOOD,
    TIMEOUT,
    Pauses,
    Script,
    network,
    no_response,
    response,
)

NOT_FOR_VISITORS = re.compile(r"helix\.yml|runner|watcher|github|allow_private|this run", re.I)
CHECK = Check("home", "https://a.example/", 10)


def errors() -> list[Observation]:
    found = [no_response(DNS_ERROR), no_response(TIMEOUT)]
    for kind, code in (
        (ErrorKind.CONNECTION, errno.ECONNREFUSED),
        (ErrorKind.CONNECTION, errno.ENETUNREACH),
        (ErrorKind.TLS, None),
        (ErrorKind.CERTIFICATE, 10),
        (ErrorKind.CERTIFICATE, 99),
        (ErrorKind.REDIRECT, None),
        (ErrorKind.BAD_RESPONSE, None),
        (ErrorKind.NOT_ALLOWED, None),
        (ErrorKind.NOT_POSSIBLE, None),
    ):
        found.append(no_response(ProbeError(kind, Step.CONNECT, "a reason", code)))
    return found


def answers() -> list[Observation]:
    bad = response("plain_503")
    return [
        *(response(path.stem) for path in Path(FIXTURES).glob("*.json")),
        *(replace(bad, status=s, mismatches=(f"status {s}",)) for s in (401, 403, 404, 429, 500)),
        replace(bad, headers={"cf-mitigated": "challenge"}),
        *errors(),
    ]


def run(seen: Observation, works: bool = True) -> CheckResult:
    ask = Script({"home": [seen]})
    return run_check(CHECK, Host.RENDER, network(works), ask=ask, sleep=Pauses())


@pytest.mark.parametrize("works", [True, False])
def test_the_website_never_mentions_what_a_visitor_does_not_have(works: bool) -> None:
    for seen in answers():
        result = run(replace(seen, hosted=True), works)
        words = [result.note or ""]
        if result.cause is not None:
            words += [result.cause.summary, result.cause.next_step, *result.cause.evidence]
        for text in words:
            assert not NOT_FOR_VISITORS.search(text), text


def test_people_with_a_settings_file_still_read_about_it() -> None:
    assert "helix.yml" in find_cause(response("vercel_page_missing"), Host.VERCEL).next_step
    missing = replace(GOOD, status=404, mismatches=("status 404, expected 200",))
    assert "helix.yml" in find_cause(missing, Host.GENERIC).summary


@pytest.mark.parametrize("status", [401, 403])
def test_the_website_does_not_call_a_closed_door_broken(status: int) -> None:
    """A login page or a wall against robots looks the same from outside."""
    seen = replace(response("plain_503"), status=status, headers={}, body="")
    assert run(seen).status is Status.FAILING  # the owner said what to expect
    result = run(replace(seen, hosted=True))
    assert result.status is Status.NOT_CHECKED
    assert str(status) in (result.note or "")
    # A host that says itself why it answers like this is believed.
    blocked = replace(seen, hosted=True, headers={"x-vercel-error": "DEPLOYMENT_DISABLED"})
    result = run(blocked)
    assert result.status is Status.FAILING
    assert result.cause is not None
    assert result.cause.basis is not Basis.NONE


def test_what_helix_cannot_do_is_not_an_outage() -> None:
    error = ProbeError(ErrorKind.NOT_POSSIBLE, Step.DNS, "Helix cannot reach IPv6-only sites")
    result = run(replace(no_response(error), hosted=True))
    assert (result.status, len(result.tries)) == (Status.NOT_CHECKED, 1)
    assert result.note == "Helix cannot reach IPv6-only sites"
    assert not result.watcher_failed
