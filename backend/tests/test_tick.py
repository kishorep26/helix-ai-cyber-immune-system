"""One round of watching, also when two run at once or one is cut off."""

from __future__ import annotations

import json
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from helix import tick
from helix.engine import Hosted, check_address
from helix.store import Store, StoreDown
from helix.watches import ALERT_TRIES, DAY, LEASE_SECONDS
from tests.conftest import Clock, Internet, Opener
from tests.test_api import error
from tests.test_limits import address, someone
from tests.test_watching import rows
from tests.watching import DISCORD, KEY, SLACK, Services, WatchSite

HALF_HOUR = 1800


class Cut(BaseException):
    """The platform ends the process here."""


def cut(*args: object, **options: object) -> Any:
    raise Cut


def start_many(helix: WatchSite, internet: Internet, number: int) -> list[str]:
    """Watches on sites of their own, which are all due."""
    tokens = [helix.start(address(internet, n), someone(n))[0] for n in range(number)]
    due_now(helix)
    internet.server.requests.clear()
    return tokens


def due_now(helix: WatchSite) -> None:
    helix.watching._store.ask(("UPDATE watch SET next_due = 0", ()))


def asked(internet: Internet) -> Counter[str]:
    return Counter(host for host, _, _ in internet.server.requests)


# --- Who may start one -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "header",
    [None, "", "Bearer", "Bearer ", "Bearer x", "bearer planted", "Basic abc", "Bearer \u00e9"],
)
def test_only_the_timer_may_tick(watcher: WatchSite, lasting: Opener, header: str | None) -> None:
    headers = {"ce-id": "schx_1"}
    if header is not None:
        headers["Authorization"] = header
    encoded = {name: value.encode("latin-1") for name, value in headers.items()}
    error(watcher.client.post("/api/tick", headers=encoded), 401, "not_allowed")  # type: ignore[arg-type]
    error(watcher.client.get("/api/tick"), 405, "bad_request")


@pytest.mark.parametrize("secret", ["", "short", "x" * 31])
def test_without_a_good_secret_nobody_may_tick(
    lasting: Opener, services: Services, secret: str
) -> None:
    helix = WatchSite(lasting(), services, cron_secret=secret)
    error(helix.tick(secret=secret), 401, "not_allowed")


def test_an_execution_has_an_id(watcher: WatchSite) -> None:
    for value in ("", "x" * 201):
        headers = {"Authorization": "Bearer planted-cron-secret-planted-cron-secret"}
        if value:
            headers["ce-id"] = value
        error(watcher.client.post("/api/tick", headers=headers), 400, "bad_request")


# --- Who is checked, and when ----------------------------------------------------------------


def test_a_round(watcher: WatchSite, internet: Internet) -> None:
    tokens = start_many(watcher, internet, 3)
    assert watcher.tick().json() == {"status": "done", "checked": 3, "sent": 0}
    assert set(asked(internet).values()) == {1}
    assert watcher.read(tokens[0])["state"] == "working"


def test_the_same_execution_twice_does_nothing(watcher: WatchSite, internet: Internet) -> None:
    start_many(watcher, internet, 2)
    assert watcher.tick("schx_same").json()["checked"] == 2
    due_now(watcher)
    assert watcher.tick("schx_same").json() == {"status": "repeat", "checked": 0, "sent": 0}
    assert sum(asked(internet).values()) == 2


def test_the_same_execution_twice_at_once(
    lasting: Opener, services: Services, internet: Internet
) -> None:
    sites = [WatchSite(lasting(), services) for _ in range(4)]
    start_many(sites[0], internet, 3)
    start = threading.Barrier(8)

    def go(number: int) -> str:
        start.wait()
        return str(sites[number % 4].tick("schx_same").json()["status"])

    with ThreadPoolExecutor(8) as pool:
        assert Counter(pool.map(go, range(8))) == {"done": 1, "repeat": 7}
    assert set(asked(internet).values()) == {1}


def test_rounds_at_once_never_check_a_watch_twice(
    lasting: Opener, services: Services, internet: Internet
) -> None:
    sites = [WatchSite(lasting(), services) for _ in range(3)]
    start_many(sites[0], internet, 24)
    start = threading.Barrier(3)

    def go(number: int) -> int:
        start.wait()
        return int(sites[number].tick().json()["checked"])

    with ThreadPoolExecutor(3) as pool:
        assert sum(pool.map(go, range(3))) == 24
    assert len(asked(internet)) == 24
    assert set(asked(internet).values()) == {1}


