"""The probe against a real server on this machine, including one that misbehaves."""

from __future__ import annotations

import errno
import gzip
import http.server
import json
import shutil
import socket
import ssl
import subprocess
import threading
import time
import zlib
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from functools import partial
from pathlib import Path

import pytest

from helix_watcher import guard
from helix_watcher import probe as probe_module
from helix_watcher.config import Check, JsonScalar
from helix_watcher.probe import ErrorKind, Step, compare_body, compare_status, probe

#: A check of a server on this machine, which Helix refuses unless it is told otherwise.
local_check = partial(Check, allow_private=True)

type Page = tuple[str, str, bytes]


class Handler(http.server.BaseHTTPRequestHandler):
    server: Server

    def do_GET(self) -> None:
        path = self.path.partition("?")[0]
        if path == "/drip":  # never idle for long, never done
            self._start(200, {"Content-Length": "100000"})
            for _ in range(100):
                try:
                    self.wfile.write(b"x")
                    self.wfile.flush()
                except OSError:
                    return
                time.sleep(0.05)
        elif path == "/silent":
            time.sleep(1.5)
        elif path == "/short":
            self._start(200, {"Content-Length": "100"})
            self.wfile.write(b"only this")
        elif path == "/redirect":
            self._start(302, {"Location": self.server.redirect})
        elif path == "/slow-headers":  # a header line that never ends
            self._send_for_ever(b"HTTP/1.1 200 OK\r\nX-Slow: ", b"x", 0.02)
        elif path == "/continue":
            self._send_for_ever(b"", b"HTTP/1.1 100 Continue\r\n\r\n" * 100)
        elif path == "/endless":
            self._send_for_ever(b"HTTP/1.1 200 OK\r\n\r\n", b"x" * 10_000)
        elif path == "/tiny-chunks":
            head = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
            self._send_for_ever(head, b"1\r\nx\r\n" * 1000)
        elif path == "/huge-headers":
            self._send_for_ever(b"HTTP/1.1 200 OK\r\n", b"X-Big: " + b"x" * 60_000 + b"\r\n")
        elif path == "/headers":  # what the request looked like
            self._start(200, {"Content-Type": "text/plain"})
            self.wfile.write(f"{self.command} {self.path}\n{self.headers}".encode())
        elif path == "/garbage":
            self.wfile.write(b"this is not http\r\n\r\n")
        elif path == "/moved":
            self._start(302, {"Location": "/ok?token=abc"})
        elif path == "/loop":
            self._start(302, {"Location": "/loop"})
        elif path == "/cookie-wall":  # sends everyone round until the cookie comes back
            if "seen=yes" in self.headers.get("Cookie", ""):
                self._start(200, {})
            else:
                self._start(302, {"Location": "/cookie-wall", "Set-Cookie": "seen=yes; Path=/"})
        elif path == "/cookie-loop":
            self._start(302, {"Location": "/cookie-loop", "Set-Cookie": "seen=yes"})
        elif path == "/cookie-elsewhere":
            port = self.headers["Host"].partition(":")[2]
            to = f"http://127.0.0.1:{port}/cookies"
            self._start(302, {"Location": to, "Set-Cookie": "seen=yes"})
        elif path == "/cookies":
            self._start(200, {})
            self.wfile.write(b"with" if "Cookie" in self.headers else b"without")
        elif path == "/elsewhere":
            port = self.headers["Host"].partition(":")[2]
            self._start(307, {"Location": f"http://127.0.0.1:{port}/ok"})
        elif path == "/bad-target":
            self._start(302, {"Location": "file:///etc/passwd"})
        elif path.startswith("/hops/"):
            left = int(path.removeprefix("/hops/"))
            self._start(302, {"Location": f"/hops/{left - 1}" if left else "/ok"})
        elif path.startswith("/leave/"):  # some steps, then out through /redirect
            left = int(path.removeprefix("/leave/"))
            self._start(302, {"Location": f"/leave/{left - 1}" if left else "/redirect"})
        elif path == "/to-umlaut":
            self._start(301, {"Location": "/café?q=ü".encode().decode("latin-1")})
        elif path == "/to-space":
            self._start(301, {"Location": "/a b"})
        elif path == "/page":
            content_type, encoding, body = self.server.page
            self._start(200, {"Content-Type": content_type, "Content-Encoding": encoding})
            self.wfile.write(body)
        elif path == "/big":
            self._start(200, {})
            self.wfile.write(b"x" * (2 * 1024 * 1024))
        elif path == "/secret":
            self._start(500, {"Set-Cookie": "id=hunter2"})
            self.wfile.write(b'{"password": "hunter2", "database": false}')
        else:
            self._start(200, {"Content-Type": "application/json"})
            self.wfile.write(json.dumps({"path": self.path}).encode())

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers["Content-Length"])).decode()
        if self.path == "/elsewhere":
            self.do_GET()
            return
        self._start(200, {})
        answer = {"got": json.loads(body), "type": self.headers["Content-Type"]}
        self.wfile.write(json.dumps(answer).encode())

    def do_HEAD(self) -> None:
        self._start(200, {"Content-Length": "5"})

    def _send_for_ever(self, first: bytes, rest: bytes, pause: float = 0) -> None:
        with suppress(OSError):
            self.wfile.write(first)
            while True:
                self.wfile.write(rest)
                time.sleep(pause)

    def _start(self, status: int, headers: dict[str, str]) -> None:
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        pass


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    #: What /page answers with: content type, content encoding and body.
    page: Page = ("", "", b"")
    #: Where /redirect sends the client.
    redirect = ""

    def handle_error(self, request: object, client_address: object) -> None:
        pass  # clients that hang up early are part of these tests


