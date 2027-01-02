from __future__ import annotations

import http.server
import json
import re
import socket
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import suppress
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient
from helix_watcher import probe as engine_probe

from helix import engine
from helix.api import main
from helix.api.main import CLIENT_HEADER, create_app
from helix.settings import Settings
from helix.store import SqliteStore, StopGapStore, Store
from helix.turso import TursoStore
from tests.fake_turso import TOKEN, FakeTurso

if TYPE_CHECKING:
    from tests.watching import Services, WatchSite

SALT = "planted-salt-planted-salt-planted-salt"
CONTACT = "https://helix.example/about-checks"
VISITOR = "81.2.69.160"
SITE_IP = "93.184.215.14"


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        server = self.server
        assert isinstance(server, LocalServer)
        host = self.headers["Host"]
        if self.path == "/robots.txt":  # apart, because it is read next to the page itself
            server.robots.append(host)
        else:
            server.requests.append((host, self.path, self.headers["User-Agent"]))
        server.arrived.release()
        server.go_on.wait(10)
        if host in server.silent and self.path != "/robots.txt":
            time.sleep(0.6)
            self.close_connection = True
            return
        if self.path != "/robots.txt":
            time.sleep(server.slow.get(host, 0))
        status, headers, body = server.pages.get(
            host + self.path.partition("?")[0], (200, {}, b"fine")
        )
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        with suppress(OSError):
            self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:
        pass


class LocalServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.pages: dict[str, tuple[int, dict[str, str], bytes]] = {}
        self.requests: list[tuple[str, str, str]] = []
        #: Hosts that were asked for robots.txt.
        self.robots: list[str] = []
        #: Hosts that take a request and never answer.
        self.silent: set[str] = set()
        #: Hosts that take this many seconds to answer.
        self.slow: dict[str, float] = {}
        #: Lets a test hold every answer back, and wait until a request is there.
        self.go_on = threading.Event()
        self.go_on.set()
        self.arrived = threading.Semaphore(0)


class Internet:
    """Stands in for name servers and for every site. Nothing can reach the real network.

    All known names are served by one local server; every other name does not exist.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch, server: LocalServer) -> None:
        self.server = server
        self.names: dict[str, list[str]] = {}
        #: Answers that change: one for each lookup, and the last one for ever.
        self.turns: dict[str, list[list[str]]] = {}
        self.lookups: list[str] = []
        self.connections: list[str] = []
        #: Ports of other stand-ins on this machine, which are reached as they are.
        self.own_ports: set[int] = set()
        connect = socket.socket.connect
        real = socket.getaddrinfo
        port = server.server_address[1]

        def get_addresses(host: str, port: Any, *rest: Any, **options: Any) -> Any:
            if re.fullmatch(r"[0-9.]+", host):
                return real(host, port, *rest, **options)
            self.lookups.append(host)
            if host not in self.names:
                raise socket.gaierror(socket.EAI_NONAME, "not known")
            turns = self.turns.get(host, [self.names[host]])
            ips = turns.pop(0) if len(turns) > 1 else turns[0]
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port or 0)) for ip in ips]

        def open_(sock: socket.socket, to: Any) -> None:
            if to[0] == "127.0.0.1" and to[1] in self.own_ports:
                return connect(sock, to)
            known = any(to[0] in ips for ips in self.names.values())
            if sock.family != socket.AF_INET or not known:
                raise ConnectionRefusedError(61, "Connection refused")
            self.connections.append(to[0])
            connect(sock, ("127.0.0.1", port))

        monkeypatch.setattr(socket, "getaddrinfo", get_addresses)
        monkeypatch.setattr(socket.socket, "connect", open_)

    def site(
        self,
        address: str,
        status: int = 200,
        headers: dict[str, str] | None = None,
        body: bytes = b"fine",
        ips: tuple[str, ...] = (SITE_IP,),
    ) -> str:
        """Put a page on the internet and return its full address."""
        host = address.partition("/")[0]
        self.names[host] = list(ips)
        self.server.pages[address] = (status, headers or {}, body)
        return f"http://{address}"


@pytest.fixture
def internet(monkeypatch: pytest.MonkeyPatch) -> Iterator[Internet]:
    server = LocalServer()
    threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
    monkeypatch.setattr(main, "Hosted", partial(engine.Hosted, retry_pause=0))
    yield Internet(monkeypatch, server)
    server.go_on.set()
    server.shutdown()
    server.server_close()


class Site:
    """Helix as a visitor's browser meets it, in production mode."""

    def __init__(self, store: Store, **settings: Any) -> None:
        options: dict[str, Any] = {"contact": CONTACT, "salt": SALT, "production": True}
        self.app = create_app(Settings(**(options | settings)), store)
        self.client = TestClient(self.app, raise_server_exceptions=False)

    def check(self, address: object, visitor: str = VISITOR, **headers: str) -> Any:
        return self.post("/api/check", {"address": address}, visitor, headers)

    def opt_out(self, host: object, visitor: str = VISITOR) -> Any:
        return self.post("/api/opt-out", {"host": host}, visitor, {})

    def post(self, path: str, body: object, visitor: str, headers: dict[str, str]) -> Any:
        return self.client.post(
            path,
            content=json.dumps(body),
            headers={CLIENT_HEADER: "web", "X-Forwarded-For": visitor} | headers,
        )


@pytest.fixture
def store() -> Store:
    return StopGapStore()


@pytest.fixture
def helix(internet: Internet, store: Store) -> Site:
    return Site(store)


class Clock:
    def __init__(self) -> None:
        self.now = time.time()

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    clock = Clock()
    monkeypatch.setattr(time, "time", clock)
    return clock


#: Makes another store on the same data, as a second server process would.
type Opener = Callable[[], Store]


@pytest.fixture(params=["sqlite", "turso"])
def lasting(request: pytest.FixtureRequest, tmp_path: Path, internet: Internet) -> Iterator[Opener]:
    """The two kinds of store that watching works with."""
    if request.param == "sqlite":
        yield lambda: SqliteStore(str(tmp_path / "helix.db"))
        return
    server = FakeTurso()
    internet.own_ports.add(server.server_address[1])
    yield lambda: TursoStore(server.url, TOKEN)
    assert server.left_open == 0
    server.stop()


@pytest.fixture
def services(internet: Internet) -> Iterator[Services]:
    from tests.watching import Services

    server = Services()
    internet.own_ports.add(server.server_address[1])
    yield server
    server.stop()


@pytest.fixture
def watcher(lasting: Opener, services: Services) -> WatchSite:
    from tests.watching import WatchSite

    return WatchSite(lasting(), services)


@pytest.fixture
def days(clock: Clock, monkeypatch: pytest.MonkeyPatch) -> Clock:
    """A clock that the engine goes by too."""

    class Moved(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> Any:
            return datetime.fromtimestamp(clock.now, tz)

    monkeypatch.setattr(engine_probe, "datetime", Moved)
    return clock
