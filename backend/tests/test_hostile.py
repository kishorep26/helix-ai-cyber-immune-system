"""What a hostile visitor tried against the limits, the opt-out and the address of Helix itself."""

from __future__ import annotations

import time
from collections.abc import Iterator, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from typing import Any

import pytest

from helix.settings import Settings
from helix.store import Statement, StopGapStore, StoreDown
from tests.conftest import CONTACT, SALT, Clock, Internet, Site
from tests.test_api import error
from tests.test_limits import address, someone

VICTIM = "93.184.9.9"


@contextmanager
def waiting(
    helix: Site, internet: Internet, asked: Sequence[tuple[str, str]]
) -> Iterator[list[Future[Any]]]:
    """Checks that have arrived at their site and get no answer until the end."""
    internet.server.go_on.clear()
    with ThreadPoolExecutor(len(asked)) as pool:
        running = [pool.submit(helix.check, *question) for question in asked]
        try:
            for _ in asked:
                assert internet.server.arrived.acquire(timeout=5)
            yield running
        finally:
            internet.server.go_on.set()


# --- Holding the places ----------------------------------------------------------------------


def test_one_visitor_cannot_hold_all_places(helix: Site, internet: Internet) -> None:
    mine = [(address(internet, n), someone(1)) for n in range(2)]
    with waiting(helix, internet, mine):
        found = error(helix.check(address(internet, 2), someone(1)), 503, "busy")
        assert "2 checks from your network" in found["message"]
        internet.server.go_on.set()
        assert helix.check(address(internet, 3), someone(2)).status_code == 200
    assert helix.check(address(internet, 2), someone(1)).status_code == 200


def sleeper(internet: Internet, number: int) -> str:
    return internet.site(f"s{number}.onrender.com/", ips=(f"93.184.3.{number}",))


def test_sleeping_sites_leave_places_for_the_others(helix: Site, internet: Internet) -> None:
    """They may take two minutes each, five times as long as any other."""
    with waiting(helix, internet, [(sleeper(internet, n), someone(n)) for n in range(2)]):
        found = error(helix.check(sleeper(internet, 2), someone(2)), 503, "busy")
        assert "Render" in found["message"]
        internet.server.go_on.set()
        assert helix.check(address(internet, 3), someone(2)).status_code == 200


def test_one_visitor_waits_for_one_sleeping_site(helix: Site, internet: Internet) -> None:
    with waiting(helix, internet, [(sleeper(internet, 0), someone(1))]):
        error(helix.check(sleeper(internet, 1), someone(1)), 503, "busy")
        internet.server.go_on.set()
        assert helix.check(sleeper(internet, 2), someone(2)).status_code == 200


def test_a_refusal_for_want_of_a_place_uses_up_nothing_of_the_day(
    helix: Site, internet: Internet, store: StopGapStore
) -> None:
    def day() -> Any:
        return store._run([("SELECT count(*) FROM counter WHERE key = 'everyone'", ())])[0][0][0]

    with waiting(helix, internet, [(address(internet, n), someone(1)) for n in range(2)]):
        for _ in range(5):
            error(helix.check(address(internet, 3), someone(1)), 503, "busy")
        assert day() == 2


def test_a_place_is_not_lost_with_the_answer_of_the_store(internet: Internet) -> None:
    class Lossy(StopGapStore):
        """Counts, and then the connection breaks before anybody hears about it."""

        def _run(self, statements: Sequence[Statement]) -> Any:
            rows = super()._run(statements)
            if any(value == "everyone" for _, values in statements for value in values):
                raise StoreDown("planted")
            return rows

    store = Lossy()
    error(Site(store).check(internet.site("shop.example/")), 503, "unavailable")
    assert internet.server.requests == []
    left = store._run([("SELECT count(*) FROM counter WHERE key LIKE 'place%'", ())])
    assert left == [[(0,)]]


# --- One person as many visitors -------------------------------------------------------------


def test_a_block_of_ipv6_addresses_is_one_visitor(helix: Site, internet: Internet) -> None:
    """A tunnel with 65,536 networks of its own costs nothing."""
    for number in range(10):
        helix.check("http://localhost/", f"2001:470:1:{number:x}::1")
    error(helix.check("http://localhost/", "2001:470:1:ffff::1"), 429, "visitor_limit")
    error(helix.check("http://localhost/", "2001:470:2:1::1"), 422, "address_not_allowed")


# --- A name server that answers differently every time -----------------------------------------


def flip(internet: Internet, host: str, *answers: tuple[str, ...]) -> str:
    """A site whose name leads somewhere else with every lookup; the last answer stays."""
    url = internet.site(f"{host}/", 500)
    internet.names["also." + host] = [ip for ips in answers for ip in ips]  # can be connected to
    internet.turns[host] = [list(ips) for ips in answers]
    return url


def test_the_server_that_is_counted_is_the_one_that_is_asked(
    helix: Site, internet: Internet
) -> None:
    for number in range(40):
        url = flip(internet, f"s{number}.example", (f"93.184.5.{number}",), (VICTIM,))
        helix.check(url, someone(number))
    assert internet.connections.count(VICTIM) <= 30


def test_each_name_is_looked_up_once_for_each_connection(helix: Site, internet: Internet) -> None:
    assert helix.check(internet.site("shop.example/")).status_code == 200
    assert internet.lookups == ["shop.example"]


