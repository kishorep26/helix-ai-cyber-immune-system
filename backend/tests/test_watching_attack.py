"""What an attacker, a curious visitor or bad luck can do to watching. Each was a defect once, or
was tried and held."""

from __future__ import annotations

import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

from helix.messages import opened
from helix.store import Statement, StoreDown
from helix.watches import DAY
from tests.conftest import Clock, Internet, Opener
from tests.test_api import error
from tests.test_limits import address, someone
from tests.test_tick import HALF_HOUR, due_now
from tests.test_watching import rows
from tests.watching import DISCORD, Services, WatchSite


def test_asking_for_one_code_too_many_keeps_the_last_one(
    watcher: WatchSite, internet: Internet, services: Services
) -> None:
    token, _ = watcher.start(internet.site("shop.example/"))
    channel = watcher.add_channel(token).json()["channel"]["id"]
    path = f"/api/watch/channels/{channel}/code"
    for _ in range(5):
        assert watcher.ask("POST", path, token=token).status_code == 200
    error(watcher.ask("POST", path, token=token), 429, "code_limit")
    assert watcher.confirm(token, channel, services.last_code()).status_code == 200


def test_a_watch_whose_link_cannot_be_given_out_is_not_kept(
    watcher: WatchSite, internet: Internet, lasting: Opener, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Otherwise it holds a place for 90 days, and nobody can open it."""
    site = internet.site("shop.example/")
    watches = watcher.watching._watches
    add = watches.add

    def lost(*args: Any) -> bool:
        add(*args)
        raise StoreDown("turso: TimeoutError")

    def down(watch: str) -> None:
        raise StoreDown("turso: TimeoutError")

    for name, broken in (("add", lost), ("read", down)):
        with monkeypatch.context() as patch:
            patch.setattr(watches, name, broken)
            error(watcher.watch(site), 503, "unavailable")
        assert not any(rows(lasting()).values()), name


def test_a_new_link_is_given_out_when_the_store_forgot_to_answer(
    watcher: WatchSite, internet: Internet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The old link is dead by then, so "could not do this" would lose the watch for good."""
    token, _ = watcher.start(internet.site("shop.example/"))
    watches = watcher.watching._watches
    replace = watches.replace_token

    def lost(*args: str) -> bool:
        replace(*args)
        raise StoreDown("turso: TimeoutError")

    with monkeypatch.context() as patch:
        patch.setattr(watches, "replace_token", lost)
        response = watcher.ask("POST", "/api/watch/token", token=token)
    assert response.status_code == 200, response.text
    watcher.read(response.json()["token"])


def test_robots_that_could_not_be_counted_starts_no_watch(
    watcher: WatchSite, internet: Internet, monkeypatch: pytest.MonkeyPatch, lasting: Opener
) -> None:
    internet.site("shop.example/robots.txt", body=b"User-agent: helix-watcher\nDisallow: /")
    site = internet.site("shop.example/")

    def down(host: str) -> None:
        raise StoreDown("planted")

    monkeypatch.setattr(watcher.watching._store, "blocked_by", down)
    error(watcher.watch(site), 503, "unavailable")
    assert rows(lasting())["watch"] == 0


def test_an_abandoned_watch_makes_room(
    lasting: Opener, services: Services, internet: Internet, days: Clock
) -> None:
    """Whoever only tries it out, or loses the link, must not keep a place for 90 days."""
    helix = WatchSite(lasting(), services, max_watches=2)
    heard, _ = helix.start(address(internet, 1), someone(1))
    helix.connect(heard)
    days.now += 60
    idle, public_id = helix.start(address(internet, 2), someone(2))
    days.now += 7 * DAY - 60
    error(helix.watch(address(internet, 3), someone(3)), 409, "watches_full")
    assert helix.read(idle)["state"] != "ended"
    days.now += 120
    helix.start(address(internet, 3), someone(3))
    assert helix.read(heard)["state"] != "ended"
    found = helix.read(idle)
    assert (found["state"], found["ended_because"]) == ("ended", "place")
    assert helix.status(public_id)["results"]  # nobody asked Helix to hide it
    # It can come back like any other, when there is room.
    error(helix.ask("POST", "/api/watch/renew", token=idle), 409, "watches_full")
    days.now += 7 * DAY + 60
    back = helix.ask("POST", "/api/watch/renew", token=idle)
    assert back.status_code == 200, back.text
    assert back.json()["watch"]["ended_because"] is None
    assert rows(lasting())["watch"] == 3


def test_visitors_at_once_take_only_one_place_each(
    lasting: Opener, services: Services, internet: Internet, days: Clock
) -> None:
    """Six visitors on two servers at the same moment, and two abandoned watches."""
    sites = [WatchSite(lasting(), services, max_watches=3) for _ in range(2)]
    heard, _ = sites[0].start(address(internet, 0), someone(0))
    sites[0].connect(heard)
    idle = [sites[0].start(address(internet, n), someone(n))[0] for n in (1, 2)]
    days.now += 8 * DAY
    asked = [address(internet, 10 + n) for n in range(6)]
    for number, site in enumerate(asked):  # so that the limit of checks at once plays no part
        sites[0].ask("POST", "/api/check", {"address": site}, visitor=someone(50 + number))
    start = threading.Barrier(6)

    def go(number: int) -> int:
        start.wait()
        return int(sites[number % 2].watch(asked[number], someone(10 + number)).status_code)

    with ThreadPoolExecutor(6) as pool:
        assert Counter(pool.map(go, range(6))) == {201: 2, 409: 4}
    assert sites[0].read(heard)["state"] != "ended"
    assert [sites[0].read(token)["ended_because"] for token in idle] == ["place", "place"]


def test_nobody_loses_a_place_for_a_watch_that_does_not_start(
    lasting: Opener, services: Services, internet: Internet, days: Clock
) -> None:
    helix = WatchSite(lasting(), services, max_watches=3)
    tokens = [helix.start(internet.site(f"shop.example/{n}"), someone(n))[0] for n in range(3)]
    days.now += 8 * DAY
    error(helix.watch(internet.site("shop.example/4"), someone(4)), 409, "site_watches_full")
    fewer = WatchSite(lasting(), services, max_watches=1)
    error(fewer.watch(address(internet, 1), someone(5)), 409, "watches_full")
    assert [helix.read(token)["ended_because"] for token in tokens] == [None] * 3


def test_a_database_from_an_older_build(
    lasting: Opener, services: Services, internet: Internet
) -> None:
    """The table `watch` as the first build of watching made it."""
    store = lasting()
    old: Statement = (
        "CREATE TABLE watch (id TEXT PRIMARY KEY, token_hash TEXT NOT NULL UNIQUE,"
        " address TEXT NOT NULL, host TEXT NOT NULL, created_at REAL NOT NULL,"
        " expires_at REAL NOT NULL, end_told INTEGER NOT NULL DEFAULT 0, ended_by TEXT,"
        " next_due REAL NOT NULL, lease_until REAL NOT NULL DEFAULT 0, lease_holder TEXT,"
        " checked_at REAL, last_result TEXT)",
        (),
    )
    store.ask(old)
    helix = WatchSite(lasting(), services)
    token, _ = helix.start(internet.site("shop.example/"))
    due_now(helix)
    assert helix.tick().json()["checked"] == 1
    assert helix.read(token)["state"] == "working"
    again = WatchSite(lasting(), services)
    assert again.read(token)["state"] == "working"


@pytest.mark.parametrize("tries", [1, 2])
def test_an_alert_claims_two_tries_only_after_two_tries(tries: int) -> None:
    """Silence is called broken after one long wait, in the second round."""
    seen: Any = {"verdict": "broken", "summary": "No answer", "next_step": None, "tries": tries}
    seen["checked_at"] = "2027-01-02T19:00:40+00:00"
    assert ("in two tries" in opened("shop.example", seen, "page").text) is (tries == 2)


def test_a_clock_that_was_ahead_for_a_moment_stops_no_watch(
    watcher: WatchSite, internet: Internet, days: Clock
) -> None:
    token, _ = watcher.start(internet.site("shop.example/"))
    days.now += 30 * DAY
    watcher.tick()
    days.now -= 30 * DAY - HALF_HOUR
    assert watcher.tick().json()["checked"] == 1
    assert watcher.read(token)["state"] == "working"


@pytest.mark.parametrize(
    "change",
    [
        ("https://", "https://discord.com@evil.example/"),
        ("https://", "https://evil.example\\@"),
        ("https://", "http://"),
        ("https://", "//"),
        ("https://", "https:/"),
        ("https://", "HTTPS://"),
        ("discord.com", "discord.com:443"),
        ("discord.com", "discord.com:22"),
        ("discord.com", "discord.com."),
        ("discord.com", "discord\u3002com"),
        ("discord.com", "disc\u043erd.com"),
        ("discord.com", "discord.com.evil.example"),
        ("discord.com", "evil-discord.com"),
        ("discord.com", "discord.com%2f.evil.example"),
        ("/api/webhooks/", "/api/webhooks/../../"),
        ("/api/webhooks/", "/api//webhooks/"),
        ("/api/webhooks/", "/api/webhooks%2f"),
        ("/api/webhooks/", "/api/webhooks/%2e%2e/"),
        ("/api/webhooks/", "/api/webhooks/\r\nHost: evil.example\r\n"),
        ("/api/webhooks/1", "/api/webhooks/\u0661"),
        ("planted_", "planted/"),
        ("planted_", "planted\n"),
        ("planted_", "planted\x00"),
    ],
)
def test_no_trick_in_a_webhook(
    watcher: WatchSite, internet: Internet, change: tuple[str, str]
) -> None:
    token, _ = watcher.start(internet.site("shop.example/"))
    typed = DISCORD.replace(*change, 1)
    assert typed != DISCORD
    error(watcher.add_channel(token, "discord", typed), 422, "webhook_not_valid")
    assert watcher.services.hosts == []


@pytest.mark.parametrize(
    "end",
    ["?wait=true", "#x", "/", "/github", "/../1", "%0d%0aX: y", "\r\nX: y", "\u2028x", "a" * 9000],
)
def test_nothing_after_a_webhook(watcher: WatchSite, internet: Internet, end: str) -> None:
    token, _ = watcher.start(internet.site("shop.example/"))
    error(watcher.add_channel(token, "discord", DISCORD + end), 422, "webhook_not_valid")
    assert watcher.services.hosts == []


@pytest.mark.parametrize("status", [404, 410])
def test_ntfy_never_says_that_a_topic_is_gone(
    watcher: WatchSite, internet: Internet, services: Services, days: Clock, status: int
) -> None:
    """A topic needs no making, so this is a fault at ntfy. It must not end the alerts for good."""
    token, _ = watcher.start(internet.site("shop.example/"))
    watcher.connect(token)
    services.status = status
    found = error(watcher.add_channel(token), 502, "channel_refused")
    assert found["message"] == "ntfy did not take the message. Try again in a few minutes."
    internet.site("shop.example/", 500)
    days.now += HALF_HOUR
    assert watcher.tick().json()["sent"] == 0
    assert watcher.read(token)["channels"][0]["state"] == "active"
    services.status = 200
    days.now += HALF_HOUR
    assert watcher.tick().json()["sent"] == 1