def test_missed_rounds_are_not_made_up_for(
    watcher: WatchSite, internet: Internet, days: Clock
) -> None:
    start_many(watcher, internet, 1)
    days.now += 5 * HALF_HOUR
    assert watcher.tick().json()["checked"] == 1
    days.now += 60  # several late ones arrive together
    assert watcher.tick().json()["checked"] == 0
    days.now += 15 * 60  # the least time between two that are on schedule
    assert watcher.tick().json()["checked"] == 1
    assert sum(asked(internet).values()) == 2


def test_who_watch_the_same_address_share_a_request(watcher: WatchSite, internet: Internet) -> None:
    site = internet.site("shop.example/")
    tokens = [watcher.start(site, someone(n))[0] for n in range(3)]
    due_now(watcher)
    internet.server.requests.clear()
    assert watcher.tick().json()["checked"] == 3
    assert len(internet.server.requests) == 1
    times = {watcher.read(token)["checked_at"] for token in tokens}
    assert len(times) == 1


def test_at_most_10_at_once(
    watcher: WatchSite, internet: Internet, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tick, "GATHER_SECONDS", 0)
    start_many(watcher, internet, 24)
    running, most = 0, 0
    lock = threading.Lock()
    check = check_address

    def counted(*args: Any, **options: Any) -> Any:
        nonlocal running, most
        with lock:
            running += 1
            most = max(most, running)
        time.sleep(0.05)
        try:
            return check(*args, **options)
        finally:
            with lock:
                running -= 1

    monkeypatch.setattr(tick, "check_address", counted)
    assert watcher.tick().json()["checked"] == 24
    assert most == 10


def test_no_new_work_after_the_first_part_of_a_round(
    watcher: WatchSite, internet: Internet, monkeypatch: pytest.MonkeyPatch
) -> None:
    start_many(watcher, internet, 24)
    check = check_address

    def slow(*args: Any, **options: Any) -> Any:
        time.sleep(0.5)
        return check(*args, **options)

    monkeypatch.setattr(tick, "check_address", slow)
    monkeypatch.setattr(tick, "CLAIM_UNTIL", 0.4)
    assert watcher.tick().json()["checked"] == 10
    monkeypatch.setattr(tick, "CLAIM_UNTIL", 120)
    assert watcher.tick().json()["checked"] == 14  # the rest was left due


