"""Every limit of the plan, alone and with many requests at the same moment."""

from __future__ import annotations

import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from helix import checks
from helix.engine import DEFAULT_CONTROL_URLS, Hosted
from helix.limits import PLACE_SECONDS
from helix.store import SqliteStore, StopGapStore, Store, StoreDown
from tests.conftest import CONTACT, SALT, Clock, Internet, Site
from tests.test_api import error


def someone(number: int) -> str:
    return f"81.{number // 250}.69.{number % 250}"


def address(internet: Internet, number: int) -> str:
    """A site of its own on a server of its own."""
    return internet.site(f"s{number}.example/", ips=(f"93.184.{number // 250}.{number % 250}",))


def codes(responses: list[Any]) -> Counter[str]:
    return Counter(
        "ok" if r.status_code == 200 else str(r.json()["error"]["code"]) for r in responses
    )


def test_a_visitor_gets_10_checks_in_10_minutes(
    helix: Site, internet: Internet, clock: Clock
) -> None:
    left = [helix.check(address(internet, n)).json()["remaining"] for n in range(10)]
    assert [r["ten_minutes"] for r in left] == list(range(9, -1, -1))
    found = error(helix.check(address(internet, 10)), 429, "visitor_limit")
    assert found["retry_after_seconds"] == 600
    assert helix.check(address(internet, 10), someone(1)).status_code == 200
    clock.now += 599
    error(helix.check(address(internet, 10)), 429, "visitor_limit")
    clock.now += 2
    assert helix.check(address(internet, 10)).status_code == 200


def test_a_visitor_gets_30_checks_in_a_day(helix: Site, internet: Internet, clock: Clock) -> None:
    for number in range(30):
        assert helix.check(address(internet, number)).status_code == 200
        clock.now += 61
    found = error(helix.check(address(internet, 30)), 429, "visitor_limit")
    assert "24 hours" in found["message"]
    assert found["retry_after_seconds"] == pytest.approx(86400 - 30 * 61, abs=1)
    clock.now += 86400 - 30 * 61 + 1
    assert helix.check(address(internet, 30)).status_code == 200


def test_a_refused_address_counts_too(helix: Site, internet: Internet) -> None:
    for _ in range(10):
        error(helix.check("http://localhost/"), 422, "address_not_allowed")
    error(helix.check("http://localhost/"), 429, "visitor_limit")
    error(helix.check(address(internet, 1)), 429, "visitor_limit")


@pytest.mark.parametrize(
    ("one", "other", "same"),
    [
        ("2a02:6b8:1:2::1", "2a02:6b8:1:2:ffff::9", True),  # one connection owns all of these
        ("2a02:6b8:1:2::1", "2a02:6b8:1:3::1", True),  # and can have all of these for nothing
        ("2a02:6b8:1:2::1", "2a02:6b8:2:2::1", False),
        ("81.2.69.160", "::ffff:81.2.69.160", True),
        ("81.2.69.160", "81.2.69.161", False),
    ],
)
def test_who_counts_as_one_visitor(
    helix: Site, internet: Internet, one: str, other: str, same: bool
) -> None:
    helix.check(address(internet, 1), one)
    left = helix.check(address(internet, 2), other).json()["remaining"]["ten_minutes"]
    assert left == (8 if same else 9)


def test_a_site_is_checked_6_times_in_10_minutes(
    helix: Site, internet: Internet, clock: Clock
) -> None:
    site = internet.site("shop.example/")
    for number in range(6):
        assert helix.check(f"{site}{number}", someone(number)).status_code == 200
    # Written differently it is still the same site.
    for same in (f"{site}7", "http://SHOP.example./8", "http://shop.example:80/9"):
        found = error(helix.check(same, someone(9)), 429, "site_limit")
        assert found["retry_after_seconds"] == 600
    assert len(internet.server.requests) == 6
    clock.now += 601
    assert helix.check(f"{site}7", someone(9)).status_code == 200


def test_a_second_try_is_not_a_second_check(helix: Site, internet: Internet) -> None:
    site = internet.site("shop.example/", 500)
    for number in range(6):
        # Not remembered, because each has a path of its own.
        internet.site(f"shop.example/{number}", 500)
        assert helix.check(f"{site}{number}", someone(number)).json()["result"]["tries"] == 2


def test_a_redirect_does_not_get_around_the_limit_for_a_site(
    helix: Site, internet: Internet
) -> None:
    target = internet.site("victim.example/", ips=("93.184.9.9",))
    for number in range(7):
        address(internet, number)
        internet.site(f"s{number}.example/", 302, {"Location": target}, ips=(f"93.184.0.{number}",))
    for number in range(6):
        assert helix.check(f"http://s{number}.example/", someone(number)).status_code == 200
    error(helix.check("http://s6.example/", someone(6)), 429, "site_limit")
    seen = [host for host, _, _ in internet.server.requests]
    assert seen.count("victim.example") == 6


