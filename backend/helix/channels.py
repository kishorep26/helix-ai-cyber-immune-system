"""Where alerts go: ntfy, Discord and Slack, and nowhere else.

No address that somebody typed is ever called. A pasted webhook has to match a strict pattern.
Only its id and token are kept, encrypted, and each request is built anew for a fixed host.
"""

from __future__ import annotations

import http.client
import json
import re
import secrets
import ssl
import threading
import time
from collections.abc import Callable, Sequence
from enum import Enum

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

SECONDS = 5

NTFY, DISCORD, SLACK = "ntfy", "discord", "slack"
#: The only three hosts that alerts are ever sent to.
HOSTS = {NTFY: "ntfy.sh", DISCORD: "discord.com", SLACK: "hooks.slack.com"}

#: The part that is kept. `\Z` and [0-9] on purpose: `$` lets a line break through, and \d takes
#: digits of every script.
_SECRETS = {
    NTFY: re.compile(r"helix-[0-9a-f]{32}\Z"),
    DISCORD: re.compile(r"[0-9]{17,20}/[A-Za-z0-9_-]{60,100}\Z"),
    SLACK: re.compile(r"T[A-Z0-9]{6,20}/B[A-Z0-9]{6,20}/[A-Za-z0-9]{20,40}\Z"),
}
_PREFIXES = {
    DISCORD: re.compile(r"https://(?:discord|discordapp)\.com/api/webhooks/"),
    SLACK: re.compile(r"https://hooks\.slack\.com/services/"),
}


class Outcome(Enum):
    SENT = "sent"
    #: The service says that the channel does not exist any more.
    GONE = "gone"
    FAILED = "failed"


def new_topic() -> str:
    """A topic of ntfy is only protected by being hard to guess, so Helix makes it up."""
    return f"helix-{secrets.token_hex(16)}"


def read_webhook(kind: str, typed: str) -> str | None:
    """The id and token in a pasted webhook address, or None if it is not exactly one."""
    text = typed.strip()
    prefix = _PREFIXES[kind].match(text)
    if prefix is None:
        return None
    secret = text[prefix.end() :]
    return secret if _SECRETS[kind].match(secret) else None


class SecretBox:
    """Encrypts what is kept about a channel, with the recipe of a well-known library."""

    def __init__(self, keys: Sequence[str]) -> None:
        self._fernet = MultiFernet([Fernet(key) for key in keys])

    def lock(self, secret: str) -> str:
        return self._fernet.encrypt(secret.encode()).decode()

    def unlock(self, locked: str) -> str | None:
        """None if it was encrypted with a key that is not there any more."""
        try:
            return self._fernet.decrypt(locked.encode()).decode()
        except InvalidToken:
            return None


type Connect = Callable[[str], http.client.HTTPConnection]


def connect(host: str) -> http.client.HTTPConnection:
    return http.client.HTTPSConnection(host, timeout=SECONDS, context=_tls())


_contexts: list[ssl.SSLContext] = []
_one_at_a_time = threading.Lock()


def _tls() -> ssl.SSLContext:
    # Made once, also when ten alerts go out together: reading all the authorities takes time.
    with _one_at_a_time:
        if not _contexts:
            _contexts.append(ssl.create_default_context())
        return _contexts[0]


def send(kind: str, secret: str, text: str, user_agent: str, connect: Connect = connect) -> Outcome:
    """Post one message. Follows no redirect, never reads the answer, and raises nothing."""
    if not _SECRETS[kind].match(secret):
        return Outcome.FAILED
    path, body = _request(kind, secret, text)
    end = time.monotonic() + SECONDS
    connection = connect(HOSTS[kind])
    try:
        connection.connect()
        _hurry(connection, end)
        connection.request(
            "POST",
            path,
            json.dumps(body),
            {"Content-Type": "application/json", "User-Agent": user_agent},
        )
        _hurry(connection, end)
        status = connection.getresponse().status
    except (OSError, http.client.HTTPException):
        return Outcome.FAILED
    finally:
        connection.close()
    if 200 <= status < 300:
        return Outcome.SENT
    # A topic of ntfy needs no making, so it cannot be gone.
    gone = status in (404, 410) and kind != NTFY
    return Outcome.GONE if gone else Outcome.FAILED


def _hurry(connection: http.client.HTTPConnection, end: float) -> None:
    left = end - time.monotonic()
    if left <= 0:
        raise TimeoutError
    connection.sock.settimeout(left)


def _request(kind: str, secret: str, text: str) -> tuple[str, dict[str, object]]:
    if kind == NTFY:
        # In the body and not in the path, where more would write it down.
        return "/", {"topic": secret, "title": "Helix", "message": text}
    if kind == DISCORD:
        return f"/api/webhooks/{secret}", {
            "content": re.sub(r"([\\*_~`|>\[\]<])", r"\\\1", text),
            "allowed_mentions": {"parse": []},  # nobody is called by name
            "flags": 4,  # no preview of the link
        }
    plain = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return f"/services/{secret}", {"text": plain, "mrkdwn": False, "unfurl_links": False}
