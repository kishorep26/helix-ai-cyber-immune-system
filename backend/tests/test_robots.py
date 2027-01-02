"""Only a rule that names helix-watcher counts, and only for the page that is watched."""

from __future__ import annotations

import time

import pytest

from helix.robots import disallows
from tests.conftest import Clock, Internet
from tests.test_api import error
from tests.test_tick import due_now
from tests.test_watching import rows
from tests.watching import Services, WatchSite

HERE = "User-agent: helix-watcher\n"


@pytest.mark.parametrize(
    ("text", "path", "expected"),
    [
        ("", "/", False),
        (HERE + "Disallow: /", "/", True),
        (HERE + "Disallow: /", "/a/b", True),
        ("user-AGENT :  Helix-Watcher/2.1  # us\r\ndisallow:/ # all\r\n", "/", True),
        ("User-agent: helix-watcher\rDisallow: /\r", "/", True),
        (HERE + "Disallow:", "/", False),
        (HERE + "Disallow: shop", "/shop", False),
        (HERE, "/", False),
        ("Disallow: /", "/", False),
        # Rules for others, and for all.
        ("User-agent: *\nDisallow: /", "/", False),
        ("User-agent: helix\nDisallow: /", "/", False),
        ("User-agent: helix-watcher-two\nDisallow: /", "/", False),
        ("User-agent: my helix-watcher\nDisallow: /", "/", False),
        (HERE + "Disallow: /a\nUser-agent: *\nDisallow: /", "/b", False),
        ("User-agent: *\nDisallow: /\nUser-agent: helix-watcher\nAllow: /", "/", False),
        # Names that share rules, and groups that belong together.
        ("User-agent: a\n" + HERE + "\nUser-agent: b\nDisallow: /", "/", True),
        ("User-agent: a\nDisallow: /\n" + HERE + "Disallow: /x", "/", False),
        (HERE + "Disallow: /a\nUser-agent: b\nDisallow: /b\n" + HERE + "Disallow: /c", "/c", True),
        (HERE + "Crawl-delay: 5\nSitemap: https://a.example/\nDisallow: /", "/", True),
        # The path.
        (HERE + "Disallow: /private", "/", False),
        (HERE + "Disallow: /private", "/private-too/x", True),
        (HERE + "Disallow: /private/", "/private", False),
        (HERE + "Disallow: /\nAllow: /shop", "/shop/1", False),
        (HERE + "Allow: /shop\nDisallow: /shop/1", "/shop/1", True),
        (HERE + "Disallow: /shop\nAllow: /shop", "/shop", False),
        (HERE + "Allow: /shop\nDisallow: /shop", "/shop", False),
        (HERE + "Disallow: /*.php$", "/a/b.php", True),
        (HERE + "Disallow: /*.php$", "/a/b.php5", False),
        (HERE + "Disallow: /a*c*e", "/a-c-d-e-f", True),
        (HERE + "Disallow: /a*c*e", "/a-e-c", False),
        (HERE + "Disallow: /ab*ba$", "/aba", False),
        (HERE + "Disallow: *", "/", True),
        (HERE + "Disallow: /$", "/", True),
        (HERE + "Disallow: /$", "/a", False),
        (HERE + "Disallow: /%7eann/%C3%A9", "/~ann/%c3%a9", True),
        (HERE + "Disallow: /~ann/\u00e9", "/%7Eann/%C3%A9", True),
        (HERE + "Disallow: /a%2Fb", "/a/b", False),
        ("<html>" + HERE + "Disallow: /", "/", False),
    ],
)
def test_the_rules(text: str, path: str, expected: bool) -> None:
    assert disallows(text, path) is expected


def test_a_file_that_was_cut_does_not_forbid_too_much() -> None:
    long = "# x\n" * 4000 + HERE
    assert disallows(long + "Disallow: /", "/shop") is False  # perhaps it said /private
    assert disallows(long + "Disallow: /\n", "/shop") is True


def test_a_hostile_file_is_read_quickly() -> None:
    began = time.process_time()
    for line in ("Disallow: /" + "*a" * 8000 + "$", "Disallow: /a\n" * 1200, "User-agent: " * 1300):
        disallows(HERE + line, "/" + "a" * 4000)
    assert time.process_time() - began < 1


