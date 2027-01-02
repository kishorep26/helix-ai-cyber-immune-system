"""Decide why a check failed, using fixed rules and only what is visible from outside.

Each rule looks at one failed request and either names a cause, with the evidence it used, or
returns None. `find_cause` asks them in order and takes the first answer. When none fits, the
answer is "unknown" together with the facts: from outside, a broken database and a typo in the
code can be the same plain 500, and guessing between them would be a false claim.
"""

from __future__ import annotations

import json
import re
import socket
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from enum import StrEnum
from urllib.parse import urlsplit

from helix_watcher.config import Host
from helix_watcher.probe import ErrorKind, Observation, Step


class CauseName(StrEnum):
    HOST_PAUSED = "host_paused"
    QUOTA_EXHAUSTED = "quota_exhausted"
    SERVICE_SUSPENDED = "service_suspended"
    SERVICE_SLEEPING = "service_sleeping"
    HOST_ERROR = "host_error"
    CERTIFICATE = "certificate"
    DNS = "dns"
    DATABASE_DOWN = "database_down"
    DEPENDENCY_DOWN = "dependency_down"
    CONNECTION_FAILED = "connection_failed"
    TIMEOUT = "timeout"
    UNKNOWN = "unknown"


class Confidence(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class Basis(StrEnum):
    """How we know what a signal means. This alone sets the confidence of a rule."""

    SEEN = "this exact signal was seen on a real host while building the rule"
    STATED = "the app's own health check says so"
    DOCUMENTED = "the host documents this signal; it was not seen live while building the rule"
    REPORTED = "only other users have reported this signal; the host does not document it"
    NONE = "no rule matched"


_CONFIDENCE = {
    Basis.SEEN: Confidence.HIGH,
    Basis.STATED: Confidence.HIGH,
    Basis.DOCUMENTED: Confidence.MEDIUM,
    Basis.REPORTED: Confidence.LOW,
    Basis.NONE: Confidence.LOW,
}


@dataclass(frozen=True)
class Cause:
    name: CauseName
    summary: str
    basis: Basis
    evidence: tuple[str, ...]
    #: A fixed sentence on what to look at next. Never built from the response.
    next_step: str

    @property
    def confidence(self) -> Confidence:
        return _CONFIDENCE[self.basis]


type Rule = Callable[[Observation, Host], Cause | None]


def bot_challenge(seen: Observation) -> str | None:
    """Evidence that a firewall stopped the watcher itself, which says nothing about visitors.

    Cloudflare documents its header and its block page. Vercel's header is only reported by users.
    """
    for header in ("cf-mitigated", "x-vercel-mitigated"):
        if (action := seen.headers.get(header)) in ("challenge", "deny"):
            return f"response header {header}: {action}"
    if seen.headers.get("server", "").lower() == "cloudflare" and seen.status in (403, 429):
        if "Sorry, you have been blocked" in seen.body:
            return "block page from Cloudflare"
        if match := re.match(r"\s*error code: 10\d\d\b", seen.body):
            return f"block page from Cloudflare: {match.group().strip()}"
    return None


# --- Failures before any response ------------------------------------------------------------


def dns(seen: Observation, host: Host) -> Cause | None:
    if seen.error is None or seen.error.kind is not ErrorKind.DNS:
        return None
    if seen.error.code == socket.EAI_AGAIN:
        return Cause(
            CauseName.DNS,
            "The name servers for this address did not answer",
            Basis.DOCUMENTED,
            (seen.error.message,),
            "Check the status page of your DNS provider.",
        )
    # The two codes for "no such name" and "a name without addresses". EAI_NODATA is not
    # defined on every system.
    no_name = socket.EAI_NONAME
    clear = seen.error.code in (no_name, getattr(socket, "EAI_NODATA", no_name))
    return Cause(
        CauseName.DNS,
        "The site's name does not lead to any server",
        Basis.SEEN if clear else Basis.DOCUMENTED,
        (seen.error.message,),
        "Check that the domain has not expired and that its DNS records still exist.",
    )


#: OpenSSL verify codes, each seen on a public test site.
_CERTIFICATE_PROBLEMS = {
    10: ("The certificate has expired", "Renew the certificate, or check why renewal stopped."),
    18: ("The certificate is self-signed", "Install a certificate from a public authority."),
    19: ("The certificate comes from an untrusted authority", "Install a public certificate."),
    62: (
        "The certificate belongs to a different name",
        "Add this domain at your host so that it issues a certificate for it.",
    ),
}


def certificate(seen: Observation, host: Host) -> Cause | None:
    if seen.error is None or seen.error.kind is not ErrorKind.CERTIFICATE:
        return None
    known = _CERTIFICATE_PROBLEMS.get(seen.error.code or 0)
    summary, next_step = known or (
        "The certificate is not accepted",
        "Open the site in a browser and look at the certificate details.",
    )
    return Cause(
        CauseName.CERTIFICATE,
        summary,
        Basis.SEEN if known else Basis.DOCUMENTED,
        (seen.error.message,),
        next_step,
    )


def timeout(seen: Observation, host: Host) -> Cause | None:
    if seen.error is None or seen.error.kind is not ErrorKind.TIMEOUT:
        return None
    if seen.error.step in (Step.DNS, Step.CONNECT, Step.TLS):
        summary = "The server could not be reached in time"
        next_step = "Check the status page of your host."
    else:
        summary = "The server accepted the request but did not finish answering in time"
        next_step = "Look in the app's logs for requests that hang, often on a slow dependency."
    if host is Host.RENDER:
        next_step += " A free Render service that was asleep normally wakes within this time."
    elif seen.hosted:
        next_step += " If the site sleeps while nobody visits it, check again in a minute."
    return Cause(CauseName.TIMEOUT, summary, Basis.SEEN, seen.problems, next_step)


def connection_failed(seen: Observation, host: Host) -> Cause | None:
    if seen.error is None or seen.error.kind not in (ErrorKind.CONNECTION, ErrorKind.TLS):
        return None
    if seen.error.kind is ErrorKind.TLS:
        return Cause(
            CauseName.CONNECTION_FAILED,
            "The server can be reached, but no secure connection could be set up",
            Basis.SEEN,
            seen.problems,
            "Check at your host that this domain has a certificate and uses TLS 1.2 or newer.",
        )
    return Cause(
        CauseName.CONNECTION_FAILED,
        "The server refused or dropped the connection",
        Basis.SEEN,
        seen.problems,
        "Check that the app is running and listening, and the status page of your host.",
    )


# --- Signals from the host -------------------------------------------------------------------


@dataclass(frozen=True)
class _VercelError:
    cause: CauseName
    summary: str
    next_step: str
    basis: Basis = Basis.DOCUMENTED


_RUNTIME_LOGS = "Open the project's Runtime Logs on Vercel. Free plans keep them for one hour."

#: https://vercel.com/docs/errors, read 2026-12-31.
_VERCEL_ERRORS = {
    "DEPLOYMENT_PAUSED": _VercelError(
        CauseName.HOST_PAUSED,
        "Vercel has paused this project",
        "Open the project on Vercel, read why it was paused, then resume it there.",
    ),
    "DEPLOYMENT_DISABLED": _VercelError(
        CauseName.HOST_PAUSED,
        "Vercel has disabled this deployment, which it links to billing or usage limits",
        "Check Usage and Billing on Vercel.",
    ),
    "DEPLOYMENT_BLOCKED": _VercelError(
        CauseName.HOST_PAUSED,
        "Vercel has blocked this deployment",
        "Check your email and the project page on Vercel for the reason.",
    ),
    "DEPLOYMENT_DELETED": _VercelError(
        CauseName.HOST_ERROR,
        "The deployment behind this address was deleted",
        "Deploy the project again on Vercel.",
    ),
    "DEPLOYMENT_NOT_FOUND": _VercelError(
        CauseName.HOST_ERROR,
        "Vercel has no deployment for this address",
        "Check the domain settings and whether the project was renamed or removed.",
        Basis.SEEN,
    ),
    "NOT_FOUND": _VercelError(
        CauseName.HOST_ERROR,
        "The site is deployed on Vercel, but this page is not part of it",
        "Check the address in helix.yml, then whether the last deployment dropped this page.",
        Basis.SEEN,
    ),
    "FUNCTION_THROTTLED": _VercelError(
        CauseName.QUOTA_EXHAUSTED,
        "Vercel is limiting how many functions this project may run at once",
        "Check Usage on Vercel, and whether requests are piling up on a slow dependency.",
    ),
    "FUNCTION_INVOCATION_FAILED": _VercelError(
        CauseName.HOST_ERROR, "The app's function crashed on Vercel", _RUNTIME_LOGS
    ),
    "EDGE_FUNCTION_INVOCATION_FAILED": _VercelError(
        CauseName.HOST_ERROR, "The app's edge function crashed on Vercel", _RUNTIME_LOGS
    ),
    "MIDDLEWARE_INVOCATION_FAILED": _VercelError(
        CauseName.HOST_ERROR, "The app's middleware crashed on Vercel", _RUNTIME_LOGS
    ),
    "FUNCTION_INVOCATION_TIMEOUT": _VercelError(
        CauseName.HOST_ERROR, "The app's function ran past Vercel's time limit", _RUNTIME_LOGS
    ),
    "EDGE_FUNCTION_INVOCATION_TIMEOUT": _VercelError(
        CauseName.HOST_ERROR, "The app's edge function ran past Vercel's time limit", _RUNTIME_LOGS
    ),
    "MIDDLEWARE_INVOCATION_TIMEOUT": _VercelError(
        CauseName.HOST_ERROR, "The app's middleware ran past Vercel's time limit", _RUNTIME_LOGS
    ),
    "NO_RESPONSE_FROM_FUNCTION": _VercelError(
        CauseName.HOST_ERROR, "The app's function ended without answering", _RUNTIME_LOGS
    ),
}


def _vercel_error(seen: Observation) -> tuple[str, str] | None:
    """The Vercel error code of a response and where it was written."""
    if (code := seen.headers.get("x-vercel-error")) is not None:
        return code, f"response header x-vercel-error: {code}"
    if seen.headers.get("server", "").lower() != "vercel" or (seen.status or 0) < 400:
        return None
    # Vercel's plain-text error page has the code on a line of its own. Anything looser would
    # take an app that merely mentions a code for a host error.
    if not seen.headers.get("content-type", "").startswith("text/plain"):
        return None
    for line in seen.body[:2000].splitlines():
        if line.strip() in _VERCEL_ERRORS:
            return line.strip(), f"error page from Vercel: {line.strip()}"
    return None


def _vercel_rule(seen: Observation, wanted: CauseName) -> Cause | None:
    found = _vercel_error(seen)
    if found is None:
        return None
    code, evidence = found
    known = _VERCEL_ERRORS.get(code)
    if known is None:
        known = _VercelError(
            CauseName.HOST_ERROR,
            "Vercel answered with an error of its own instead of the app",
            "Look the code up at https://vercel.com/docs/errors.",
        )
    if known.cause is not wanted:
        return None
    return Cause(
        known.cause,
        known.summary,
        known.basis,
        (evidence, f"status {seen.status}"),
        known.next_step.replace("in helix.yml", "for typing mistakes")
        if seen.hosted
        else known.next_step,
    )


def _supabase_status(seen: Observation) -> int | None:
    host = urlsplit(seen.final_url).hostname or ""
    return seen.status if host.endswith(".supabase.co") else None


def host_paused(seen: Observation, host: Host) -> Cause | None:
    if _supabase_status(seen) == 540:
        return Cause(
            CauseName.HOST_PAUSED,
            "Supabase has paused this project",
            Basis.DOCUMENTED,
            ("status 540 from Supabase",),
            "Restore the project in the Supabase dashboard.",
        )
    return _vercel_rule(seen, CauseName.HOST_PAUSED)


#: Neon's wording as quoted by users:
#: https://community.vercel.com/t/pro-plan-exceeding-quota-and-isnt-allowing-overages/7875
_NEON_QUOTA_TEXT = re.compile(r"exceeded the compute time quota", re.I)


def _may_quote_errors(seen: Observation) -> bool:
    """Whether an error text in the body can be the app's own, and not a page about the topic."""
    is_json = "json" in seen.headers.get("content-type", "")
    return (seen.status or 0) >= 500 or is_json


def quota_exhausted(seen: Observation, host: Host) -> Cause | None:
    if _supabase_status(seen) == 402 and "exceeded_" in seen.body:
        return Cause(
            CauseName.QUOTA_EXHAUSTED,
            "The Supabase project is over its quota",
            Basis.DOCUMENTED,
            ("status 402 with an 'exceeded_' code from Supabase",),
            "Check Usage in the Supabase dashboard.",
        )
    if _may_quote_errors(seen) and (match := _NEON_QUOTA_TEXT.search(seen.body)):
        return Cause(
            CauseName.QUOTA_EXHAUSTED,
            "The app says its database has used up its compute time",
            Basis.REPORTED,
            (f'the response contains "{match.group()}"',),
            "Check Usage in the Neon console. The allowance returns at the next billing period.",
        )
    return _vercel_rule(seen, CauseName.QUOTA_EXHAUSTED)


def service_suspended(seen: Observation, host: Host) -> Cause | None:
    routing = seen.headers.get("x-render-routing", "")
    if not routing.startswith("suspend"):
        return None
    return Cause(
        CauseName.SERVICE_SUSPENDED,
        "Render has suspended this service",
        Basis.REPORTED,
        (f"response header x-render-routing: {routing}", f"status {seen.status}"),
        "Open the service on Render. It shows whether you, billing or a crash loop suspended it.",
    )


def service_sleeping(seen: Observation, host: Host) -> Cause | None:
    routing = seen.headers.get("x-render-routing", "")
    if "hibernate" not in routing:
        return None
    return Cause(
        CauseName.SERVICE_SLEEPING,
        "The free Render service was asleep and did not wake up in time",
        Basis.REPORTED,
        (f"response header x-render-routing: {routing}", f"status {seen.status}"),
        "Open the site once by hand. If it stays down, read the service's logs on Render.",
    )


def host_error(seen: Observation, host: Host) -> Cause | None:
    if seen.headers.get("x-render-routing") == "no-server":
        return Cause(
            CauseName.HOST_ERROR,
            "Render has no service at this address",
            Basis.SEEN,
            ("response header x-render-routing: no-server", f"status {seen.status}"),
            "Check whether the service was renamed or deleted on Render.",
        )
    return _vercel_rule(seen, CauseName.HOST_ERROR)


# --- Signals from the app's own health check -------------------------------------------------

_DATABASE_NAMES = frozenset(
    {"database", "db", "postgres", "postgresql", "mysql", "mariadb", "mongo", "mongodb", "sqlite"}
)
_OTHER_NAMES = frozenset(
    {"cache", "redis", "storage", "queue", "search", "broker", "s3", "elasticsearch"}
)
_CONTAINERS = frozenset({"checks", "components", "dependencies", "services", "details"})
#: These words describe the response itself and never name a part.
_STATE_NAMES = frozenset({"status", "state", "ok", "healthy", "connected", "error", "message"})
_DOWN_WORDS = frozenset(
    {
        "down", "unreachable", "disconnected", "unavailable", "unhealthy", "error", "failed",
        "failing", "fail", "not connected", "not_connected", "offline", "timeout",
    }
)  # fmt: skip


def _is_down(value: object) -> bool:
    if value is False:
        return True
    if isinstance(value, str):
        return value.strip().lower() in _DOWN_WORDS
    if isinstance(value, dict):
        states = [value[k] for k in ("status", "state", "ok", "healthy", "connected") if k in value]
        return any(_is_down(state) for state in states if not isinstance(state, dict))
    return False


def _parts_down(seen: Observation) -> Iterator[tuple[str, str]]:
    """Name and quoted evidence of every part that a JSON health response calls down."""
    try:
        data = json.loads(seen.body)
    except (ValueError, RecursionError):
        return
    if not isinstance(data, dict):
        return
    groups = [("", data, False)]
    groups += [(f"{k}.", v, True) for k, v in data.items() if k in _CONTAINERS and type(v) is dict]
    for prefix, group, listed in groups:
        for key, value in group.items():
            # Inside "checks" every entry is a part. At the top level only well-known names are,
            # or {"error": false} would read as a part called "error" being down.
            name = str(key).lower()
            if name in _STATE_NAMES:
                continue
            known = name in _DATABASE_NAMES | _OTHER_NAMES
            if prefix == "details." and not known and not isinstance(value, dict):
                continue  # many error messages have "details" that are not parts
            if not listed and value is False and name in ("cache", "search"):
                continue  # more often an option that is off
            if (listed or known) and _is_down(value):
                quoted = json.dumps(value, ensure_ascii=False)[:120]
                yield str(key).lower(), f'the health response says "{prefix}{key}": {quoted}'


def database_down(seen: Observation, host: Host) -> Cause | None:
    if _may_quote_errors(seen) and "Couldn't connect to compute node" in seen.body:
        return Cause(
            CauseName.DATABASE_DOWN,
            "The app could not reach its Neon database",
            Basis.DOCUMENTED,
            ('the response contains "Couldn\'t connect to compute node"',),
            "Open the project in the Neon console and check that its compute can start.",
        )
    evidence = tuple(text for name, text in _parts_down(seen) if name in _DATABASE_NAMES)
    if not evidence:
        return None
    return Cause(
        CauseName.DATABASE_DOWN,
        "The app reports that it cannot use its database",
        Basis.STATED,
        evidence,
        "Check that the database is running, within its quota, and that its address is current.",
    )


def dependency_down(seen: Observation, host: Host) -> Cause | None:
    evidence = tuple(text for name, text in _parts_down(seen) if name not in _DATABASE_NAMES)
    if not evidence:
        return None
    return Cause(
        CauseName.DEPENDENCY_DOWN,
        "The app reports that something it depends on is not working",
        Basis.STATED,
        evidence,
        "Check the part named in the evidence.",
    )


def unknown(seen: Observation) -> Cause:
    next_step = "Read the app's logs for the time of the failure, and check what was deployed last."
    if seen.hosted and seen.error is not None and seen.error.kind is ErrorKind.REDIRECT:
        summary = "The site redirects in a circle, so its page never opens"
        next_step = "Check the redirect rules of the app, its host and any proxy in front of them."
    elif seen.error is not None:
        summary = "The response could not be used, and nothing in it says why"
    elif (seen.status or 0) >= 500:
        summary = f"The app answered with an error ({seen.status}) that does not say why"
    elif seen.hosted:
        summary = f"The site answered with status {seen.status} instead of its page"
        next_step = "Check the address for typing mistakes, then what was deployed last."
    else:
        summary = "The site answered, but not with what helix.yml expects"
    return Cause(
        CauseName.UNKNOWN,
        summary,
        Basis.NONE,
        seen.problems,
        next_step,
    )


#: Order matters: a paused host explains everything after it, and what the host says about
#: itself is firmer than what can be read into the app's response.
RULES: tuple[Rule, ...] = (
    dns,
    certificate,
    timeout,
    connection_failed,
    host_paused,
    quota_exhausted,
    service_suspended,
    service_sleeping,
    host_error,
    database_down,
    dependency_down,
)


def find_cause(seen: Observation, host: Host) -> Cause:
    for rule in RULES:
        if (cause := rule(seen, host)) is not None:
            return cause
    return unknown(seen)