def test_a_round_ends_in_time_and_the_rest_is_taken_later(
    watcher: WatchSite, internet: Internet, monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> None:
    start_many(watcher, internet, 3)
    check = check_address
    go_on = threading.Event()

    def one_hangs(address: str, *args: Any, **options: Any) -> Any:
        if "s1." in address:
            go_on.wait(10)
        return check(address, *args, **options)

    monkeypatch.setattr(tick, "check_address", one_hangs)
    monkeypatch.setattr(tick, "GATHER_SECONDS", 0.1)
    monkeypatch.setattr(tick, "STOP_AT", 0.8)
    began = time.monotonic()
    assert watcher.tick().json() == {"status": "done", "checked": 2, "sent": 0}
    assert time.monotonic() - began < 3
    go_on.set()
    monkeypatch.setattr(tick, "STOP_AT", 240)
    clock.now += 299
    assert watcher.tick().json()["checked"] == 0  # the lease still holds
    clock.now += 2
    assert watcher.tick().json()["checked"] == 1


def test_the_limits_of_a_round_fit_together() -> None:

    longest = Hosted(contact="https://helix.example/").wake_seconds_in_total
    assert (tick.AT_ONCE, tick.CLAIM_UNTIL, tick.STOP_AT, LEASE_SECONDS) == (10, 120, 240, 300)
    assert tick.CLAIM_UNTIL + longest <= tick.STOP_AT < LEASE_SECONDS


def test_the_platform_is_told_the_same() -> None:
    """The timer calls an address that exists, and the function may run longer than a round."""
    config = json.loads((Path(__file__).resolve().parents[2] / "vercel.json").read_text())
    assert config["schedules"] == {"tick": {"schedule": "*/30 * * * *", "path": "/api/tick"}}
    (function,) = config["services"]["api"]["functions"].values()
    assert tick.STOP_AT + 30 <= function["maxDuration"] <= 300


def test_one_fault_does_not_stop_the_others(
    watcher: WatchSite, internet: Internet, monkeypatch: pytest.MonkeyPatch
) -> None:
    start_many(watcher, internet, 3)
    check = check_address

    def faulty(address: str, *args: Any, **options: Any) -> Any:
        if "s1." in address:
            raise RuntimeError("planted")
        return check(address, *args, **options)

    monkeypatch.setattr(tick, "check_address", faulty)
    assert watcher.tick().json()["checked"] == 2


# --- What sites and their owners can do ------------------------------------------------------


def test_a_site_that_opts_out_is_left_alone(
    watcher: WatchSite, internet: Internet, services: Services
) -> None:
    token, public_id = watcher.start(internet.site("www.shop.example/"))
    watcher.connect(token)
    due_now(watcher)
    watcher.watching._store.set_blocked("shop.example", True, 1.0)
    internet.server.requests.clear()
    watcher.tick()
    watcher.tick()
    assert internet.server.requests == []
    found = watcher.read(token)
    assert (found["state"], found["ended_because"]) == ("ended", "opted_out")
    assert services.alerts() == ["Helix has stopped watching www.shop.example."]
    shown = watcher.status(public_id)
    assert shown["results"] == shown["incidents"] == shown["days"] == []
    error(watcher.ask("POST", "/api/watch/renew", token=token), 403, "opted_out")


def test_a_name_that_only_looks_like_the_one_that_opted_out(
    watcher: WatchSite, internet: Internet
) -> None:
    token, _ = watcher.start(internet.site("myshop.example/"))
    for host in ("shop.example", "yshop.example", "my_hop.example", "%"):
        watcher.watching._store.set_blocked(host, True, 1.0)
    due_now(watcher)
    assert watcher.tick().json()["checked"] == 1
    assert watcher.read(token)["state"] == "working"


def test_a_redirect_to_a_site_that_opted_out(watcher: WatchSite, internet: Internet) -> None:
    internet.site("other.example/")
    site = internet.site("shop.example/", 302, {"Location": "http://other.example/"})
    token, _ = watcher.start(site)
    due_now(watcher)
    watcher.watching._store.set_blocked("other.example", True, 1.0)
    internet.server.requests.clear()
    watcher.tick()
    assert asked(internet) == {"shop.example": 1}
    found = watcher.read(token)
    assert found["state"] == "could_not_check"
    assert found["incidents"] == []


@pytest.mark.parametrize("ips", [["10.0.0.7"], ["169.254.169.254"], ["93.184.215.14", "127.0.0.1"]])
def test_a_name_that_later_leads_inside(
    watcher: WatchSite, internet: Internet, ips: list[str]
) -> None:
    """The guard looks again in every round. Nothing that it refuses says where the name led."""
    token, _ = watcher.start(internet.site("shop.example/"))
    due_now(watcher)
    internet.names["shop.example"] = ips
    internet.connections.clear()
    watcher.tick()
    assert internet.connections == []
    found = watcher.ask("GET", "/api/watch", token=token)
    assert found.json()["watch"]["state"] == "could_not_check"
    for ip in ips:
        assert ip not in found.text


# --- Incidents and their alerts --------------------------------------------------------------


def test_the_life_of_an_incident(
    watcher: WatchSite, internet: Internet, services: Services, days: Clock
) -> None:
    site = internet.site("shop.example/")
    token, public_id = watcher.start(site)
    watcher.connect(token)
    down = {"Content-Type": "application/json"}

    def a_round(status: int, body: bytes = b"fine") -> dict[str, Any]:
        days.now += HALF_HOUR
        internet.site("shop.example/", status, down if b"{" in body else None, body)
        assert watcher.tick().json()["checked"] == 1
        return watcher.status(public_id)

    assert a_round(200)["incidents"] == []
    assert a_round(500)["state"] == "broken"
    a_round(500)
    a_round(503, b'{"checks": {"database": "down"}}')
    a_round(500)  # back to the first cause, which was already told
    unclear = a_round(403)
    assert unclear["state"] == "could_not_check"
    assert unclear["incidents"][0]["closed_at"] is None
    found = a_round(200)
    a_round(200)
    assert services.alerts() == [
        "shop.example is broken.",
        "shop.example is still broken, but for another reason now.",
        "shop.example works again.",
    ]
    assert found["state"] == "working"
    (incident,) = found["incidents"]
    assert incident["closed_at"] is not None
    assert [(e["kind"], e["cause"] and e["cause"]["name"]) for e in incident["events"]] == [
        ("opened", "unknown"),
        ("new_cause", "database_down"),
        ("recovered", None),
    ]
    assert incident["events"][-1]["at"] == incident["closed_at"]
    assert "2 hours and 30 minutes" in services.texts[-1]
    assert f"https://helix.example/status/{public_id}" in services.texts[1]
    day = {"working": 0, "broken": 0, "could_not_check": 0}
    for counts in watcher.status(public_id)["days"]:
        for name in day:
            day[name] += counts[name]
    assert day == {"working": 4, "broken": 4, "could_not_check": 1}

    a_round(500)
    assert len(watcher.status(public_id)["incidents"]) == 2


def test_a_site_that_works_every_other_time_stays_broken(
    watcher: WatchSite, internet: Internet, services: Services, monkeypatch: pytest.MonkeyPatch
) -> None:
    token, _ = watcher.start(internet.site("shop.example/", 500))
    due_now(watcher)
    check = check_address

    def flapping(*args: Any, **options: Any) -> Any:
        assert options["had_incident"] is True
        internet.site("shop.example/")

        def pause(_: float) -> None:
            internet.site("shop.example/", 500)

        return check(*args, **options, sleep=pause)

    monkeypatch.setattr(tick, "check_address", flapping)
    assert watcher.tick().json()["checked"] == 1
    assert watcher.read(token)["state"] == "broken"


def test_all_channels_hear_it_once(
    watcher: WatchSite, internet: Internet, services: Services
) -> None:
    token, _ = watcher.start(internet.site("shop.example/"))
    watcher.connect(token)
    watcher.connect(token, "discord", DISCORD)
    watcher.connect(token, "slack", SLACK)
    services.posts.clear()
    internet.site("shop.example/", 500)
    due_now(watcher)
    assert watcher.tick().json()["sent"] == 3
    watcher.tick()
    assert sorted(post.host for post in services.posts) == [
        "discord.com", "hooks.slack.com", "ntfy.sh",
    ]  # fmt: skip
    assert all(c["last_delivery_at"] for c in watcher.read(token)["channels"])


@pytest.mark.parametrize("status", [404, 410])
def test_a_channel_that_is_gone_is_turned_off(
    watcher: WatchSite, internet: Internet, services: Services, status: int
) -> None:
    token, _ = watcher.start(internet.site("shop.example/"))
    watcher.connect(token, "discord", DISCORD)
    watcher.connect(token)
    services.statuses["discord.com"] = status
    internet.site("shop.example/", 500)
    due_now(watcher)
    watcher.tick()
    discord, ntfy = watcher.read(token)["channels"]
    assert (discord["state"], ntfy["state"]) == ("off", "active")
    assert discord["last_failure_at"]
    before = len(services.posts)
    internet.site("shop.example/", 200)
    due_now(watcher)
    watcher.tick()
    assert [post.host for post in services.posts[before:]] == ["ntfy.sh"]


def test_a_key_that_is_gone_turns_the_channel_off(
    lasting: Opener, services: Services, internet: Internet
) -> None:
    helix = WatchSite(lasting(), services)
    token, _ = helix.start(internet.site("shop.example/"))
    helix.connect(token)
    services.posts.clear()
    internet.site("shop.example/", 500)
    due_now(helix)
    other = WatchSite(lasting(), services, channel_keys=(KEY.replace("c", "d"),))
    assert other.tick().json()["sent"] == 0
    assert other.read(token)["channels"][0]["state"] == "off"
    assert services.posts == []


def test_a_failed_delivery_is_tried_again_in_order_and_not_for_ever(
    watcher: WatchSite, internet: Internet, services: Services, days: Clock, lasting: Opener
) -> None:
    token, _ = watcher.start(internet.site("shop.example/"))
    watcher.connect(token)
    services.posts.clear()
    services.status = 503
    days.now += HALF_HOUR
    internet.site("shop.example/", 500)
    watcher.tick()
    watcher.tick()
    assert len(services.posts) == 1  # not twice within ten minutes
    days.now += HALF_HOUR
    internet.site("shop.example/", 200)
    watcher.tick()
    assert services.alerts() == ["shop.example is broken."] * 2  # the news waits behind it
    assert watcher.read(token)["channels"][0]["last_failure_at"]
    days.now += HALF_HOUR
    services.status = 200
    watcher.tick()
    assert services.alerts()[2:] == ["shop.example is broken.", "shop.example works again."]

    services.posts.clear()
    services.status = 429
    days.now += HALF_HOUR
    internet.site("shop.example/", 500)
    for _ in range(ALERT_TRIES + 3):
        watcher.tick()
        days.now += HALF_HOUR
    assert len(services.posts) == ALERT_TRIES
    assert rows(lasting())["outbox"] == 0
    assert watcher.read(token)["channels"][0]["state"] == "active"


def test_a_week_before_the_end(
    watcher: WatchSite, internet: Internet, services: Services, days: Clock
) -> None:
    token, _ = watcher.start(internet.site("shop.example/"))
    watcher.connect(token)
    days.now += 82 * DAY
    watcher.tick()
    assert services.alerts() == []
    days.now += 2 * DAY
    watcher.tick()
    days.now += DAY
    watcher.tick()
    (alert,) = services.alerts()
    assert alert.startswith("Helix will stop watching shop.example on ")
    watcher.ask("POST", "/api/watch/renew", token=token)
    days.now += 84 * DAY
    watcher.tick()
    assert len(services.alerts()) == 2


# --- Cut off at every point ------------------------------------------------------------------


@pytest.fixture
def broken(watcher: WatchSite, internet: Internet, services: Services) -> list[str]:
    """Three watches with a channel each, whose sites have just broken."""
    tokens = [watcher.start(address(internet, n), someone(n))[0] for n in range(3)]
    for token in tokens:
        watcher.connect(token)
    services.posts.clear()
    for n in range(3):
        internet.site(f"s{n}.example/", 500, ips=(f"93.184.0.{n}",))
    due_now(watcher)
    return tokens


EXPECTED = [f"s{n}.example is broken." for n in range(3)]


def later_rounds(watcher: WatchSite, clock: Clock) -> None:
    for seconds in (60, 241, HALF_HOUR, HALF_HOUR):
        clock.now += seconds
        assert watcher.tick().status_code == 200


@pytest.mark.parametrize(
    "where",
    ["_check_all", "_save", "_send_all", "_send"],
)
def test_a_round_that_is_cut_off_loses_no_alert_and_sends_none_twice(
    watcher: WatchSite,
    broken: list[str],
    services: Services,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
    where: str,
) -> None:
    ticker = watcher.watching._ticker
    with monkeypatch.context() as patch:
        patch.setattr(ticker, where, cut)
        with pytest.raises(Cut):
            ticker.tick("schx_cut")
    assert services.alerts() == []
    later_rounds(watcher, clock)
    assert sorted(services.alerts()) == EXPECTED


def test_a_round_that_is_cut_off_between_two_alerts(
    watcher: WatchSite,
    broken: list[str],
    services: Services,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ticker = watcher.watching._ticker
    send = ticker._send
    sent: list[int] = []
    lock = threading.Lock()

    def only_one(alert: Any) -> bool:
        with lock:
            if sent:
                raise Cut
            sent.append(alert.id)
            return send(alert)

    with monkeypatch.context() as patch:
        patch.setattr(ticker, "_send", only_one)
        with pytest.raises(Cut):
            ticker.tick("schx_cut")
    assert len(services.alerts()) == 1
    later_rounds(watcher, clock)
    assert sorted(services.alerts()) == EXPECTED


def test_rounds_at_once_send_each_alert_once(
    watcher: WatchSite, broken: list[str], lasting: Opener, services: Services
) -> None:
    others = [watcher, WatchSite(lasting(), services), WatchSite(lasting(), services)]
    start = threading.Barrier(3)

    def go(helix: WatchSite) -> Any:
        start.wait()
        return helix.tick().status_code

    with ThreadPoolExecutor(3) as pool:
        assert list(pool.map(go, others)) == [200] * 3
    assert sorted(services.alerts()) == EXPECTED


def test_a_store_that_is_down_for_a_moment_after_sending(
    watcher: WatchSite, broken: list[str], services: Services, clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    watches = watcher.watching._watches
    delivered = watches.delivered
    failed: list[int] = []

    def at_second_try(alert: Any, now: float) -> None:
        if alert.id not in failed:
            failed.append(alert.id)
            raise StoreDown("planted")
        delivered(alert, now)

    monkeypatch.setattr(watches, "delivered", at_second_try)
    watcher.tick()
    later_rounds(watcher, clock)
    assert sorted(services.alerts()) == EXPECTED


def test_results_that_cannot_be_saved_are_made_again(
    watcher: WatchSite, broken: list[str], services: Services, clock: Clock,
    monkeypatch: pytest.MonkeyPatch, lasting: Opener,
) -> None:  # fmt: skip
    def down(*args: object) -> None:
        raise StoreDown("planted")

    with monkeypatch.context() as patch:
        patch.setattr(watcher.watching._watches, "save", down)
        assert watcher.tick().json() == {"status": "done", "checked": 0, "sent": 0}
    assert rows(lasting())["incident"] == rows(lasting())["outbox"] == 0
    later_rounds(watcher, clock)
    assert sorted(services.alerts()) == EXPECTED


def test_a_half_written_transaction_leaves_nothing(
    watcher: WatchSite, broken: list[str], lasting: Opener
) -> None:
    store: Store = lasting()
    before = rows(store)
    store.ask(("CREATE TRIGGER planted BEFORE INSERT ON outbox BEGIN"
               " SELECT RAISE(ABORT, 'planted'); END", ()))  # fmt: skip
    assert watcher.tick().json()["checked"] == 0
    assert rows(store) == before  # no result and no incident without its alert


def test_a_watch_that_is_deleted_while_it_is_checked_stays_deleted(
    watcher: WatchSite, internet: Internet, lasting: Opener, monkeypatch: pytest.MonkeyPatch
) -> None:
    token, _ = watcher.start(internet.site("shop.example/"))
    watcher.connect(token)
    internet.site("shop.example/", 500)
    due_now(watcher)
    check = check_address

    def meanwhile(*args: Any, **options: Any) -> Any:
        assert watcher.ask("DELETE", "/api/watch", token=token).status_code == 200
        return check(*args, **options)

    monkeypatch.setattr(tick, "check_address", meanwhile)
    watcher.tick()
    assert not any(rows(lasting()).values())


def test_a_round_that_lost_its_lease_writes_nothing(
    watcher: WatchSite, internet: Internet, lasting: Opener, monkeypatch: pytest.MonkeyPatch
) -> None:
    token, _ = watcher.start(internet.site("shop.example/"))
    internet.site("shop.example/", 500)
    due_now(watcher)
    check = check_address

    def meanwhile(*args: Any, **options: Any) -> Any:
        lasting().ask(("UPDATE watch SET lease_holder = 'another'", ()))
        return check(*args, **options)

    monkeypatch.setattr(tick, "check_address", meanwhile)
    before = rows(lasting())
    watcher.tick()
    assert rows(lasting()) == before
    assert watcher.read(token)["state"] == "working"


# --- Old rows and health ---------------------------------------------------------------------


def test_old_rows_are_deleted(
    watcher: WatchSite, internet: Internet, days: Clock, lasting: Opener
) -> None:
    token, _ = watcher.start(internet.site("shop.example/", 500))
    days.now += HALF_HOUR
    internet.site("shop.example/", 200)
    watcher.tick()
    for _ in range(7):
        days.now += 60 * DAY
        watcher.ask("POST", "/api/watch/renew", token=token)
        watcher.tick()
    counts = rows(lasting(), "result", "day", "incident", "incident_event", "tick")
    assert counts == {"result": 2, "day": 2, "incident": 0, "incident_event": 0, "tick": 1}


def health(lasting: Opener, services: Services) -> Any:
    """Asked at a new server, which has no answer in its memory."""
    return WatchSite(lasting(), services).client.get("/api/health")


def test_health_fails_when_rounds_stop(
    watcher: WatchSite, internet: Internet, services: Services, days: Clock, lasting: Opener
) -> None:
    days.now += 10 * DAY
    assert health(lasting, services).status_code == 200  # nobody watches anything
    token, _ = watcher.start(internet.site("shop.example/"))
    days.now += 74 * 60
    assert health(lasting, services).status_code == 200  # the first round may still come
    days.now += 2 * 60
    error(health(lasting, services), 503, "watching_late")
    watcher.tick()
    assert health(lasting, services).status_code == 200
    days.now += 75 * 60
    assert health(lasting, services).status_code == 200
    days.now += 1
    error(health(lasting, services), 503, "watching_late")
    assert WatchSite(lasting(), services, paused=True).client.get("/api/health").json() == {
        "status": "paused"
    }
    watcher.ask("DELETE", "/api/watch", token=token)
    assert health(lasting, services).status_code == 200


def test_a_round_that_never_finished_does_not_count_for_health(
    watcher: WatchSite, internet: Internet, services: Services, days: Clock, lasting: Opener,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    watcher.start(internet.site("shop.example/"))
    days.now += 76 * 60
    with monkeypatch.context() as patch:
        patch.setattr(watcher.watching._ticker, "_send_all", cut)
        with pytest.raises(Cut):
            watcher.watching.tick("schx_cut")
    error(health(lasting, services), 503, "watching_late")
