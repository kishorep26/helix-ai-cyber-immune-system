"""The one function a public website needs: check an address that a stranger typed.

It decides nothing about who may ask or how often, and it stores nothing. Both are the caller's
work, and so is showing every text in the result as text: parts of it come from the checked site.
"""

from __future__ import annotations

import re
import string
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from typing import Literal, TypedDict
from urllib.parse import quote, urlsplit, urlunsplit

from helix_watcher.causes import Cause, CauseName, find_cause
from helix_watcher.check import CheckResult, Control, Status, run_check
from helix_watcher.config import DEFAULT_CONTROL_URLS, Check, Host, guess_host
from helix_watcher.guard import (
    HAS_LOGIN,
    MAX_URL_CHARS,
    NOT_AN_ADDRESS,
    OTHER_SCHEME,
    TOO_LONG,
    Hosted,
    NotAllowed,
    ascii_name,
)
from helix_watcher.probe import ErrorKind, Observation, Step, probe
from helix_watcher.redact import redact_url
from helix_watcher.report import plain

type Verdict = Literal["working", "broken", "could not check", "not allowed"]

MAX_EVIDENCE = 10
#: Nobody told Helix what to expect, so any answer that means success will do.
SUCCESS = tuple(range(200, 300))

_STEP_NAMES = {
    Step.DNS: "lookup",
    Step.CONNECT: "connect",
    Step.TLS: "tls",
    Step.RESPONSE: "wait",
    Step.BODY: "read",
}
_MAY_SLEEP = (
    "Check again in a minute. If the site answers then, it was asleep, as free hosts do with sites "
    "that nobody visits. If not, look in the app's logs for requests that hang."
)
_LOOK_YOURSELF = (
    "Open the site in your own browser to see what visitors see, and try Helix again later."
)
_TRY_HTTP = " Helix used https://. If the site only works with http://, type the address with it."


class WebCause(TypedDict):
    name: str
    #: "high", "medium" or "low", and the sentence that says why.
    confidence: str
    basis: str


class WebResult(TypedDict):
    """Only strings, numbers and null, so it can be sent as JSON."""

    verdict: Verdict
    #: One sentence without a full stop: the cause, or why there is none.
    summary: str
    cause: WebCause | None
    next_step: str | None
    #: Something worth adding, such as that a first try failed.
    note: str | None
    evidence: list[str]
    #: What was asked for and where redirects ended, with secrets hidden. Null when not allowed.
    address: str | None
    final_address: str | None
    status: int | None
    #: lookup, connect, tls, wait, read and total, for the try that decided the verdict.
    timings_ms: dict[str, float] | None
    #: The step of that try which could not be finished, by the same names. Null when all were.
    stopped_at: str | None
    tries: int
    failed_tries: int
    #: When that try started, in UTC.
    checked_at: str


def full_address(address: str, hosted: Hosted) -> str:
    """What `check_address` would open for this text, or NotAllowed. Sends nothing.

    For a caller that keeps an address to check it again. Secrets in it are not hidden.
    """
    url, _ = _read_address(address)
    hosted.vet_url(url)
    return url