# --- Work without a check --------------------------------------------------------------------


def test_who_is_over_the_limit_costs_nothing_more(internet: Internet, clock: Clock) -> None:
    class Counting(StopGapStore):
        asked = 0

        def _run(self, statements: Sequence[Statement]) -> Any:
            self.asked += 1
            return super()._run(statements)

    store = Counting()
    helix = Site(store)
    for _ in range(10):
        helix.check("http://localhost/")
    first = error(helix.check("http://localhost/"), 429, "visitor_limit")
    before = store.asked
    for _ in range(20):
        assert error(helix.check("http://localhost/"), 429, "visitor_limit") == first
    assert store.asked == before
    error(helix.check("http://localhost/", someone(2)), 422, "address_not_allowed")
    clock.now += 601
    error(helix.check("http://localhost/"), 422, "address_not_allowed")


@pytest.mark.parametrize("path", ["check", "opt_out"])
def test_a_long_international_name_is_cheap(helix: Site, path: str) -> None:
    name = "".join(chr(0x4E00 + n) for n in range(4000)) + ".example"
    start = time.process_time()
    error(getattr(helix, path)(name), 422, "address_not_allowed")
    assert time.process_time() - start < 0.2


# --- Stay away means every spelling ----------------------------------------------------------


@pytest.mark.parametrize(
    "typed",
    [
        "https://stra\u00dfe.example/",
        "STRASSE.stra\u00dfe.EXAMPLE",
        "http://xn--strae-oqa.example./a",
        "https://XN--STRAE-OQA.example:443",
        "https://www.stra\u00dfe\u3002example/",
    ],
)
def test_every_spelling_of_a_blocked_name_is_blocked(
    helix: Site, internet: Internet, store: StopGapStore, typed: str
) -> None:
    store.set_blocked("xn--strae-oqa.example", True, 0)
    error(helix.check(typed), 403, "opted_out")
    assert internet.lookups == []


def test_the_owner_of_an_international_name_can_block_it(helix: Site, internet: Internet) -> None:
    found = helix.opt_out("stra\u00dfe.example").json()
    assert found["host"] == "xn--strae-oqa.example"  # and not strasse.example
    assert internet.lookups == ["xn--strae-oqa.example"]


# --- Helix itself ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "own",
    [
        "helix-tau-taupe.vercel.app",
        "helix-abc123xyz-kishores-projects.vercel.app",  # this deployment
        "helix-zzz999zzz-kishores-projects.vercel.app",  # an older one
        "helix-git-some-branch-kishores-projects.vercel.app",
        "helix-kishores-projects.vercel.app",
        "helix-somebody-kishores-projects.vercel.app",
    ],
)
def test_no_name_of_any_deployment_is_checked(internet: Internet, own: str) -> None:
    settings = Settings.from_env(
        {
            "HELIX_CONTACT": "https://helix-tau-taupe.vercel.app/about-checks",
            "HELIX_SALT": SALT,
            "HELIX_STORE": "memory",
            "HELIX_ALLOW_STOPGAP_STORE": "true",
            "VERCEL_URL": "helix-abc123xyz-kishores-projects.vercel.app",
        }
    )
    site = Site(StopGapStore(), contact=settings.contact, own_hosts=settings.own_hosts)
    error(site.check(f"https://{own}/"), 422, "address_not_allowed")
    assert internet.lookups == []
    brickdb = internet.site("brickdb-abc123xyz-kishores-projects.vercel.app/")
    assert site.check(brickdb).status_code == 200


# --- The request itself ----------------------------------------------------------------------


def test_odd_requests(helix: Site) -> None:
    client = helix.client
    headers = {"X-Helix-Client": "web", "X-Forwarded-For": someone(1)}
    for path in ("/api/check/", "/api/about/"):
        answer = client.post(path, headers=headers, follow_redirects=False)
        error(answer, 404, "not_found")
    deep = b'{"address":' + b"[" * 15_000 + b"]" * 15_000 + b"}"
    digits = b'{"address":' + b"9" * 20_000 + b"}"
    utf16 = '{"address": "http://localhost/"}'.encode("utf-16")
    for body, status in ((deep, 400), (digits, 400), (b"\xff\xfe", 400), (utf16, 422)):
        assert client.post("/api/check", content=body, headers=headers).status_code == status


@pytest.mark.parametrize("extra", ["\u202e", "\u200b", "\x85", "\u2028", "\ufeff", "\ud83d"])
def test_invisible_characters_are_refused_and_not_repeated(helix: Site, extra: str) -> None:
    for answer in (
        helix.check(f"https://shop{extra}.example/"),
        helix.opt_out(f"a{extra}b.example"),
    ):
        found = error(answer, 422, "address_not_allowed")
        assert found["message"].isascii()


def test_about_names_the_limits_on_places_and_whether_an_opt_out_lasts(
    helix: Site, tmp_path: Any
) -> None:
    about = helix.client.get("/api/about").json()
    assert about["limits"]["visitor_at_once"] == 2
    assert about["limits"]["sleeping_at_once"] == 2
    assert about["opt_out"]["lasting"] is False
    assert about["max_page_kilobytes"] == 256
    assert about["contact"] == CONTACT
