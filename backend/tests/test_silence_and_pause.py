"""A site that never answers, and a watch that its owner has paused."""

from __future__ import annotations

import threading
from functools import partial
from typing import Any

import pytest

from helix import engine, tick
from helix.api import main
from helix.watches import DAY
from tests.conftest import Clock, Internet, Opener
from tests.test_api import error
from tests.test_limits import address, someone
from tests.test_tick import due_now, health
from tests.test_watching import rows
from tests.watching import Services, WatchSite

HALF_HOUR = 1800


@pytest.fixture
def impatient(internet: Internet, monkeypatch: pytest.MonkeyPatch) -> None:
    """Helix waits 0.2 seconds for an answer, or 0.5 for a site that was silent before. Its own
    network works."""
    monkeypatch.setattr(
        main,
        "Hosted",
        partial(engine.Hosted, retry_pause=0, seconds_per_try=0.2, wake_seconds_per_try=0.5),
    )
    control = internet.site("control.example/", ips=("1.0.0.1",))
    monkeypatch.setattr("helix_watcher.web.DEFAULT_CONTROL_URLS", (control,))


def test_silence_in_two_rounds_is_broken(
    impatient: None, lasting: Opener, services: Services, internet: Internet, days: Clock
) -> None:
    helix = WatchSite(lasting(), services)
    token, public_id = helix.start(internet.site("shop.example/"))
    helix.connect(token)

    def a_round(silent: bool) -> str:
        days.now += HALF_HOUR
        internet.server.silent = {"shop.example"} if silent else set()
        assert helix.tick().json()["checked"] == 1
        return str(helix.status(public_id)["state"])

    assert a_round(True) == "could_not_check"
    assert a_round(False) == "working"
    assert a_round(True) == "could_not_check"  # not two in a row
    assert services.alerts() == []
    assert a_round(True) == "broken"
    assert services.alerts() == ["shop.example is broken."]
    assert (
        "The site took the request and did not answer, in two checks one after the other, "
        "about 30 minutes apart. The second time Helix waited" in services.texts[-1]
    )
    result = helix.read(token)["last_result"]
    assert result["cause"]["name"] == "timeout"
    assert "cannot be seen from outside" in result["cause"]["basis"]
    assert a_round(True) == "broken"
    assert a_round(False) == "working"
    assert services.alerts() == ["shop.example is broken.", "shop.example works again."]
    (incident,) = helix.status(public_id)["incidents"]
    assert [event["kind"] for event in incident["events"]] == ["opened", "recovered"]


def test_a_site_that_is_slow_to_wake_works(
    impatient: None, lasting: Opener, services: Services, internet: Internet, days: Clock
) -> None:
    helix = WatchSite(lasting(), services)
    token, _ = helix.start(internet.site("shop.example/"))
    helix.connect(token)
    internet.server.slow = {"shop.example": 0.35}
    for _ in range(3):  # asleep again each time nobody has come for a while
        days.now += HALF_HOUR
        helix.tick()
        assert helix.read(token)["state"] == "could_not_check"
        days.now += HALF_HOUR
        internet.server.requests.clear()
        helix.tick()
        found = helix.read(token)
        assert found["state"] == "working"
        assert "slow to start" in found["last_result"]["note"]
        assert len(internet.server.requests) == 1
    assert found["incidents"] == []
    assert services.alerts() == []


