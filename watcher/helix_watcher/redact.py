"""Remove secrets and personal data from text before it is kept or posted.

An incident can land in a public issue, so this errs towards removing too much. It is a net, not
a guarantee: a secret in an unknown format under an unremarkable name can still slip through,
which is why only a short excerpt of a response is ever posted.

Strangers choose the text, and nothing can interrupt a pattern at work, so no pattern may have two
ways to match the same characters: the tries multiply.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from urllib.parse import urlsplit, urlunsplit

HIDDEN = "[hidden]"
MAX_ADDRESS_CHARS = 2000
#: How much of any other header is searched for secrets, and how much is kept. What is searched is
#: longer, so that a secret at the cut is still recognised.
MAX_HEADER_CHARS = 600
MAX_KEPT_HEADER_CHARS = 300

#: Response headers worth keeping. Everything else is dropped, cookies above all.
KEPT_HEADERS = frozenset(
    {
        "age", "cf-cache-status", "cf-mitigated", "cf-ray", "content-type", "date", "location",
        "retry-after", "server", "x-render-origin-server", "x-render-routing",
        "x-vercel-cache", "x-vercel-error", "x-vercel-id", "x-vercel-mitigated",
    }
)  # fmt: skip

_SECRET_NAME = (
    r"[\w.-]{0,40}(?:passw(?:or)?d|passwd|passphrase|pwd|secret|token|api[_-]?key|access[_-]?key"
    r"|private[_-]?key|authorization|cookie|session|credential|signature|jwt|dsn)[\w.-]{0,40}"
)
#: A quoted value (also when the closing quote was cut off) or a bare word.
_VALUE = r"""(?:\\?"(?:[^"\\]|\\.)*(?:"|\Z)|'(?:[^'\\]|\\.)*(?:'|\Z)|[^\s&;,"'<>{}\[\]]+)"""

_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # Private key blocks, also when the end is cut off.
    (
        re.compile(
            r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S
        ),
        HIDDEN,
    ),
    # Whole header lines.
    (
        re.compile(r"(?im)\b((?:set-)?cookie|(?:proxy-)?authorization)\s*:[^\r\n]*"),
        rf"\1: {HIDDEN}",
    ),
    # Database and queue addresses: the host name inside is private too.
    (
        re.compile(
            r"(?i)\b(postgres(?:ql)?|mysql|mariadb|mongodb|rediss?|amqps?)((?:\+\w+)?)://[^\s\"'<>]+"
        ),
        rf"\1\2://{HIDDEN}",
    ),
    # Any other address with a password in it.
    (re.compile(r"\b([a-zA-Z][a-zA-Z0-9+.-]{0,20}://)[^\s/@\"'<>]{1,300}@"), rf"\1{HIDDEN}@"),
    # Addresses whose path is the secret.
    (re.compile(r"(hooks\.slack\.com/(?:services|workflows)/)[^\s\"'<>]+"), rf"\1{HIDDEN}"),
    (re.compile(r"(?<!\d)\d{6,12}:[\w-]{30,}"), HIDDEN),
    # Values in the query of an address, under names too short for the list below.
    (re.compile(r"(?i)([?&](?:key|sig|code|auth|pass)=)[^\s&\"'<>]+"), rf"\1{HIDDEN}"),
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9+/._~=-]{8,}"), rf"\1 {HIDDEN}"),
    # Tokens with a recognisable shape.
    (re.compile(r"(?<![\w-])eyJ[\w-]{5,}\.[\w-]{5,}(?:\.[\w-]*)?"), HIDDEN),
    (
        re.compile(
            r"\b(?:gh[pousr]_|github_pat_|glpat-|sk-|sk_|pk_|rk_|gsk_|hf_|npg_|napi_|rnd_|vc[a-z]_"
            r"|whsec_|sbp_|xox[a-z]-|AKIA|ASIA|AIza)[\w-]{8,}"
        ),
        HIDDEN,
    ),
    # "name": "value", 'name': 'value', name=value and name: value, for names that sound secret.
    (re.compile(rf"(?i)(\\?\"{_SECRET_NAME}\\?\"\s*(?::|=>)\s*){_VALUE}"), rf'\1"{HIDDEN}"'),
    (re.compile(rf"(?i)('{_SECRET_NAME}'\s*(?::|=>)\s*){_VALUE}"), rf"\1'{HIDDEN}'"),
    (re.compile(rf"(?i)\b({_SECRET_NAME}\s*[:=]\s*){_VALUE}"), rf"\1{HIDDEN}"),
    # <password>value</password>, and the tables that debug pages show settings in.
    (
        re.compile(
            rf"(?i)(\b{_SECRET_NAME}(?:>|(?:\s*</?\w[^<>]{{0,200}}>){{1,6}})\s*)"
            r"[^\s<>][^<>]*"
        ),
        rf"\1{HIDDEN}",
    ),
    (re.compile(r"\b[\w.+-]{1,64}@[\w-]{1,63}(?:\.[\w-]{1,63})+\b"), "[email]"),
    # Long random-looking runs, for keys of a shape nobody listed.
    (re.compile(r"\b(?=[\w=-]{0,200}\d)(?=[\w=-]{0,200}[A-Za-z])[\w=-]{40,}"), HIDDEN),
)  # fmt: skip


def redact(text: str) -> str:
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def redact_url(url: str) -> str:
    """Keep the address readable but hide every query value, whatever its name."""
    try:
        parts = urlsplit(url)
        netloc = parts.netloc.rpartition("@")[2]
    except ValueError:
        return HIDDEN
    pairs = [pair.partition("=") for pair in parts.query.split("&") if pair]
    # A part without "=" may itself be the value.
    query = "&".join(f"{name}={HIDDEN}" if equals else HIDDEN for name, equals, _ in pairs)
    return redact(urlunsplit((parts.scheme, netloc, parts.path, query, "")))


def keep_headers(headers: Mapping[str, str]) -> dict[str, str]:
    kept = {}
    for name, value in headers.items():
        lower = name.lower()
        if lower in KEPT_HEADERS:
            # Cut first as well: a header can hold 64 KB, and searching that for secrets is slow.
            if lower == "location":
                kept[lower] = redact_url(value[:MAX_ADDRESS_CHARS])
            else:
                kept[lower] = redact(value[:MAX_HEADER_CHARS])[:MAX_KEPT_HEADER_CHARS]
    return kept
