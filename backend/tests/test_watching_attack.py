"""What an attacker, a curious visitor or bad luck can do to watching. Each was a defect once, or
was tried and held."""

from __future__ import annotations

from typing import Any

import pytest

from helix.store import StoreDown
from tests.conftest import Internet, Opener
from tests.test_api import error
from tests.test_watching import rows
from tests.watching import DISCORD, Services, WatchSite

DOWN = b'{"status": "down", "checks": {"database": "down"}}'
JSON = {"Content-Type": "application/json"}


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
