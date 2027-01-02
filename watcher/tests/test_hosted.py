"""Hosted mode: what a public website may fetch for a stranger."""

from __future__ import annotations

import gzip
import shutil
import socket
import ssl
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from helix_watcher import __version__
from helix_watcher.config import Check
from helix_watcher.guard import Hosted, NotAllowed
from helix_watcher.probe import ErrorKind, Observation, Step, probe
from tests.conftest import Internet
from tests.test_guard import PUBLIC, REFUSED, inside, octal, spellings
from tests.test_probe import certificate, serve

HOSTED = Hosted(contact="https://helix.example/about-checks", own_hosts=("helix-old.example",))


@pytest.fixture(scope="module")
def port() -> Iterator[int]:
    yield from serve()


def ask(url: str, hosted: Hosted = HOSTED, timeout: float = 5) -> Observation:
    return probe(Check("t", url, timeout), hosted)


def refusal(seen: Observation) -> str:
    assert seen.error is not None
    assert seen.error.kind is ErrorKind.NOT_ALLOWED
    return seen.error.message


@pytest.mark.parametrize("address", REFUSED[:-2])
def test_a_private_answer_is_refused_without_a_connection(internet: Internet, address: str) -> None:
    internet.names["inside.example"] = [[address]]
    assert "public server" in refusal(ask("http://inside.example/"))
    internet.names["inside.example"] = [[PUBLIC, address]]
    assert "public server" in refusal(ask("http://inside.example/"))
    assert internet.attempts == []


def test_an_ip_address_is_refused_in_every_spelling_before_any_lookup(internet: Internet) -> None:
    hosts = ["0x7f.1", "127.1", "2130706433", "127.0.0.1.", "0x", "1.2.3.0x7F", PUBLIC, "1.1.1.1"]
    hosts += [spelling for n in inside() for spelling in (*spellings(n), octal(n))]
    hosts += [f"[{a}]" for a in REFUSED if ":" in a and "%" not in a]
    hosts += ["[::ffff:127.0.0.1]", "[64:ff9b::a9fe:a9fe]", "[2606:4700::1111]", "[v1.fe80::a]"]
    for host in hosts:
        assert "not by IP address" in refusal(ask(f"http://{host}/")), host
    assert internet.lookups == []
    assert internet.attempts == []


@pytest.mark.parametrize(
    ("url", "reason"),
    [
        ("http://localhost/", "private network"),
        ("http://LOCALHOST./", "private network"),
        ("http://intranet/", "private network"),
        ("http://printer.local/", "private network"),
        ("http://metadata.google.internal/", "private network"),
        ("http://a.Internal./", "private network"),
        ("http://a.localhost/", "private network"),
        ("http://router.lan/", "private network"),
        ("http://router.home.arpa/", "private network"),
        ("https://user:hunter2@shop.example/", "user name or password"),
        ("https://user@shop.example/", "user name or password"),
        ("https://@shop.example/", "user name or password"),
        ("https://shop.example\\@other.example/", "user name or password"),
        ("https://helix.example/", "check itself"),
        ("https://HELIX.example./", "check itself"),
        ("https://www.helix-old.example/", "check itself"),
        ("http://shop.example:443/", "standard ports"),
        ("https://shop.example:80/", "standard ports"),
        ("http://shop.example:0/", "standard ports"),
        ("http://shop.example:22/", "standard ports"),
        ("ftp://shop.example/", "http"),
        ("file:///etc/passwd", "http"),
        ("gopher://shop.example/", "http"),
        ("javascript:alert(1)", "http"),
        ("https://shop.example/" + "a" * 5000, "too long"),
        ("https://", "complete web address"),
        ("https://shop.example:99999/", "complete web address"),
        ("https://shop..example/", "complete web address"),
        ("https://%31%32%37.example/", "complete web address"),
        ("https://shop.example%00.evil.example/", "complete web address"),
        ("https://<script>.example/", "complete web address"),
        ("https://[::1/", "complete web address"),
    ],
)
def test_addresses_that_are_refused_before_any_lookup(
    internet: Internet, port: int, url: str, reason: str
) -> None:
    message = refusal(ask(url))
    assert reason in message
    assert not any(part in message for part in ("hunter2", "script", "passwd", "shop"))
    # The same holds wherever a redirect leads.
    for page in serve(redirect=url):
        internet.site("start.example", PUBLIC, page)
        internet.lookups.clear()
        internet.attempts.clear()
        if url == "https://":  # no target at all: the site redirects to itself
            break
        message = refusal(ask("http://start.example/redirect"))
        assert "redirects" in message
        assert not any(part in message for part in ("hunter2", "script", "passwd", "shop"))
        assert internet.lookups == ["start.example"]
        assert internet.attempts == [(PUBLIC, 80)]


def test_the_standard_port_may_be_written_out(internet: Internet, port: int) -> None:
    internet.site("shop.example", PUBLIC, port)
    assert ask("http://shop.example:80/ok").ok


