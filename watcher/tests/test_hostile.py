"""What a hostile visitor, site or name server tried, and what it may cost."""

from __future__ import annotations

import socket
import ssl
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress

import pytest

from helix_watcher import web
from helix_watcher.config import Check
from helix_watcher.guard import Hosted
from helix_watcher.probe import probe
from helix_watcher.web import WebResult, check_address
from tests.conftest import Internet
from tests.test_guard import PUBLIC

CONTACT = "https://helix.example/about-checks"
HOSTED = Hosted(contact=CONTACT)
OTHER = "93.184.216.35"


@contextmanager
def raw(answer: Callable[[str], bytes], *, wait: float = 0) -> Iterator[int]:
    """A server that sends exactly these bytes. `answer` gets the path."""
    with socket.create_server(("127.0.0.1", 0), backlog=50) as listener:

        def one(conn: socket.socket) -> None:
            with conn, suppress(OSError):
                request = b""
                while b"\r\n\r\n" not in request:
                    request += conn.recv(65536)
                    if request.startswith(b"\x16"):  # a handshake, which this server cannot do
                        return
                conn.sendall(answer(request.split(b" ")[1].decode()))
                time.sleep(wait)
                conn.shutdown(socket.SHUT_WR)
                conn.recv(1)

        def run() -> None:
            with suppress(OSError):
                while True:
                    threading.Thread(target=one, args=(listener.accept()[0],), daemon=True).start()

        threading.Thread(target=run, daemon=True).start()
        yield listener.getsockname()[1]


def head(*lines: bytes, status: bytes = b"200 OK") -> bytes:
    return b"\r\n".join((b"HTTP/1.1 " + status, *lines, b"", b""))


@pytest.fixture
def online(internet: Internet, monkeypatch: pytest.MonkeyPatch) -> Iterator[Internet]:
    monkeypatch.setattr(web, "DEFAULT_CONTROL_URLS", ("http://control.example/ok",))
    with raw(lambda path: head() + b"ok") as port:
        internet.site("control.example", "1.0.0.1", port)
        yield internet


def check(address: str, hosted: Hosted = HOSTED) -> WebResult:
    return check_address(address, hosted, sleep=lambda _: None)


# --- Processor time --------------------------------------------------------------------------

CHUNKED = b"Transfer-Encoding: chunked"


def onward(path: str, *lines: bytes, body: bytes = b"") -> bytes:
    """Five redirects, each with something heavy, and then a failure that is tried again."""
    left = int(path.strip("/") or 5)
    if left == 1:
        return head(*lines, status=b"500 Oops") + body
    return head(b"Location: /%d" % (left - 1), *lines, status=b"302 Found") + body


HEAVY = {
    "pieces": lambda path: onward(path, CHUNKED, body=b"1\r\nx\r\n" * 215_000 + b"0\r\n\r\n"),
    "trailers": lambda path: onward(path, CHUNKED, body=b"0\r\n" + b"a\r\n" * 480_000 + b"\r\n"),
    "continue": lambda path: b"HTTP/1.1 100 C\r\n\r\n" * 80_000 + onward(path),
    "cookies": lambda path: onward(path, *[b"Set-Cookie: c=" + b"a=b;" * 15_000] * 20),
    "text": lambda path: onward(
        path,
        *[name + b": " + b"aa.token." * 1500 for name in (b"Server", b"Age", b"X-Vercel-Id")],
        body=b"aa.token." * 9000,
    ),
}


@pytest.mark.parametrize("kind", HEAVY)
def test_no_page_makes_a_check_expensive(online: Internet, kind: str) -> None:
    """The month's allowance divided by the 300 checks of a day is 1.5 seconds for each."""
    answers = {str(n): HEAVY[kind](f"/{n}") for n in range(1, 6)} | {"": HEAVY[kind]("/")}
    spent = []
    for _ in range(2):
        with raw(lambda path: answers[path.strip("/")]) as port:
            online.site("shop.example", PUBLIC, port)
            start = time.thread_time()
            check("http://shop.example/")
            spent.append(time.thread_time() - start)
    assert min(spent) < 1