def serve(
    context: ssl.SSLContext | None = None, page: Page | None = None, redirect: str = ""
) -> Iterator[int]:
    server = Server(("127.0.0.1", 0), Handler)
    server.redirect = redirect
    if page is not None:
        server.page = page
    if context is not None:
        server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
    yield server.server_address[1]
    server.shutdown()
    server.server_close()


@pytest.fixture(scope="module")
def port() -> Iterator[int]:
    yield from serve()


def ask(
    port: int,
    path: str,
    *,
    timeout: float = 5,
    method: str = "GET",
    body: bytes | None = None,
    status: int = 200,
    host: str = "127.0.0.1",
) -> probe_module.Observation:
    return probe(
        local_check(
            "test",
            f"http://{host}:{port}{path}",
            timeout,
            method=method,
            expect_status=(status,),
            body=body,
            body_type="application/json" if body else None,
        )
    )


def test_a_good_response(port: int) -> None:
    seen = ask(port, "/ok")
    assert seen.ok
    assert (seen.status, seen.addresses) == (200, ("127.0.0.1",))
    assert json.loads(seen.body) == {"path": "/ok"}
    assert seen.headers["content-type"] == "application/json"


def test_post_sends_the_body(port: int) -> None:
    seen = ask(port, "/", method="POST", body=b'{"a": 1}')
    assert json.loads(seen.body) == {"got": {"a": 1}, "type": "application/json"}


def test_head(port: int) -> None:
    assert ask(port, "/", method="HEAD").ok


@pytest.mark.parametrize(("path", "step"), [("/silent", Step.RESPONSE), ("/drip", Step.BODY)])
def test_the_timeout_covers_silence_and_dripping(port: int, path: str, step: Step) -> None:
    start = time.monotonic()
    seen = ask(port, path, timeout=0.5)
    assert time.monotonic() - start < 1.2
    assert seen.error is not None
    assert (seen.error.kind, seen.error.step) == (ErrorKind.TIMEOUT, step)


def test_a_slow_name_lookup_ends_at_the_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    def slow(*args: object, **kwargs: object) -> list[object]:
        time.sleep(1)
        return []

    monkeypatch.setattr(socket, "getaddrinfo", slow)
    seen = ask(80, "/", timeout=0.2)
    assert seen.error is not None
    assert (seen.error.kind, seen.error.step) == (ErrorKind.TIMEOUT, Step.DNS)


def test_an_unknown_name(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*args: object, **kwargs: object) -> list[object]:
        raise socket.gaierror(socket.EAI_NONAME, "not known")

    monkeypatch.setattr(socket, "getaddrinfo", fail)
    seen = ask(80, "/")
    assert seen.error is not None
    assert (seen.error.kind, seen.error.code) == (ErrorKind.DNS, socket.EAI_NONAME)