def check_address(
    address: str,
    hosted: Hosted,
    *,
    had_incident: bool = False,
    patient: bool = False,
    sleep: Callable[[float], None] = time.sleep,
) -> WebResult:
    """Check an address that anyone may have typed. Never raises because of what was typed.

    Takes up to `hosted.seconds_in_total`, or `wake_seconds_in_total` for a free Render service.
    For a site that was broken before (`had_incident`) one good answer is not enough: it has to
    answer twice in a row to be called working.

    `patient` is for a site that kept silent in an earlier check and may only have been asleep. Its
    first try may take as long as that of a free Render service. Silence through all of it is not
    tried again.
    """
    try:
        url, assumed_https = _read_address(address)
        hosted.vet_url(url)
    except NotAllowed as exc:
        return _result("not allowed", str(exc))

    waiting = hosted
    if patient:
        waiting = replace(
            hosted,
            seconds_per_try=hosted.wake_seconds_per_try,
            seconds_in_total=hosted.wake_seconds_in_total,
        )
    end = time.monotonic() + waiting.total_seconds(url)
    first = True
    # Two control addresses are asked after a try without an answer. They need their time too.
    spare = len(DEFAULT_CONTROL_URLS) * hosted.seconds_per_control

    def ask(check: Check) -> Observation:
        nonlocal first
        rules, first = (waiting if first else hosted), False
        left = end - time.monotonic() - spare
        timeout = max(0.1, min(rules.try_seconds(url), left))
        seen = probe(replace(check, timeout=timeout), rules)
        if rules is not hosted and _is_silence(seen):
            raise _StillSilent(seen)
        return seen

    def ask_control(check: Check) -> Observation:
        left = min(hosted.seconds_per_control, end - time.monotonic())
        return probe(replace(check, timeout=max(0.1, left)), hosted)

    check = Check("site", url, hosted.try_seconds(url), expect_status=SUCCESS)
    control = Control(DEFAULT_CONTROL_URLS, ask_control)
    try:
        result = run_check(
            check,
            guess_host(url),
            control,
            ask=ask,
            sleep=sleep,
            had_incident=had_incident,
            pauses=(hosted.retry_pause,),
        )
    except _StillSilent as silence:
        result = _after_a_long_wait(check, silence.seen, control)
    except Exception as exc:  # a fault in Helix must not look like one of the site
        return _result(
            "could not check",
            "Helix itself failed on this check, which says nothing about the site",
            note=f"internal error: {type(exc).__name__}",
            address=redact_url(url),
        )
    found = _from_check(result, hosted, assumed_https)
    started = result.tries[0]
    if patient and found["verdict"] == "working" and started.seconds > hosted.seconds_per_try:
        found["note"] = (
            f"the site was slow to start: it answered after {round(started.seconds)} seconds"
        )
    return found


class _StillSilent(Exception):
    def __init__(self, seen: Observation) -> None:
        super().__init__()
        self.seen = seen


def _after_a_long_wait(check: Check, seen: Observation, control: Control) -> CheckResult:
    if not control.network_works():
        note = "Helix's own network was not working, so this says nothing about the site"
        return CheckResult(check, Status.NOT_CHECKED, (seen,), note=note, watcher_failed=True)
    return CheckResult(
        check,
        Status.FAILING,
        (seen,),
        1,
        cause=find_cause(seen, guess_host(check.url)),
        failure=seen,
        note=f"Helix waited {round(seen.seconds)} seconds",
    )


def _read_address(typed: str) -> tuple[str, bool]:
    """Turn what people type into an address, and say whether https:// had to be added."""
    text = typed.strip()
    if len(text) > MAX_URL_CHARS:
        raise NotAllowed(TOO_LONG)
    if not text.isprintable() or " " in text:
        raise NotAllowed(NOT_AN_ADDRESS)
    assumed = not re.match(r"[a-z][a-z0-9+.-]*://", text, re.I)
    if assumed:
        # "shop.example:443" has a port after the colon; "mailto:" and "javascript:" have not.
        if re.match(r"[a-z][a-z0-9+.-]*:(?![0-9])", text, re.I):
            raise NotAllowed(HAS_LOGIN if "@" in text else OTHER_SCHEME)
        text = "https://" + text.removeprefix("//")
    try:
        parts = urlsplit(text)
        netloc = ascii_name(parts.netloc)
    except ValueError:  # includes the errors of the encoding
        raise NotAllowed(NOT_AN_ADDRESS) from None
    path, query = (quote(part, safe=string.punctuation) for part in (parts.path, parts.query))
    return urlunsplit((parts.scheme, netloc.lower(), path or "/", query, "")), assumed


