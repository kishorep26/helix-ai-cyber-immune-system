"""How the owner of a site tells Helix to stay away: one file, in one place, with one word."""

from __future__ import annotations

import re
from dataclasses import dataclass

from helix.engine import ErrorKind, Observation, ascii_name
from helix.problems import Code, Problem

PATH = "/.well-known/helix.txt"
OUT = "opt-out"
IN = "opt-in"
RULE = (
    f"The owner of a site can stop Helix from visiting it. Put a plain text file at {PATH} on the "
    f"site, with the line {OUT}, and ask Helix to read it. Helix then refuses every check of that "
    f"name and of all names below it. With the line {IN} instead, Helix visits the site again."
)


@dataclass(frozen=True)
class Wish:
    """What the file asks for: True to stay away, False to come back, None when it does not say."""

    blocked: bool | None
    found: str


@dataclass(frozen=True)
class OptOutAnswer:
    host: str
    wish: Wish
    #: The host that is blocked now: this one, or one above it.
    blocked_by: str | None
    lasting: bool
    remaining: tuple[int, int]

    @property
    def message(self) -> str:
        words = [self.wish.found]
        if self.wish.blocked is None:
            words.append("Nothing was changed.")
        if self.blocked_by == self.host:
            words.append(f"Helix does not visit {self.host} or any name below it.")
        elif self.blocked_by is not None:
            words.append(f"Helix still does not visit it, because {self.blocked_by} is blocked.")
        elif self.wish.blocked is False:
            words.append(f"Helix may visit {self.host} again.")
        if self.wish.blocked and not self.lasting:
            words.append("For now Helix can forget this when it restarts, so keep the file.")
        return " ".join(words)


def file_address(typed: str) -> tuple[str, str]:
    """The host and the full address of its file. Only a bare name is accepted, so nothing that
    was typed can change the path, the port or the scheme."""
    text = typed.strip().removesuffix(".")
    try:
        host = ascii_name(text).lower() if text.isprintable() else ""
    except ValueError:
        host = ""
    if not re.fullmatch(r"[a-z0-9_-]+(?:\.[a-z0-9_-]+)+", host):
        raise Problem(
            Code.ADDRESS_NOT_ALLOWED, "Type only the name of the site, such as shop.example.com."
        )
    return host, f"https://{host}{PATH}"


def read_wish(seen: Observation) -> Wish:
    if seen.error is not None and seen.error.kind is ErrorKind.NOT_ALLOWED:
        message = seen.error.message
        raise Problem(Code.ADDRESS_NOT_ALLOWED, f"{message[:1].upper()}{message[1:]}.")
    where = f"The file {PATH}"
    if seen.status is not None and 300 <= seen.status < 400:
        return Wish(
            None,
            f"{where} leads to another address, and Helix does not follow that. Put the file on "
            "this name itself, or ask with the name that the site really uses.",
        )
    if seen.error is not None:
        return Wish(None, f"{where} could not be read: {seen.error.message}.")
    if seen.status == 404:
        return Wish(None, f"{where} does not exist.")
    if seen.status != 200:
        return Wish(
            None, f"{where} could not be read: the site answered with status {seen.status}."
        )
    lines = {line.strip().lower() for line in seen.body.splitlines()}
    # Many sites answer every address with a page. A word on a page is not the owner's wish.
    if seen.body.lstrip().startswith("<"):
        return Wish(None, f"There is a web page at {PATH} and not a plain text file.")
    if OUT in lines and IN in lines:
        return Wish(None, f"{where} says both {OUT} and {IN}.")
    if OUT in lines:
        return Wish(True, f"{where} says {OUT}.")
    if IN in lines:
        return Wish(False, f"{where} says {IN}.")
    return Wish(None, f"{where} has neither the line {OUT} nor the line {IN}.")