def test_nobody_listening() -> None:
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    seen = ask(port, "/")
    assert seen.error is not None
    assert seen.error.kind is ErrorKind.CONNECTION


@pytest.mark.parametrize("path", ["/short", "/garbage"])
def test_broken_responses(port: int, path: str) -> None:
    seen = ask(port, path)
    assert seen.error is not None
    assert seen.error.kind is ErrorKind.BAD_RESPONSE


def test_redirects_are_followed(port: int) -> None:
    seen = ask(port, "/moved")
    assert seen.ok
    assert seen.final_url.endswith("/ok?token=[hidden]")


def test_an_expected_redirect_is_not_followed(port: int) -> None:
    seen = ask(port, "/moved", status=302)
    assert seen.ok
    assert seen.status == 302


@pytest.mark.parametrize("path", ["/loop", "/cookie-loop", "/bad-target"])
def test_bad_redirects(port: int, path: str) -> None:
    seen = ask(port, path)
    assert seen.error is not None
    assert seen.error.kind is ErrorKind.REDIRECT


def test_a_redirect_cannot_reach_a_private_address(port: int) -> None:
    seen = ask(port, "/elsewhere", host="localhost")
    assert seen.error is not None
    assert "private network" in seen.error.message


def test_a_body_is_not_sent_on_to_another_host(port: int) -> None:
    seen = ask(port, "/elsewhere", host="localhost", method="POST", body=b"{}")
    assert seen.error is not None
    assert "not sent there" in seen.error.message


def test_a_huge_body_is_cut(port: int) -> None:
    seen = ask(port, "/big")
    assert seen.ok
    assert len(seen.body) == probe_module.MAX_KEPT_CHARS


def test_an_observation_holds_no_secrets(port: int) -> None:
    seen = ask(port, "/secret?key=hunter2")
    assert "hunter2" not in repr(seen)
    assert seen.problems == ("status 500, expected 200",)


def certificate(folder: Path, name: str) -> Path:
    path = folder / "both.pem"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2",
         "-subj", "/O=Test/CN=test", "-addext", f"subjectAltName={name}",
         "-keyout", str(path), "-out", str(folder / "cert.pem")],
        check=True, capture_output=True,
    )  # fmt: skip
    path.write_text(path.read_text() + (folder / "cert.pem").read_text())
    return path


@pytest.mark.skipif(shutil.which("openssl") is None, reason="needs openssl")
@pytest.mark.parametrize(
    ("name", "trusted", "code"),
    [("IP:127.0.0.1", True, None), ("IP:127.0.0.1", False, 18), ("DNS:other.example", True, 64)],
)
def test_certificates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, trusted: bool, code: int | None
) -> None:
    pem = certificate(tmp_path, name)
    if trusted:
        monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "cert.pem"))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(pem)
    for port in serve(context):
        seen = probe(local_check("test", f"https://127.0.0.1:{port}/", 5))
        if code is None:
            assert seen.ok
            assert seen.certificate_issuer == "Test"
            assert seen.certificate_expires is not None
        else:
            assert seen.error is not None
            assert (seen.error.kind, seen.error.code) == (ErrorKind.CERTIFICATE, code)