def _from_check(result: CheckResult, hosted: Hosted, assumed_https: bool) -> WebResult:
    seen = result.failure or result.last
    if seen is None:  # run_check always tries at least once
        raise AssertionError
    if seen.error is not None and seen.error.kind is ErrorKind.NOT_ALLOWED:
        # No address, time or evidence: they could say where a redirect or a name led.
        return _result("not allowed", seen.error.message, tries=len(result.tries))

    cause = result.cause
    note = result.note
    summary = f"The site answered with status {seen.status}"
    next_step = None
    verdict: Verdict = "working"
    if result.status is Status.NOT_CHECKED:
        verdict, summary, note = "could not check", note or "", None
        next_step = _LOOK_YOURSELF
    elif cause is not None:
        verdict, summary, next_step = "broken", cause.summary, cause.next_step
        # The engine has a note of its own when only one of the two tries failed.
        note = note or f"failed twice, {hosted.retry_pause:g} seconds apart"
        if assumed_https and cause.name in (
            CauseName.CONNECTION_FAILED,
            CauseName.CERTIFICATE,
            CauseName.TIMEOUT,
        ):
            next_step += _TRY_HTTP
    if verdict == "broken" and _may_be_asleep(result):
        # A name of one's own can lead to a sleeping service too, and nothing outside shows it.
        verdict, cause, next_step = "could not check", None, _MAY_SLEEP
        twice = " twice" if len(result.tries) > 1 else ""
        summary = f"the site took the request{twice} but did not answer in time"
    timings = {
        name: round(seen.timings.get(step, 0) * 1000, 1) for step, name in _STEP_NAMES.items()
    }
    timings["total"] = round(seen.seconds * 1000, 1)
    return _result(
        verdict,
        summary,
        cause=cause,
        next_step=next_step,
        note=note,
        evidence=_evidence(seen, result.cause),
        address=seen.url,
        final_address=seen.final_url if seen.got_response else None,
        status=seen.status,
        timings_ms=timings,
        stopped_at=_stopped_at(seen),
        tries=len(result.tries),
        failed_tries=result.failed_tries,
        checked_at=seen.started_at,
    )


def kept_silent(result: WebResult) -> bool:
    """Whether the verdict is "could not check" because the site took the request and then never
    answered. One check cannot tell a sleeping site from a broken one. A caller that checks again
    and again can."""
    return (
        result["verdict"] == "could not check"
        # Silence in every try, and not because of Helix's own network.
        and 0 < result["failed_tries"] == result["tries"]
        and result["stopped_at"] == _STEP_NAMES[Step.RESPONSE]
    )


def _may_be_asleep(result: CheckResult) -> bool:
    """Whether a site only kept silent, and had less time than a sleeping one needs."""
    return guess_host(result.check.url) is not Host.RENDER and all(
        _is_silence(seen) for seen in result.tries
    )


def _is_silence(seen: Observation) -> bool:
    return seen.error is not None and (seen.error.kind, seen.error.step) == (
        ErrorKind.TIMEOUT,
        Step.RESPONSE,
    )


def _stopped_at(seen: Observation) -> str | None:
    if seen.error is None or seen.error.kind in (ErrorKind.NOT_ALLOWED, ErrorKind.REDIRECT):
        return None
    if seen.error.kind is ErrorKind.NOT_POSSIBLE and seen.got_response:  # too many redirects
        return None
    return _STEP_NAMES[seen.error.step]


def _evidence(seen: Observation, cause: Cause | None) -> list[str]:
    lines = list(cause.evidence) if cause else []
    if seen.status is not None and not any(f"status {seen.status}" in line for line in lines):
        lines.append(f"status {seen.status}")
    if seen.tls_version:
        issuer = plain(seen.certificate_issuer or "an unnamed authority", 80)
        line = f"{seen.tls_version}, certificate from {issuer}"
        if seen.certificate_expires:
            line += f", valid until {seen.certificate_expires:%Y-%m-%d}"
        lines.append(line)
    return lines


def _result(
    verdict: Verdict,
    summary: str,
    *,
    cause: Cause | None = None,
    next_step: str | None = None,
    note: str | None = None,
    evidence: list[str] | None = None,
    address: str | None = None,
    final_address: str | None = None,
    status: int | None = None,
    timings_ms: dict[str, float] | None = None,
    stopped_at: str | None = None,
    tries: int = 0,
    failed_tries: int = 0,
    checked_at: datetime | None = None,
) -> WebResult:
    summary = plain(summary)
    return {
        "verdict": verdict,
        "summary": summary[:1].upper() + summary[1:],
        "cause": {
            "name": cause.name.value,
            "confidence": cause.confidence.value,
            "basis": cause.basis.value,
        }
        if cause
        else None,
        "next_step": next_step,
        "note": plain(note) if note else None,
        "evidence": [plain(line) for line in (evidence or [])[:MAX_EVIDENCE]],
        "address": address,
        "final_address": final_address,
        "status": status,
        "timings_ms": timings_ms,
        "stopped_at": stopped_at,
        "tries": tries,
        "failed_tries": failed_tries,
        "checked_at": (checked_at or datetime.now(UTC)).isoformat(timespec="seconds"),
    }
