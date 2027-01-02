from __future__ import annotations

import ipaddress
import json
import socket
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from helix_watcher.check import Control
from helix_watcher.config import Check
from helix_watcher.incidents import Incident, Memory
from helix_watcher.probe import ErrorKind, Observation, ProbeError, Step
from helix_watcher.redact import keep_headers, redact

FIXTURES = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)

DNS_ERROR = ProbeError(ErrorKind.DNS, Step.DNS, "the name x.example could not be found", 8)
TIMEOUT = ProbeError(ErrorKind.TIMEOUT, Step.RESPONSE, "no answer within 30 s")


def response(name: str) -> Observation:
    """A response from tests/fixtures, as the probe would have handed it over."""
    data = json.loads((FIXTURES / f"{name}.json").read_text())
    return Observation(
        url=data["url"],
        method="GET",
        started_at=NOW,
        seconds=0.3,
        final_url=data["url"],
        status=data["status"],
        headers=keep_headers(data["headers"]),
        body=redact(data["body"]),
        mismatches=(f"status {data['status']} or its content is not as expected",),
    )


GOOD = replace(response("canary_healthy"), mismatches=())


def no_response(error: ProbeError) -> Observation:
    return replace(GOOD, status=None, headers={}, body="", error=error)


class Script:
    """Stands in for the probe: hands out prepared observations, by check name, in order."""

    def __init__(self, answers: dict[str, list[Observation]]) -> None:
        self.answers = answers
        self.asked: list[str] = []

    def __call__(self, check: Check) -> Observation:
        self.asked.append(check.name)
        answers = self.answers[check.name]
        return answers.pop(0) if len(answers) > 1 else answers[0]


class Pauses:
    """A sleep that only notes how long it was asked to sleep."""

    def __init__(self) -> None:
        self.taken: list[float] = []

    def __call__(self, seconds: float) -> None:
        self.taken.append(seconds)


def network(works: bool) -> Control:
    seen = GOOD if works else no_response(DNS_ERROR)
    return Control(("https://control.example/",), ask=lambda check: seen)


@dataclass
class FakeTracker:
    """Keeps issues in memory and logs every write."""

    issues: dict[int, dict[str, str]] = field(default_factory=dict)
    comments: list[tuple[int, str]] = field(default_factory=list)
    writes: list[str] = field(default_factory=list)

    def open_incidents(self) -> list[Incident]:
        found = []
        for number, issue in self.issues.items():
            memory = Memory.from_text(issue["body"])
            if issue["state"] == "open" and memory:
                found.append(Incident(number, memory))
        return found

    def open(self, title: str, body: str) -> str:
        number = len(self.issues) + 1
        self.issues[number] = {"title": title, "body": body, "state": "open"}
        self.writes.append(f"open {number}")
        return f"#{number}"

    def update(self, number: int, title: str, body: str) -> None:
        self.issues[number].update(title=title, body=body)
        self.writes.append(f"update {number}")

    def comment(self, number: int, text: str) -> None:
        self.comments.append((number, text))
        self.writes.append(f"comment {number}")

    def close(self, number: int) -> None:
        self.issues[number]["state"] = "closed"
        self.writes.append(f"close {number}")


@pytest.fixture
def tracker() -> FakeTracker:
    return FakeTracker()


class Internet:
    """Stands in for name servers and the network, and counts what the probe asks of both.

    Names get the prepared answers, the last one for ever. Connections to a routed address end at
    a server on this machine and all others are refused, so no test can reach the real network.
    It works below `socket.create_connection`, so no way of connecting escapes the count.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.names: dict[str, list[list[str]]] = {}
        self.routes: dict[tuple[str, int], int] = {}
        self.lookups: list[str] = []
        self.attempts: list[tuple[str, int]] = []
        self._getaddrinfo = socket.getaddrinfo
        self._connect = socket.socket.connect
        monkeypatch.setattr(socket, "getaddrinfo", self._look_up)
        monkeypatch.setattr(socket.socket, "connect", lambda s, to: self._open(s, to))

    def site(self, name: str, address: str, local_port: int, port: int = 80) -> None:
        self.names[name] = [[address]]
        self.routes[address, port] = local_port

    def _look_up(self, host: str, port: int, family: int = 0, type: int = 0, *rest: Any) -> Any:
        try:
            ipaddress.ip_address(host)
        except ValueError:
            self.lookups.append(host)
        if host not in self.names:
            # Real systems read 127.1 and 0x7f000001 as addresses too. That needs no name server.
            return self._getaddrinfo(host, port, family, type, 0, socket.AI_NUMERICHOST)
        answers = self.names[host]
        answer = answers.pop(0) if len(answers) > 1 else answers[0]
        if not answer:
            raise socket.gaierror(socket.EAI_NONAME, "not known")
        return [
            (socket.AF_INET6, type, 6, "", (a, port, 0, 0))
            if ":" in a
            else (socket.AF_INET, type, 6, "", (a, port))
            for a in answer
        ]

    def _open(self, sock: socket.socket, to: Any) -> None:
        self.attempts.append((to[0], to[1]))
        if (to[0], to[1]) not in self.routes:
            raise ConnectionRefusedError(61, "Connection refused")
        self._connect(sock, ("127.0.0.1", self.routes[to[0], to[1]]))


@pytest.fixture
def internet(monkeypatch: pytest.MonkeyPatch) -> Internet:
    return Internet(monkeypatch)