def test_a_server_is_asked_30_times_in_10_minutes(helix: Site, internet: Internet) -> None:
    for number in range(31):
        # The crowded server is one of two addresses, and not always the first.
        ips = ("93.184.1.1", f"93.184.2.{number}")
        internet.site(f"s{number}.example/", ips=ips if number % 2 else ips[::-1])
    for number in range(30):
        assert helix.check(f"http://s{number}.example/", someone(number)).status_code == 200
    error(helix.check("http://s30.example/", someone(30)), 429, "site_limit")
    assert len(internet.server.requests) == 30


def test_everyone_gets_300_checks_in_a_day(helix: Site, internet: Internet, clock: Clock) -> None:
    for number in range(300):
        assert helix.check(address(internet, number), someone(number)).status_code == 200
        clock.now += 10
    found = error(helix.check(address(internet, 300), someone(300)), 429, "daily_limit")
    assert found["retry_after_seconds"] == pytest.approx(86400 - 3000, abs=1)
    assert len(internet.server.requests) == 300


def test_5_checks_at_once(helix: Site, internet: Internet) -> None:
    internet.server.go_on.clear()
    with ThreadPoolExecutor(5) as pool:
        running = [pool.submit(helix.check, address(internet, n), someone(n)) for n in range(5)]
        for _ in range(5):
            assert internet.server.arrived.acquire(timeout=5)
        found = error(helix.check(address(internet, 5), someone(5)), 503, "busy")
        assert found["retry_after_seconds"] <= 10
        internet.server.go_on.set()
        assert all(r.result().status_code == 200 for r in running)
    assert helix.check(address(internet, 5), someone(5)).status_code == 200


def test_a_place_is_given_back_after_every_ending(
    helix: Site, internet: Internet, monkeypatch: pytest.MonkeyPatch
) -> None:
    internet.names["inside.example"] = ["10.0.0.7"]
    for number in range(6):
        error(helix.check("http://inside.example/", someone(number)), 422, "address_not_allowed")

    def crash(typed: str, hosted: Hosted) -> None:
        hosted.vet_url(typed)
        raise RuntimeError

    with monkeypatch.context() as patch:
        patch.setattr(checks, "check_address", crash)
        for number in range(6):
            error(helix.check(f"http://x{number}.example/", someone(number)), 503, "unavailable")
    assert helix.check(address(internet, 1)).status_code == 200