def test_a_watch_does_not_start_against_the_rule(watcher: WatchSite, internet: Internet) -> None:
    site = internet.site("shop.example/private")
    internet.site("shop.example/robots.txt", body=(HERE + "Disallow: /private").encode())
    found = error(watcher.watch(site), 403, "robots_refused")
    assert "robots.txt" in found["message"]
    assert rows(watcher.watching._store)["watch"] == 0
    watcher.start(internet.site("shop.example/"))
    # The check that a person asks for is not watching.
    assert watcher.ask("POST", "/api/check", {"address": site}).status_code == 200


@pytest.mark.parametrize(
    ("status", "body"),
    [(200, b"User-agent: *\nDisallow: /"), (404, HERE.encode() + b"Disallow: /"),
     (403, HERE.encode() + b"Disallow: /"), (500, HERE.encode() + b"Disallow: /"),
     (200, b"\xff\x00\xfe" * 99), (302, b"")],
)  # fmt: skip
def test_no_rule_that_can_be_read(
    watcher: WatchSite, internet: Internet, status: int, body: bytes
) -> None:
    there = {"Location": "http://10.0.0.7/robots.txt"} if status == 302 else None
    internet.site("shop.example/robots.txt", status, there, body)
    internet.connections.clear()
    watcher.start(internet.site("shop.example/"))
    assert internet.server.robots == ["shop.example"]  # one try
    assert set(internet.connections) == {"93.184.215.14"}


def test_a_rule_at_the_start_of_a_very_long_file(watcher: WatchSite, internet: Internet) -> None:
    body = (HERE + "Disallow: /\n" + "# more\n" * 50_000).encode()
    internet.site("shop.example/robots.txt", body=body)
    error(watcher.watch(internet.site("shop.example/")), 403, "robots_refused")


def test_the_file_may_be_on_the_www_name(watcher: WatchSite, internet: Internet) -> None:
    site = internet.site("shop.example/")
    there = {"Location": "http://www.shop.example/robots.txt"}
    internet.site("shop.example/robots.txt", 301, there)
    internet.site("www.shop.example/robots.txt", body=(HERE + "Disallow: /").encode())
    error(watcher.watch(site), 403, "robots_refused")
    watcher.watching._store.set_blocked("www.shop.example", True, 1.0)
    internet.server.robots.clear()
    watcher.start(site)
    assert internet.server.robots == ["shop.example"]  # a site that opted out is not asked


def test_the_file_is_read_once_a_day_and_stops_a_watch(
    watcher: WatchSite, internet: Internet, services: Services, days: Clock
) -> None:
    site = internet.site("shop.example/")
    token, public_id = watcher.start(site)
    watcher.connect(token)
    watcher.start(site, "81.2.70.1")  # the same address, which shares the file as well
    internet.server.robots.clear()
    for _ in range(47):
        days.now += 1800
        assert watcher.tick().json()["checked"] == 2
    assert internet.server.robots == []
    days.now += 1800
    watcher.tick()
    assert internet.server.robots == ["shop.example"]

    internet.site("shop.example/robots.txt", body=(HERE + "Disallow: /").encode())
    days.now += 86400
    internet.server.requests.clear()
    watcher.tick()
    watcher.tick()
    assert internet.server.requests == []  # the page itself was not opened any more
    assert internet.server.robots == ["shop.example"] * 2
    (text,) = [text for text in services.texts if "code is" not in text]
    assert text.startswith("Helix has stopped watching shop.example.\nThe robots.txt file")
    shown = watcher.status(public_id)
    assert (shown["state"], shown["ended_because"]) == ("ended", "robots")
    assert shown["results"] == shown["incidents"] == shown["days"] == []

    # Renewing does not get around it: the file comes first.
    watcher.ask("POST", "/api/watch/renew", token=token)
    watcher.tick()
    assert internet.server.requests == []
    assert watcher.read(token)["ended_because"] == "robots"
    internet.site("shop.example/robots.txt", 404)
    watcher.ask("POST", "/api/watch/renew", token=token)
    watcher.tick()
    assert watcher.read(token)["state"] == "working"


def test_reading_the_file_counts_for_the_site(watcher: WatchSite, internet: Internet) -> None:
    site = internet.site("shop.example/")
    watcher.start(site)
    for number in range(4):  # two of six are used: the check and the file
        other = internet.site(f"shop.example/{number}")
        assert watcher.ask("POST", "/api/check", {"address": other}).status_code == 200
    error(watcher.ask("POST", "/api/check", {"address": site + "x"}), 429, "site_limit")
    due_now(watcher)
    assert watcher.tick().json()["checked"] == 1  # a watch does not depend on these limits
