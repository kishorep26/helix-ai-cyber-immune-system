"""How often Helix may be used. The pages get these numbers from `/api/about`."""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Iterable
from datetime import UTC, datetime

from helix.problems import Code, Problem
from helix.store import Rule, Taken

TEN_MINUTES = 600
DAY = 24 * 3600

VISITOR_PER_TEN_MINUTES = 10
VISITOR_PER_DAY = 30
HOST_PER_TEN_MINUTES = 6
IP_PER_TEN_MINUTES = 30
EVERYONE_PER_DAY = 300
AT_ONCE = 5
#: One visitor can therefore never keep everyone else out.
VISITOR_AT_ONCE = 2
#: A check of a sleeping free service may hold its place for two minutes. Three places are always
#: left to the others, and nobody gets both of these two.
SLEEPING_AT_ONCE = 2
VISITOR_SLEEPING_AT_ONCE = 1
#: The same address within this time gets the earlier result.
REUSE_SECONDS = 60
#: A place that was never given back, because its process was ended, is free after this time. It
#: must be longer than the longest check: 120 seconds for a free Render service, and lookups.
PLACE_SECONDS = 180

# Watching.
WATCHES_PER_VISITOR_PER_DAY = 3
WATCHES_PER_HOST = 3
CHANNELS_PER_WATCH = 3
#: Messages with a code. They are the only ones that somebody can make Helix send at will.
CODES_PER_VISITOR_PER_DAY = 10
CODES_PER_TARGET_PER_DAY = 6
CODES_PER_DAY = 100

EVERYONE = "everyone"
#: All keys that are given back at the end of a check start with this.
PLACE = "place"


class Keys:
    """Turns who and what is counted into salted hashes. Only those are ever written down."""

    def __init__(self, salt: str) -> None:
        self._salt = salt.encode()

    def _hash(self, kind: str, value: str) -> str:
        text = f"{kind}:{value}".encode()
        return f"{kind}:{hmac.new(self._salt, text, hashlib.sha256).hexdigest()[:32]}"

    def visitor(self, network: str) -> list[Rule]:
        key = self._hash("visitor", network)
        return [
            Rule(key, VISITOR_PER_TEN_MINUTES, TEN_MINUTES),
            Rule(key, VISITOR_PER_DAY, DAY),
        ]

    def host(self, host: str) -> Rule:
        return Rule(self._hash("host", host), HOST_PER_TEN_MINUTES, TEN_MINUTES)

    def servers(self, ips: Iterable[str]) -> list[Rule]:
        return [Rule(self._hash("ip", ip), IP_PER_TEN_MINUTES, TEN_MINUTES) for ip in ips]

    def everyone(self) -> Rule:
        return Rule(EVERYONE, EVERYONE_PER_DAY, DAY)

    def places(self, network: str, sleeping: bool) -> list[Rule]:
        """What a check holds while it runs."""
        mine = self._hash("place-visitor", network)
        rules = [Rule(mine, VISITOR_AT_ONCE, PLACE_SECONDS), Rule(PLACE, AT_ONCE, PLACE_SECONDS)]
        if sleeping:
            mine = self._hash("place-sleeping-visitor", network)
            rules += [
                Rule(mine, VISITOR_SLEEPING_AT_ONCE, PLACE_SECONDS),
                Rule(f"{PLACE}-sleeping", SLEEPING_AT_ONCE, PLACE_SECONDS),
            ]
        return rules

    def new_watch(self, network: str) -> Rule:
        return Rule(self._hash("watch-visitor", network), WATCHES_PER_VISITOR_PER_DAY, DAY)

    def codes(self, network: str, target: str) -> list[Rule]:
        """What one message with a code uses up. `target` is the secret of the channel."""
        return [
            Rule(self._hash("code-visitor", network), CODES_PER_VISITOR_PER_DAY, DAY),
            Rule(self._hash("code-target", target), CODES_PER_TARGET_PER_DAY, DAY),
            Rule("code-everyone", CODES_PER_DAY, DAY),
        ]

    def code(self, channel: str, code: str) -> str:
        """Six digits are quickly guessed from a plain hash. Without the salt they are not."""
        return self._hash("code", f"{channel}:{code}")

    def address(self, url: str) -> str:
        return self._hash("address", url)


_BUSY = {
    PLACE: "Helix is busy with other checks. Try again shortly.",
    "place-visitor": f"{VISITOR_AT_ONCE} checks from your network are still running. "
    "Try again when one has ended.",
    "place-sleeping": "Helix is already waiting for other free services on Render to wake up, "
    "which can take two minutes each. Other sites can be checked meanwhile.",
    "place-sleeping-visitor": "Helix is still waiting for another service on Render that was "
    "asked for from your network. That can take two minutes.",
}


def refusal(rules: list[Rule], taken: Taken, now: float) -> Problem:
    """Explain a refusal by the limit that takes longest to free up again."""
    waits = [
        (use.oldest + rule.seconds, rule)
        for rule, use in zip(rules, taken.usage, strict=True)
        if use.used >= rule.most and use.oldest is not None
    ]
    others = [wait for wait in waits if not wait[1].key.startswith(PLACE)]
    if not others:
        held = waits[0][1].key if waits else PLACE
        # Checks usually take a second or two, so the end of the lease would be far too late.
        # It also covers a limit that became free between the decision and the count.
        return Problem(Code.BUSY, _BUSY[held.partition(":")[0]], now + 10)
    at, rule = max(others, key=lambda wait: wait[0])
    if rule.key == EVERYONE:
        return Problem(
            Code.DAILY_LIMIT,
            f"Helix makes at most {EVERYONE_PER_DAY} checks a day for everyone together, "
            "and they are used up.",
            at,
        )
    if rule.key.startswith("visitor:"):
        span = "24 hours" if rule.seconds == DAY else "10 minutes"
        return Problem(
            Code.VISITOR_LIMIT,
            f"You have used your {rule.most} checks for {span}. "
            "People on the same network are counted together.",
            at,
        )
    return Problem(
        Code.SITE_LIMIT,
        "This site, or the server it is on, was checked many times in the last 10 minutes. "
        "Helix waits before it sends more requests there.",
        at,
    )


def as_time(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, UTC).isoformat(timespec="seconds")
