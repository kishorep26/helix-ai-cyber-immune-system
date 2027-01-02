"""Whether the robots.txt of a site has a rule that keeps Helix from watching a page.

Only a group that names helix-watcher counts. Helix is not a crawler: it opens the one page that
somebody asked for, so rules for all robots (`User-agent: *`) are not about it. The rest follows
https://www.rfc-editor.org/rfc/rfc9309
"""

from __future__ import annotations

import re
import string
from dataclasses import replace
from urllib.parse import quote, urlsplit

from helix.engine import Check, Hosted, probe
from helix.logs import log

NAME = "helix-watcher"
SECONDS = 5
#: The engine keeps no more of a text than this anyway.
MAX_BYTES = 16 * 1024

_UNRESERVED = frozenset(string.ascii_letters + string.digits + "-._~")


def refuse(address: str, hosted: Hosted) -> bool:
    """Ask for the file once. If there is none, or it cannot be read, there is no rule."""
    parts = urlsplit(address)
    url = f"{parts.scheme}://{parts.netloc}/robots.txt"
    seen = probe(Check("robots", url, SECONDS), replace(hosted, max_body_bytes=MAX_BYTES))
    text = seen.body if seen.error is None and seen.status == 200 else ""
    refused = disallows(text, parts.path or "/")
    log("robots", status=seen.status, refused=refused)
    return refused


def disallows(text: str, path: str) -> bool:
    """Whether the groups that name Helix forbid this path. The longest rule that fits wins, and
    of two that are equally long the one that allows."""
    path = _plain(path)
    longest, forbidden = -1, False
    for allow, pattern in _rules(text):
        if len(pattern) < longest or not _fits(pattern, path):
            continue
        forbidden = not allow and (forbidden or len(pattern) > longest)
        longest = len(pattern)
    return forbidden


def _rules(text: str) -> list[tuple[bool, str]]:
    rules = []
    ours = naming = False
    lines = re.split(r"\r\n|\r|\n", text)
    if len(text) > MAX_BYTES * 3 // 4:
        # Perhaps the file was cut here, and half a line can forbid far more than the whole one.
        lines.pop()
    for line in lines:
        name, colon, value = line.partition("#")[0].partition(":")
        name, value = name.strip().lower(), value.strip()
        if not colon:
            continue
        if name == "user-agent":
            # Several names in a row share the rules that follow.
            ours = (naming and ours) or _product(value) == NAME
            naming = True
        elif name in ("allow", "disallow"):
            naming = False
            if ours and value.startswith(("/", "*")):  # an empty one forbids nothing
                rules.append((name == "allow", _plain(value)))
    return rules


def _product(value: str) -> str:
    """The name without a version."""
    return value.partition("/")[0].strip().lower()


def _fits(pattern: str, path: str) -> bool:
    """`*` stands for anything and a `$` at the end for the end of the path. Written without a
    regular expression, because a stranger chooses the pattern."""
    to_the_end = pattern.endswith("$")
    first, *rest = pattern.removesuffix("$").split("*")
    if not path.startswith(first):
        return False
    if not rest:
        return not to_the_end or path == first
    at = len(first)
    for part in rest[:-1]:
        at = path.find(part, at)
        if at < 0:
            return False
        at += len(part)
    if to_the_end:
        return len(path) - len(rest[-1]) >= at and path.endswith(rest[-1])
    return path.find(rest[-1], at) >= 0


def _plain(path: str) -> str:
    """One spelling for paths that mean the same: %7E is ~, and \u00e9 is %C3%A9."""

    def decode(match: re.Match[str]) -> str:
        letter = chr(int(match[1], 16))
        return letter if letter in _UNRESERVED else match[0].upper()

    return re.sub(r"%([0-9A-Fa-f]{2})", decode, quote(path, safe=string.punctuation))