def test_a_long_international_name_is_refused_cheaply(internet: Internet) -> None:
    name = "".join(chr(0x4E00 + n) for n in range(4000))
    start = time.process_time()
    assert check(name)["verdict"] == "not allowed"
    assert time.process_time() - start < 0.1


def test_settings_for_secure_connections_are_made_once(
    online: Internet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """They cost more than everything else in a check, and a failing one has up to 16."""
    made: list[int] = []
    create = ssl.create_default_context

    def count() -> ssl.SSLContext:
        made.append(1)
        return create()

    monkeypatch.setattr(ssl, "create_default_context", count)
    online.names["shop.example"] = [[PUBLIC]]
    with raw(lambda path: b"no TLS here") as port:
        online.routes[PUBLIC, 443] = port
        check("https://shop.example/")
        check("https://shop.example/")
    assert len(made) <= 1


def test_a_site_cannot_make_helix_carry_a_huge_cookie(
    online: Internet, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = []

    def answer(path: str) -> bytes:
        seen.append(path)
        if path == "/":
            big = [b"Set-Cookie: c%d=%s" % (n, b"x" * 3000) for n in range(15)]
            return head(b"Location: /next", *big, status=b"302 Found")
        return head() + b"ok"

    with raw(answer) as port:
        online.site("shop.example", PUBLIC, port)
        sent: list[bytes] = []
        send = socket.socket.sendall

        def note(sock: socket.socket, data: bytes) -> None:
            sent.append(bytes(data))
            send(sock, data)

        monkeypatch.setattr(socket.socket, "sendall", note)
        check("http://shop.example/")
    assert seen == ["/", "/next"]
    assert max(len(data) for data in sent if data.startswith(b"GET")) < 10_000


# --- One lookup for the limit and the connection ---------------------------------------------


class Seeing(Hosted):
    def vet_addresses(self, url: str, addresses: tuple[str, ...]) -> None:
        LOOKED_AT.append((url, addresses, len(ATTEMPTS[0])))


LOOKED_AT: list[tuple[str, tuple[str, ...], int]] = []
ATTEMPTS: list[list[tuple[str, int]]] = [[]]


def test_the_caller_sees_exactly_the_addresses_before_the_connection(online: Internet) -> None:
    """A name server can answer differently every time, so nobody may look a name up twice."""
    LOOKED_AT.clear()
    ATTEMPTS[0] = online.attempts
    with raw(lambda path: head(status=b"500 Oops")) as port:
        online.site("shop.example", PUBLIC, port)
        online.routes[OTHER, 80] = port
        online.names["shop.example"] = [[PUBLIC], [OTHER]]
        probe(Check("site", "http://shop.example/a", 5), Seeing(CONTACT))
        probe(Check("site", "http://shop.example/b", 5), Seeing(CONTACT))
    assert LOOKED_AT == [
        ("http://shop.example/a", (PUBLIC,), 0),
        ("http://shop.example/b", (OTHER,), 1),
    ]
    assert online.attempts == [(PUBLIC, 80), (OTHER, 80)]
    assert online.lookups == ["shop.example"] * 2


def test_the_caller_can_still_say_no(online: Internet) -> None:
    class Full(Hosted):
        def vet_addresses(self, url: str, addresses: tuple[str, ...]) -> None:
            raise LookupError

    online.site("shop.example", PUBLIC, 1)
    with pytest.raises(LookupError):
        probe(Check("site", "http://shop.example/", 5), Full(CONTACT))
    assert online.attempts == []


# --- What is true ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("typed", "opened"),
    [
        # Browsers open these names. The older rules lead to strasse.example, somebody else's site.
        ("stra\u00dfe.example", "https://xn--strae-oqa.example/"),
        ("STRA\u1e9eE.example", "https://xn--strae-oqa.example/"),
        ("\u03c0\u03cc\u03bb\u03b7\u03c2.example", "https://xn--sxahok1c.example/"),
        ("b\u00fccher.example:443", "https://xn--bcher-kva.example:443/"),
        ("x.\u0440\u0444:443", "https://x.xn--p1ai:443/"),
    ],
)
def test_an_international_name_leads_where_browsers_go(
    online: Internet, typed: str, opened: str
) -> None:
    online.names[opened.split("/")[2].partition(":")[0]] = [[PUBLIC]]
    assert check(typed)["address"] == opened


@pytest.mark.parametrize("status", [b"102 Processing", b"103 Early Hints"])
def test_hints_before_the_answer_are_not_the_answer(online: Internet, status: bytes) -> None:
    answer = head(b"Link: </a.css>", status=status) + head() + b"ok"
    with raw(lambda path: answer) as port:
        online.site("shop.example", PUBLIC, port)
        result = check("http://shop.example/")
    assert (result["verdict"], result["status"]) == ("working", 200)


def test_a_silent_site_may_be_asleep_and_is_not_called_broken(online: Internet) -> None:
    """A free service behind a domain of its own sleeps too, and nothing outside shows that."""
    hosted = Hosted(CONTACT, seconds_per_try=0.2, wake_seconds_per_try=0.2)
    with raw(lambda path: b"", wait=1) as port:
        online.site("shop.example", PUBLIC, port)
        online.site("shop.onrender.com", OTHER, port)
        result = check("http://shop.example/", hosted)
        # Here the whole time of a slow start was given.
        assert check("http://shop.onrender.com/", hosted)["verdict"] == "broken"
    assert result["verdict"] == "could not check"
    assert "asleep" in (result["next_step"] or "")
    assert "no answer within 0.2 s" in " ".join(result["evidence"])
    assert result["stopped_at"] == "wait"


def test_a_site_that_failed_and_then_kept_silent_is_broken(online: Internet) -> None:
    hosted = Hosted(CONTACT, seconds_per_try=0.3)
    answers = iter([head(status=b"500 Oops")])
    with raw(lambda path: next(answers, b""), wait=0.6) as port:
        online.site("shop.example", PUBLIC, port)
        assert check("http://shop.example/", hosted)["verdict"] == "broken"


def test_a_page_that_starts_and_never_ends_is_broken(online: Internet) -> None:
    hosted = Hosted(CONTACT, seconds_per_try=0.2)
    with raw(lambda path: head(b"Content-Length: 9") + b"x", wait=1) as port:
        online.site("shop.example", PUBLIC, port)
        result = check("http://shop.example/", hosted)
    assert (result["verdict"], result["stopped_at"]) == ("broken", "read")


def test_the_step_that_failed_is_named(online: Internet) -> None:
    online.names["gone.example"] = [[]]
    assert check("http://gone.example/")["stopped_at"] == "lookup"
    online.names["shut.example"] = [[OTHER]]
    assert check("http://shut.example/")["stopped_at"] == "connect"
    online.names["six.example"] = [["2606:4700::1111"]]
    assert check("http://six.example/")["stopped_at"] == "lookup"

    def answer(path: str) -> bytes:
        to = {"/": b"/ok", "/shut": b"http://shut.example/", "/round": b"/round"}
        return head(b"Location: " + to[path], status=b"302 F") if path in to else head()

    with raw(answer) as port:
        online.site("shop.example", PUBLIC, port)
        online.routes[PUBLIC, 443] = port
        assert check("http://shop.example/")["stopped_at"] is None
        assert check("https://shop.example/")["stopped_at"] == "tls"
        # The times of both requests are added up, so only the engine knows.
        assert check("http://shop.example/shut")["stopped_at"] == "connect"
        # Every step of every request was finished.
        assert check("http://shop.example/round")["stopped_at"] is None
    assert check("http://localhost/")["stopped_at"] is None