@pytest.mark.parametrize("hop", [1, 5])
def test_a_redirect_inside_is_refused_at_every_hop(internet: Internet, hop: int) -> None:
    for page in serve(redirect="http://inside.example/"):
        # /hops/n takes n + 1 steps to /ok, and here the last one leaves through /redirect.
        internet.site("start.example", PUBLIC, page)
        internet.names["inside.example"] = [["169.254.169.254"]]
        seen = ask("http://start.example/" + ("redirect" if hop == 1 else "leave/3"))
        assert "public server" in refusal(seen)
        assert "169.254" not in repr(seen)
        assert internet.attempts == [(PUBLIC, 80)] * hop


def test_a_return_to_the_first_host_is_vetted_again(internet: Internet, port: int) -> None:
    internet.site("shop.example", PUBLIC, port)
    internet.names["shop.example"] = [[PUBLIC], ["10.0.0.1"]]
    assert "public server" in refusal(ask("http://shop.example/moved"))
    assert internet.lookups == ["shop.example"] * 2  # one for each hop
    assert internet.attempts == [(PUBLIC, 80)]


def test_the_connection_uses_the_vetted_answer(internet: Internet, port: int) -> None:
    internet.site("shop.example", PUBLIC, port)
    internet.names["shop.example"] = [[PUBLIC], ["127.0.0.1"]]
    assert ask("http://shop.example/ok").ok
    assert internet.lookups == ["shop.example"]
    assert internet.attempts == [(PUBLIC, 80)]


def test_only_ipv4_is_used(internet: Internet, port: int) -> None:
    internet.site("both.example", PUBLIC, port)
    internet.names["both.example"] = [["2606:4700::1111", PUBLIC]]
    assert ask("http://both.example/ok").ok
    assert internet.attempts == [(PUBLIC, 80)]
    internet.names["six.example"] = [["2606:4700::1111"]]
    seen = ask("http://six.example/")
    assert seen.error is not None
    assert seen.error.kind is ErrorKind.NOT_POSSIBLE
    assert seen.error.message == "Helix cannot reach IPv6-only sites"
    assert len(internet.attempts) == 1


def test_a_name_with_many_addresses_is_not_a_list_of_servers_to_knock_on(
    internet: Internet,
) -> None:
    internet.names["many.example"] = [[f"93.184.215.{n}" for n in range(200)]]
    ask("http://many.example/")
    assert len(internet.attempts) == 4


def test_five_redirects_and_no_more(internet: Internet, port: int) -> None:
    internet.site("shop.example", PUBLIC, port)
    assert ask("http://shop.example/hops/4").ok
    seen = ask("http://shop.example/hops/5")
    assert seen.error is not None
    assert seen.error.kind is ErrorKind.NOT_POSSIBLE  # browsers go on, so it may well work
    assert "more than 5 redirects" in seen.error.message
    for path in ("loop", "cookie-loop"):
        seen = ask(f"http://shop.example/{path}")
        assert seen.error is not None
        assert seen.error.kind is ErrorKind.REDIRECT
        assert "circle" in seen.error.message


def test_the_request_is_a_plain_get_that_says_who_asks(internet: Internet, port: int) -> None:
    internet.site("shop.example", PUBLIC, port)
    seen = ask("http://shop.example/headers?a=1")
    assert seen.body.startswith("GET /headers?a=")
    agent = f"helix-watcher/{__version__} (+https://helix.example/about-checks)"
    assert f"User-Agent: {agent}\n" in seen.body
    assert "Cookie" not in seen.body


@pytest.mark.parametrize(
    "check",
    [
        Check("t", "http://shop.example/", 5, method="POST", body=b"x"),
        Check("t", "http://shop.example/", 5, method="HEAD"),
        Check("t", "http://shop.example/", 5, allow_private=True),
    ],
)
def test_settings_of_the_other_mode_are_refused(internet: Internet, check: Check) -> None:
    with pytest.raises(ValueError, match="hosted"):
        probe(check, HOSTED)
    assert internet.attempts == []


@pytest.mark.parametrize("contact", ["", "me", "https://a.example/\r\nX: y", "https://a.example/)"])
def test_the_contact_must_be_an_address(contact: str) -> None:
    with pytest.raises(ValueError, match="contact"):
        Hosted(contact=contact)


def test_a_pattern_covers_every_deployment_and_no_neighbour() -> None:
    hosted = Hosted(HOSTED.contact, own_hosts=("helix-*-me.host.example",))
    for own in (
        "helix-abc123-me.host.example",
        "HELIX-git-web-me.host.example.",
        "a.helix-1-me.host.example",
    ):
        with pytest.raises(NotAllowed):
            hosted.vet_url(f"https://{own}/")
    for other in (
        "shop-abc123-me.host.example",
        "helix-a.b-me.host.example",
        "helix-1-me.host.examples",
    ):
        hosted.vet_url(f"https://{other}/")