def test_long_waits_that_do_not_fit_stay_due(
    impatient: None, lasting: Opener, services: Services, internet: Internet, days: Clock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    helix = WatchSite(lasting(), services)
    tokens = [helix.start(address(internet, n), someone(n))[0] for n in range(6)]
    for token in tokens:
        helix.connect(token)
    hosts = {f"s{n}.example" for n in range(5)}
    internet.server.silent = set(hosts)
    days.now += HALF_HOUR
    assert helix.tick().json()["checked"] == 6

    def states() -> list[str]:
        return [helix.read(token)["state"] for token in tokens]

    # Time for two long waits only. The site that answers is not held up by them.
    monkeypatch.setattr(tick, "CLAIM_UNTIL", 0.3)
    monkeypatch.setattr(tick, "GATHER_SECONDS", 0)
    days.now += HALF_HOUR
    assert helix.tick().json()["checked"] == 3
    assert sorted(states()) == ["broken"] * 2 + ["could_not_check"] * 3 + ["working"]
    assert len(services.alerts()) == 2
    # The others come first now, although their silence is more than an hour ago.
    days.now += 40 * 60
    internet.server.requests.clear()
    helix.tick()
    waited_for = {host for host, _, _ in internet.server.requests} & hosts
    assert len(waited_for) == 2
    assert states().count("broken") + states().count("no_data") == 5
    assert len(services.alerts()) == 4
    days.now += 40 * 60
    helix.tick()
    assert len(services.alerts()) == 5


def test_no_more_than_2_long_waits_at_once(
    impatient: None, lasting: Opener, services: Services, internet: Internet, days: Clock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    helix = WatchSite(lasting(), services)
    for number in range(5):
        helix.start(address(internet, number), someone(number))
    internet.server.silent = {f"s{n}.example" for n in range(5)}
    days.now += HALF_HOUR
    helix.tick()
    running, most = 0, 0
    lock = threading.Lock()
    check = engine.check_address

    def counted(*args: Any, **options: Any) -> Any:
        nonlocal running, most
        assert options["patient"]
        with lock:
            running += 1
            most = max(most, running)
        try:
            return check(*args, **options)
        finally:
            with lock:
                running -= 1

    monkeypatch.setattr(tick, "check_address", counted)
    days.now += HALF_HOUR
    assert helix.tick().json()["checked"] == 5
    assert most == 2


def test_a_round_that_is_cut_short_breaks_nothing(
    impatient: None, lasting: Opener, services: Services, internet: Internet, days: Clock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    helix = WatchSite(lasting(), services)
    token, _ = helix.start(internet.site("shop.example/"))
    helix.connect(token)
    internet.server.silent = {"shop.example"}
    days.now += HALF_HOUR
    helix.tick()
    days.now += HALF_HOUR
    monkeypatch.setattr(tick, "STOP_AT", 0.1)
    monkeypatch.setattr(tick, "GATHER_SECONDS", 0)
    assert helix.tick().json()["checked"] == 0
    assert helix.read(token)["incidents"] == []
    assert services.alerts() == []


def test_silence_long_ago_does_not_count(
    impatient: None, lasting: Opener, services: Services, internet: Internet, days: Clock
) -> None:
    helix = WatchSite(lasting(), services)
    internet.server.silent = {"shop.example"}
    token, _ = helix.start(internet.site("shop.example/"))
    days.now += 2 * 3600  # rounds were missed in between
    helix.tick()
    assert helix.read(token)["state"] == "could_not_check"
    days.now += 15 * 60
    helix.tick()
    found = helix.read(token)
    assert found["state"] == "broken"
    assert "about 15 minutes apart" in found["last_result"]["summary"]


def test_the_instant_check_still_cannot_tell(
    impatient: None, lasting: Opener, services: Services, internet: Internet, days: Clock
) -> None:
    helix = WatchSite(lasting(), services)
    internet.server.silent = {"shop.example"}
    site = internet.site("shop.example/")
    for _ in range(2):
        answer = helix.ask("POST", "/api/check", {"address": site}).json()
        assert answer["result"]["verdict"] == "could not check"
        days.now += HALF_HOUR


# --- Pause -----------------------------------------------------------------------------------


def test_a_paused_watch_rests(
    watcher: WatchSite, internet: Internet, services: Services, days: Clock
) -> None:
    token, public_id = watcher.start(internet.site("shop.example/"))
    watcher.connect(token)
    ends = watcher.read(token)["ends_at"]
    days.now += HALF_HOUR
    found = watcher.ask("POST", "/api/watch/pause", token=token).json()["watch"]
    at = found["paused_at"]
    assert (found["state"], found["next_check_about"]) == ("paused", None)
    internet.server.requests.clear()
    internet.site("shop.example/", 500)
    for _ in range(3):
        days.now += HALF_HOUR
        assert watcher.tick().json()["checked"] == 0
    shown = watcher.status(public_id)
    assert (shown["state"], shown["paused_at"]) == ("paused", at)
    again = watcher.ask("POST", "/api/watch/pause", token=token).json()["watch"]
    assert (again["paused_at"], again["ends_at"]) == (at, ends)
    assert internet.server.requests == []
    assert services.alerts() == []

    resumed = watcher.ask("POST", "/api/watch/resume", token=token).json()["watch"]
    assert resumed["paused_at"] is None
    assert resumed["state"] == "no_data"
    assert resumed["next_check_about"] is not None
    assert watcher.tick().json()["checked"] == 1
    assert services.alerts() == ["shop.example is broken."]


def test_pausing_and_resuming_makes_no_extra_checks(watcher: WatchSite, internet: Internet) -> None:
    token, _ = watcher.start(internet.site("shop.example/"))
    for _ in range(3):
        watcher.ask("POST", "/api/watch/pause", token=token)
        watcher.ask("POST", "/api/watch/resume", token=token)
        assert watcher.tick().json()["checked"] == 0


def test_pausing_takes_back_what_was_not_sent(
    watcher: WatchSite, internet: Internet, services: Services, days: Clock, lasting: Opener
) -> None:
    token, _ = watcher.start(internet.site("shop.example/"))
    watcher.connect(token)
    other, _ = watcher.start(internet.site("other.example/"))
    watcher.connect(other)
    services.status = 503
    internet.site("shop.example/", 500)
    internet.site("other.example/", 500)
    due_now(watcher)
    watcher.tick()
    assert rows(lasting())["outbox"] == 2
    watcher.ask("POST", "/api/watch/pause", token=token)
    assert rows(lasting())["outbox"] == 1
    services.status = 200
    services.posts.clear()
    days.now += HALF_HOUR
    watcher.tick()
    assert services.alerts() == ["other.example is broken."]


def test_pausing_during_a_check(
    watcher: WatchSite, internet: Internet, services: Services, monkeypatch: pytest.MonkeyPatch
) -> None:
    token, _ = watcher.start(internet.site("shop.example/"))
    watcher.connect(token)
    internet.site("shop.example/", 500)
    due_now(watcher)
    check = engine.check_address

    def meanwhile(*args: object, **options: object) -> object:
        watcher.ask("POST", "/api/watch/pause", token=token)
        return check(*args, **options)  # type: ignore[arg-type]

    monkeypatch.setattr(tick, "check_address", meanwhile)
    watcher.tick()
    found = watcher.read(token)
    assert (found["state"], found["incidents"]) == ("paused", [])
    assert services.alerts() == []


def test_a_paused_watch_keeps_its_place_and_its_end(
    lasting: Opener, services: Services, internet: Internet, days: Clock
) -> None:
    helix = WatchSite(lasting(), services, max_watches=1)
    token, _ = helix.start(internet.site("shop.example/"))
    helix.ask("POST", "/api/watch/pause", token=token)
    error(helix.watch(address(internet, 1), someone(1)), 409, "watches_full")
    days.now += 91 * DAY
    assert helix.read(token)["state"] == "ended"
    for action in ("pause", "resume"):
        error(helix.ask("POST", f"/api/watch/{action}", token=token), 409, "watch_ended")
    helix.start(address(internet, 1), someone(1))


def test_who_may_pause_and_resume(watcher: WatchSite, internet: Internet) -> None:
    token, public_id = watcher.start(internet.site("shop.example/"))
    for action in ("pause", "resume"):
        for wrong in (None, public_id, "0" * 64):
            answer = watcher.ask("POST", f"/api/watch/{action}", token=wrong)
            error(answer, 404, "link_not_valid")
    watcher.ask("POST", "/api/watch/pause", token=token)
    watcher.watching._store.set_blocked("shop.example", True, 1.0)
    error(watcher.ask("POST", "/api/watch/resume", token=token), 403, "opted_out")


def test_health_does_not_wait_for_a_paused_watch(
    watcher: WatchSite, internet: Internet, services: Services, days: Clock, lasting: Opener
) -> None:
    token, _ = watcher.start(internet.site("shop.example/"))
    watcher.ask("POST", "/api/watch/pause", token=token)
    days.now += 80 * 60
    assert health(lasting, services).status_code == 200