def test_a_lost_place_frees_itself(
    helix: Site, internet: Internet, store: Store, monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> None:
    def gone(*args: object) -> None:
        raise StoreDown("planted")

    with monkeypatch.context() as patch:
        patch.setattr(store, "finish", gone)  # as when the platform ends the process
        for number in range(5):
            assert helix.check(address(internet, number), someone(number)).status_code == 200
    error(helix.check(address(internet, 5), someone(5)), 503, "busy")
    clock.now += PLACE_SECONDS + 1
    assert helix.check(address(internet, 5), someone(5)).status_code == 200
    longest = Hosted(contact=CONTACT).wake_seconds_in_total
    assert longest + 30 < PLACE_SECONDS


class Spoiled(StopGapStore):
    """Works until the given question, then never again."""

    def __init__(self, good: int) -> None:
        super().__init__()
        self.good = good

    def _run(self, statements: Any) -> Any:
        self.good -= 1
        if self.good < 0:
            raise StoreDown("planted")
        return super()._run(statements)


@pytest.mark.parametrize("good", [0, 1, 2, 3])
def test_counters_that_fail_on_the_way_refuse_the_check(internet: Internet, good: int) -> None:
    helix = Site(Spoiled(good))
    error(helix.check(internet.site("shop.example/")), 503, "unavailable")
    assert internet.server.requests == []


@pytest.mark.parametrize("good", [4, 5, 6])
def test_counters_that_fail_at_a_redirect_end_the_check(internet: Internet, good: int) -> None:
    internet.site("other.example/", ips=("93.184.8.8",))
    site = internet.site("shop.example/", 302, {"Location": "http://other.example/"})
    error(Site(Spoiled(good)).check(site), 503, "unavailable")
    assert [host for host, _, _ in internet.server.requests] == ["shop.example"]


def test_a_result_is_not_lost_when_the_counters_fail_after_the_check(internet: Internet) -> None:
    response = Site(Spoiled(4)).check(internet.site("shop.example/"))
    assert response.json()["result"]["verdict"] == "working"


def test_the_same_address_gets_the_same_result_for_60_seconds(
    helix: Site, internet: Internet, clock: Clock
) -> None:
    site = internet.site("shop.example/", 500)
    first = helix.check(site).json()
    internet.site("shop.example/", 200)
    clock.now += 59
    for same in (site, "http://SHOP.example", f"{site}#part"):
        again = helix.check(same, someone(1)).json()
        assert again["reused"] is True
        assert again["result"] == first["result"]  # with the time of the real check
    assert len(internet.server.requests) == 2  # one check, tried twice
    clock.now += 2
    later = helix.check(site, someone(1)).json()
    assert (later["reused"], later["result"]["verdict"]) == (False, "working")


def test_another_page_of_the_site_never_gets_the_wrong_result(
    helix: Site, internet: Internet
) -> None:
    site = internet.site("shop.example/")
    internet.site("shop.example/missing", 404)
    assert helix.check(f"{site}missing?token=abc").json()["result"]["verdict"] == "broken"
    other = helix.check(site, someone(1)).json()
    assert (other["reused"], other["result"]["verdict"]) == (False, "working")


def test_reused_results_cost_the_visitor_and_nobody_else(helix: Site, internet: Internet) -> None:
    site = internet.site("shop.example/")
    for number in range(10):
        response = helix.check(site)
        assert response.json()["remaining"]["ten_minutes"] == 9 - number
    error(helix.check(site), 429, "visitor_limit")
    for number in range(5):  # the site itself was only asked once so far
        assert helix.check(f"{site}{number}", someone(1)).status_code == 200


def test_helix_testing_its_own_network_is_not_counted(helix: Site, internet: Internet) -> None:
    for url in DEFAULT_CONTROL_URLS:
        internet.names[url.split("/")[2]] = ["93.184.7.7"]
    for number in range(8):  # names that do not exist, so the control addresses are asked
        response = helix.check(f"http://gone{number}.example/", someone(number))
        assert response.status_code == 200
        assert internet.lookups.count("www.gstatic.com") == number + 1


# All at once. Two apps share one file of counters, as two server processes share a database.


@pytest.fixture
def two(internet: Internet, tmp_path: Path) -> list[Site]:
    return [Site(SqliteStore(str(tmp_path / "counters.db"))) for _ in range(2)]


def all_at_once(two: list[Site], asked: list[tuple[str, str]]) -> Counter[str]:
    start = threading.Barrier(len(asked))

    def ask(number: int) -> Any:
        start.wait()
        return two[number % 2].check(*asked[number])

    with ThreadPoolExecutor(len(asked)) as pool:
        return codes(list(pool.map(ask, range(len(asked)))))


@pytest.fixture
def no_places(monkeypatch: pytest.MonkeyPatch) -> None:
    """Room for all, so that the other limits are what decides."""
    monkeypatch.setattr("helix.limits.AT_ONCE", 1000)
    monkeypatch.setattr("helix.limits.VISITOR_AT_ONCE", 1000)


@pytest.mark.usefixtures("no_places")
def test_at_once_a_visitor_gets_10(two: list[Site], internet: Internet) -> None:
    asked = [(address(internet, n), someone(1)) for n in range(24)]
    assert all_at_once(two, asked) == {"ok": 10, "visitor_limit": 14}
    assert len(internet.server.requests) == 10


@pytest.mark.usefixtures("no_places")
def test_at_once_a_site_gets_6(two: list[Site], internet: Internet) -> None:
    site = internet.site("shop.example/")
    asked = [(f"{site}{n}", someone(n)) for n in range(24)]
    assert all_at_once(two, asked) == {"ok": 6, "site_limit": 18}
    assert len(internet.server.requests) == 6


@pytest.mark.usefixtures("no_places")
def test_at_once_a_server_gets_30(two: list[Site], internet: Internet) -> None:
    asked = [(internet.site(f"s{n}.example/"), someone(n)) for n in range(36)]
    assert all_at_once(two, asked) == {"ok": 30, "site_limit": 6}
    assert len(internet.server.requests) == 30


@pytest.mark.usefixtures("no_places")
def test_at_once_everyone_gets_the_last_checks_of_the_day(
    two: list[Site], internet: Internet, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("helix.limits.EVERYONE_PER_DAY", 9)
    asked = [(address(internet, n), someone(n)) for n in range(24)]
    assert all_at_once(two, asked) == {"ok": 9, "daily_limit": 15}
    assert len(internet.server.requests) == 9


def test_at_once_there_are_5_places(two: list[Site], internet: Internet) -> None:
    internet.server.go_on.clear()
    asked = [(address(internet, n), someone(n)) for n in range(24)]

    def let_go() -> None:
        for _ in range(5):
            internet.server.arrived.acquire(timeout=5)
        time.sleep(0.5)  # a sixth would have arrived by now
        internet.server.go_on.set()

    threading.Thread(target=let_go).start()
    assert all_at_once(two, asked) == {"ok": 5, "busy": 19}
    assert len(internet.server.requests) == 5


def test_keys_are_not_the_things_they_count(helix: Site, internet: Internet, store: Store) -> None:
    helix.check(internet.site("shop.example/"), someone(1))
    assert isinstance(store, StopGapStore)
    keys = [str(row[0]) for row in store._run([("SELECT DISTINCT key FROM counter", ())])[0]]
    assert sorted(key.partition(":")[0] for key in keys) == ["everyone", "host", "ip", "visitor"]
    assert not any(SALT in k or someone(1) in k or "shop" in k or "93.184" in k for k in keys)


def test_at_once_a_visitor_gets_2_places(two: list[Site], internet: Internet) -> None:
    internet.server.go_on.clear()
    asked = [(address(internet, n), someone(1)) for n in range(8)]

    def let_go() -> None:
        for _ in range(2):
            internet.server.arrived.acquire(timeout=5)
        time.sleep(0.5)  # a third would have arrived by now
        internet.server.go_on.set()

    threading.Thread(target=let_go).start()
    assert all_at_once(two, asked) == {"ok": 2, "busy": 6}
    assert len(internet.server.requests) == 2