def test_own_hosts_must_be_a_list() -> None:
    with pytest.raises(ValueError, match="own_hosts"):
        Hosted(contact="https://a.example/", own_hosts="b.example")  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "path",
    ["/slow-headers", "/continue", "/endless", "/tiny-chunks", "/huge-headers", "/drip", "/silent"],
)
def test_no_answer_outlasts_the_deadline_or_burns_the_processor(
    internet: Internet, port: int, path: str
) -> None:
    internet.site("shop.example", PUBLIC, port)
    start = time.monotonic()
    seen = ask(f"http://shop.example{path}", Hosted(HOSTED.contact, seconds_per_try=0.6))
    assert time.monotonic() - start < 1.5
    assert seen.ok == (path == "/endless")  # the first 1 MB of it is enough
    assert len(seen.body) <= 16 * 1024


@pytest.mark.parametrize("path", ["/continue", "/tiny-chunks", "/huge-headers"])
def test_a_flood_ends_at_a_size_and_not_only_at_the_deadline(
    internet: Internet, port: int, path: str
) -> None:
    """Processor time is what a visitor could make Helix run out of."""
    internet.site("shop.example", PUBLIC, port)
    seen = ask(f"http://shop.example{path}", Hosted(HOSTED.contact, seconds_per_try=30), timeout=30)
    assert seen.error is not None
    assert seen.error.kind is ErrorKind.BAD_RESPONSE
    assert seen.seconds < 5


def test_hostile_text_does_not_keep_the_processor_busy(internet: Internet) -> None:
    """Slow for the patterns that look for secrets; 64 KB of it used to take most of a second."""
    text = "a.token." * 8000
    for page in serve(page=(text, "", text.encode())):
        internet.site("shop.example", PUBLIC, page)
        start = time.process_time()
        assert ask("http://shop.example/page").ok
        assert time.process_time() - start < 0.6


def test_a_compression_bomb_is_cut(internet: Internet) -> None:
    bomb = gzip.compress(b"x" * (50 * 1024 * 1024))
    for page in serve(page=("text/plain", "gzip", bomb)):
        internet.site("shop.example", PUBLIC, page)
        seen = ask("http://shop.example/page")
        assert seen.ok
        assert len(seen.body) == 16 * 1024


def test_a_slow_handshake_ends_at_the_deadline(internet: Internet) -> None:
    with socket.create_server(("127.0.0.1", 0)) as listener:

        def drip() -> None:
            conn, _ = listener.accept()
            with conn:
                try:
                    conn.sendall(b"\x16\x03\x03\x40\x00")  # the start of a long handshake record
                    for _ in range(200):
                        conn.sendall(b"\x02")
                        time.sleep(0.02)
                except OSError:
                    pass

        threading.Thread(target=drip, daemon=True).start()
        internet.site("shop.example", PUBLIC, listener.getsockname()[1], port=443)
        start = time.monotonic()
        seen = ask("https://shop.example/", Hosted(HOSTED.contact, seconds_per_try=0.5))
        assert time.monotonic() - start < 1
        assert seen.error is not None
        assert (seen.error.kind, seen.error.step) == (ErrorKind.TIMEOUT, Step.TLS)


def test_the_time_for_one_try(internet: Internet, port: int) -> None:
    hosted = Hosted(HOSTED.contact, seconds_per_try=0.3, wake_seconds_per_try=0.9)
    for host, limit in [("shop.example", 0.3), ("shop.onrender.com", 0.9)]:
        internet.site(host, PUBLIC, port)
        seen = ask(f"http://{host}/silent", hosted, timeout=60)
        assert limit <= seen.seconds < limit + 0.3
    assert (HOSTED.seconds_per_try, HOSTED.seconds_in_total) == (10, 25)


@pytest.mark.skipif(shutil.which("openssl") is None, reason="needs openssl")
@pytest.mark.parametrize(
    ("names", "code"),
    [
        ("DNS:shop.example", None),
        (f"IP:{PUBLIC}", 62),  # right for the address, wrong for the name
        ("DNS:other.example", 62),
    ],
)
def test_the_certificate_is_checked_against_the_name(
    internet: Internet, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, names: str, code: int
) -> None:
    pem = certificate(tmp_path, names)
    monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "cert.pem"))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(pem)
    asked_for: list[str | None] = []
    note: Callable[..., None] = lambda sock, name, ctx: asked_for.append(name)  # noqa: E731
    context.sni_callback = note
    for secure in serve(context):
        internet.site("shop.example", PUBLIC, secure, port=443)
        seen = ask("https://shop.example/ok")
        assert seen.ok == (code is None)
        if code is not None:
            assert seen.error is not None
            assert (seen.error.kind, seen.error.code) == (ErrorKind.CERTIFICATE, code)
        assert asked_for == ["shop.example"]
        assert internet.attempts == [(PUBLIC, 443)]


def test_a_caller_can_ask_for_less_of_a_page_but_not_for_more(
    internet: Internet, port: int
) -> None:
    internet.site("shop.example", PUBLIC, port)
    whole = len(ask("http://shop.example/big").body)
    assert (
        len(ask("http://shop.example/big", Hosted(HOSTED.contact, max_body_bytes=500)).body) == 500
    )
    most = Hosted(HOSTED.contact, max_body_bytes=10**9)
    assert len(ask("http://shop.example/big", most).body) == whole