def test_checks_that_start_together_read_the_authorities_once(
    port: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ten at a time made that the most expensive part of a whole round of checks."""
    monkeypatch.setenv("SSL_CERT_DIR", str(tmp_path))  # so that nothing is remembered yet
    made = []
    create = ssl.create_default_context

    def slowly() -> ssl.SSLContext:
        made.append(1)
        time.sleep(0.05)
        return create()

    monkeypatch.setattr(ssl, "create_default_context", slowly)
    check = local_check("test", f"https://127.0.0.1:{port}/", 5)
    with ThreadPoolExecutor(10) as pool:
        seen = list(pool.map(probe, [check] * 10))
    # Not always the same error: this server speaks no TLS, and may hang up first.
    assert all(s.error is not None for s in seen)
    assert len(made) == 1


@pytest.mark.parametrize(
    ("body", "expected", "problem"),
    [
        ('{"a": {"b": [1, 2]}}', {"a.b.1": 2}, None),
        ('{"a.b": 1}', {"a.b": 1}, None),
        ('{"a": 1.0}', {"a": 1}, None),
        ('{"a": null}', {"a": None}, None),
        ('{"a": 1}', {"a": True}, "JSON field 'a' is 1, expected true"),
        ('{"a": "true"}', {"a": True}, "JSON field 'a' is \"true\", expected true"),
        ("{}", {"a": None}, "the JSON has no field 'a'"),
        ('{"a": [1]}', {"a.5": 1}, "the JSON has no field 'a.5'"),
        ("<html>", {"a": 1}, "the response is not valid JSON"),
    ],
)
def test_expected_json(body: str, expected: dict[str, JsonScalar], problem: str | None) -> None:
    check = Check("test", "https://a.example/", 5, expect_json=expected)
    assert compare_body(check, body) == ([problem] if problem else [])


def test_expected_text_and_status() -> None:
    check = Check("test", "https://a.example/", 5, expect_status=(200, 204), expect_text="cart")
    assert compare_status(check, 204) == []
    assert compare_status(check, 500) == ["status 500, expected 200 or 204"]
    assert compare_body(check, "the cart") == []
    assert compare_body(check, "oops") == ['the text "cart" is not on the page']


TEXT = "Café — in den Warenkorb"


@pytest.mark.parametrize(
    ("content_type", "encoding", "body"),
    [
        # Some servers compress whatever the request asks for, or hold only compressed files.
        ("text/html; charset=utf-8", "gzip", gzip.compress(TEXT.encode())),
        ("text/html; charset=utf-8", "deflate", zlib.compress(TEXT.encode())),
        ("text/html; charset=utf-8", "deflate", zlib.compress(TEXT.encode(), wbits=-15)),
        ("text/html; charset=utf-8", "utf-8", TEXT.encode()),  # a mistake that browsers ignore
        ('text/html; charset="windows-1252"', "", TEXT.encode("cp1252")),
        ("text/html", "", b'<meta charset="windows-1252">' + TEXT.encode("cp1252")),
        ("text/html; charset=no-such-thing", "", TEXT.encode()),
        ("text/html; charset=punycode", "", TEXT.encode()),
    ],
)
def test_text_is_found_however_the_page_is_encoded(
    content_type: str, encoding: str, body: bytes
) -> None:
    for port in serve(page=(content_type, encoding, body)):
        seen = probe(local_check("t", f"http://127.0.0.1:{port}/page", 5, expect_text="Café"))
        assert seen.problems == ()


def test_a_japanese_mail_style_encoding_is_read() -> None:
    page = ("text/html; charset=iso-2022-jp", "", "日本".encode("iso-2022-jp"))
    for port in serve(page=page):
        assert probe(local_check("t", f"http://127.0.0.1:{port}/page", 5, expect_text="日本")).ok


def test_json_with_a_byte_order_mark_is_read() -> None:
    for port in serve(page=("application/json", "", b'\xef\xbb\xbf{"status": "ok"}')):
        check = local_check("t", f"http://127.0.0.1:{port}/page", 5, expect_json={"status": "ok"})
        assert probe(check).problems == ()


def test_a_small_page_cannot_unpack_into_a_huge_one() -> None:
    bomb = gzip.compress(b"x" * (50 * 1024 * 1024))
    for port in serve(page=("text/plain", "gzip", bomb)):
        seen = probe(local_check("t", f"http://127.0.0.1:{port}/page", 5, expect_text="y"))
        assert seen.problems == ()
        assert "1 MB" in (seen.unsure or "")


def test_damaged_compression_is_a_result_and_not_a_crash() -> None:
    for port in serve(page=("text/plain", "gzip", b"not gzip")):
        assert ask(port, "/page").ok


BROTLI = b"\x1b\x04\x00\xf8\x8d\x94\x6e"


@pytest.mark.parametrize(
    ("page", "reason"),
    [
        (("text/plain", "br", BROTLI), "compressed with br"),
        (("text/plain", "gzip, zstd", b"\x28\xb5\x2f\xfd"), "compressed with zstd"),
        (("text/plain", "", b"x" * 2**20 + b"hello"), "first 1 MB"),
        (("application/json", "", b'{"a": "' + b"x" * 2**20 + b'", "status": "ok"}'), "1 MB"),
        (("text/plain; charset=macintosh", "", "é".encode("mac-roman")), "character encoding"),
    ],
)
def test_a_page_that_cannot_be_read_is_neither_broken_nor_fine(page: Page, reason: str) -> None:
    for port in serve(page=page):
        url = f"http://127.0.0.1:{port}/page"
        for check in (
            local_check("t", url, 5, expect_text="hello"),
            local_check("t", url, 5, expect_json={"status": "ok"}),
        ):
            seen = probe(check)
            assert seen.problems == ()
            assert not seen.ok
            assert reason in (seen.unsure or "")
        # What does not depend on the text is still judged.
        assert probe(local_check("t", url, 5)).ok
        seen = probe(local_check("t", url, 5, expect_status=(204,), expect_text="hello"))
        assert seen.problems == ("status 200, expected 204",)
        assert seen.unsure is None


def test_text_before_the_read_limit_is_enough() -> None:
    for port in serve(page=("text/plain", "", b"hello" + b"x" * 2**21)):
        assert probe(local_check("t", f"http://127.0.0.1:{port}/page", 5, expect_text="hello")).ok


def test_a_redirect_that_waits_for_its_cookie_is_followed(port: int) -> None:
    """Browsers send the cookie back, so visitors see a working site."""
    assert ask(port, "/cookie-wall").ok
    assert ask(port, "/cookies").body == "without"  # nothing is kept between two requests


def test_a_cookie_does_not_go_to_another_host(port: int, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(guard, "is_public", lambda _: True)
    assert ask(port, "/cookie-elsewhere", host="localhost").body == "without"
    assert ask(port, "/cookie-elsewhere").body == "with"


def test_a_long_but_finite_chain_of_redirects_is_followed(port: int) -> None:
    assert ask(port, "/hops/19").ok  # browsers follow 20


@pytest.mark.parametrize("path", ["/to-umlaut", "/to-space"])
def test_a_redirect_to_an_address_that_is_not_encoded(port: int, path: str) -> None:
    """Browsers follow these, so visitors see a working site."""
    seen = ask(port, path)
    assert seen.problems == ()
    assert seen.final_url.endswith(("/caf%C3%A9?q=[hidden]", "/a%20b"))


def test_the_error_of_the_address_that_could_be_reached_is_reported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GitHub's runners have no IPv6, so the last address always fails in the same way."""
    errors = {"192.0.2.1": errno.ECONNREFUSED, "2001:db8::1": errno.ENETUNREACH}

    def connect(address: tuple[str, int], timeout: float) -> socket.socket:
        raise OSError(errors[address[0]], "x")

    def connect_slowly(address: tuple[str, int], timeout: float) -> socket.socket:
        if address[0] == "192.0.2.1":
            raise TimeoutError
        raise OSError(errno.ENETUNREACH, "x")

    monkeypatch.setattr(probe_module, "_resolve", lambda *args: tuple(errors))
    monkeypatch.setattr(socket, "create_connection", connect)
    seen = ask(80, "/")
    assert seen.error is not None
    assert seen.error.code == errno.ECONNREFUSED
    monkeypatch.setattr(socket, "create_connection", connect_slowly)
    seen = ask(80, "/")
    assert seen.error is not None
    assert seen.error.kind is ErrorKind.TIMEOUT


def test_every_step_has_its_own_time_and_they_add_up(port: int) -> None:
    good = ask(port, "/moved")
    assert set(good.timings) == set(Step)
    assert sum(good.timings.values()) == pytest.approx(good.seconds)
    assert min(good.timings[s] for s in Step if s is not Step.TLS) > 0
    assert good.timings[Step.TLS] == 0  # plain http


@pytest.mark.parametrize(("path", "slow"), [("/silent", Step.RESPONSE), ("/drip", Step.BODY)])
def test_the_time_lands_on_the_step_that_took_it(port: int, path: str, slow: Step) -> None:
    seen = ask(port, path, timeout=0.4)
    assert seen.timings[slow] > 0.35
    assert sum(seen.timings.values()) == pytest.approx(seen.seconds)
