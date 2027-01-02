"""The owner of a site can stop Helix, and nobody else can, in either direction."""

from __future__ import annotations

from typing import Any

import pytest

from helix.engine import Observation, probe
from helix.store import SqliteStore, StopGapStore
from tests.conftest import Internet, LocalServer, Site
from tests.test_api import Broken, error
from tests.test_limits import address, someone

FILE = "/.well-known/helix.txt"


@pytest.fixture(autouse=True)
def plain_http(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The real probe, except that the local server has no certificate. Notes what was asked."""
    asked: list[str] = []

    def without_tls(check: Any, hosted: Any) -> Observation:
        from dataclasses import replace

        asked.append(check.url)
        assert check.url.startswith("https://")
        return probe(replace(check, url=check.url.replace("https://", "http://", 1)), hosted)

    monkeypatch.setattr("helix.checks.probe", without_tls)
    return asked


def paths(server: LocalServer) -> list[str]:
    return [host + path for host, path, _ in server.requests]


def test_a_site_opts_out_and_in_again(
    helix: Site, internet: Internet, plain_http: list[str]
) -> None:
    site = internet.site("shop.example/")
    internet.site("www.shop.example/")
    assert helix.check(site).json()["result"]["verdict"] == "working"

    internet.site(f"shop.example{FILE}", body=b"# for Helix\r\n  Opt-Out \r\n")
    answer = helix.opt_out("Shop.Example.").json()
    assert set(answer) == {"host", "changed", "blocked", "message", "remaining"}
    assert (answer["host"], answer["changed"], answer["blocked"]) == ("shop.example", True, True)
    assert "Helix does not visit shop.example or any name below it." in answer["message"]
    assert plain_http == [f"https://shop.example{FILE}"]
    assert paths(internet.server) == ["shop.example/", f"shop.example{FILE}"]

    asked = len(internet.server.requests), len(internet.lookups)
    # Also the address whose result is still in memory.
    for blocked in (site, "http://www.shop.example/", "https://a.b.shop.example./x"):
        found = error(helix.check(blocked, someone(1)), 403, "opted_out")
        assert found["message"] == "The owner of this site has asked Helix not to visit it."
    assert (len(internet.server.requests), len(internet.lookups)) == asked

    internet.site(f"shop.example{FILE}", body=b"opt-in")
    answer = helix.opt_out("shop.example", someone(2)).json()
    assert (answer["changed"], answer["blocked"]) == (True, False)
    assert "may visit shop.example again" in answer["message"]
    assert helix.check(site, someone(2)).status_code == 200


def test_a_refused_check_of_a_blocked_site_counts(
    helix: Site, internet: Internet, store: StopGapStore
) -> None:
    store.set_blocked("shop.example", True, 0)
    for _ in range(10):
        error(helix.check("https://shop.example/"), 403, "opted_out")
    error(helix.check("https://shop.example/"), 429, "visitor_limit")
    assert internet.lookups == []


def test_a_redirect_to_a_blocked_site_is_not_followed(
    helix: Site, internet: Internet, store: StopGapStore
) -> None:
    store.set_blocked("victim.example", True, 0)
    target = internet.site("victim.example/")
    site = internet.site("shop.example/", 302, {"Location": target})
    error(helix.check(site), 403, "opted_out")
    assert paths(internet.server) == ["shop.example/"]
    assert "victim.example" not in internet.lookups


@pytest.mark.parametrize(
    ("status", "headers", "body", "words"),
    [
        (404, {}, b"opt-out", "does not exist"),
        (500, {}, b"opt-out", "status 500"),
        (403, {}, b"opt-out", "status 403"),
        (200, {}, b"", "neither"),
        (200, {}, b"do not opt-out", "neither"),
        (200, {}, b"opt-out\nopt-in", "both"),
        (200, {}, b"<!doctype html>\n<p>\nopt-out\n</p>", "web page"),
        (302, {"Location": "http://elsewhere.example/file"}, b"opt-out", "leads to another"),
        (301, {"Location": FILE}, b"opt-out", "leads to another"),
    ],
)
def test_any_other_answer_changes_nothing(
    helix: Site,
    internet: Internet,
    store: StopGapStore,
    status: int,
    headers: dict[str, str],
    body: bytes,
    words: str,
) -> None:
    internet.site("elsewhere.example/file", body=b"opt-out")
    internet.site(f"shop.example{FILE}", status, headers, body)
    store.set_blocked("closed.example", True, 0)
    internet.site(f"closed.example{FILE}", status, headers, body)
    for host, blocked in (("shop.example", False), ("closed.example", True)):
        answer = helix.opt_out(host).json()
        assert (answer["changed"], answer["blocked"]) == (False, blocked)
        assert words in answer["message"]
        assert "Nothing was changed." in answer["message"]
        assert store.blocked_by(host) == (host if blocked else None)
    # One request each, and none to where a redirect leads.
    assert paths(internet.server) == [f"shop.example{FILE}", f"closed.example{FILE}"]


def test_a_site_that_is_gone_changes_nothing(helix: Site, internet: Internet) -> None:
    answer = helix.opt_out("gone.example").json()
    assert (answer["changed"], answer["blocked"]) == (False, False)
    assert "could not be read" in answer["message"]


def test_a_name_below_cannot_lift_the_block_above(
    helix: Site, internet: Internet, store: StopGapStore
) -> None:
    store.set_blocked("shop.example", True, 0)
    internet.site(f"blog.shop.example{FILE}", body=b"opt-in")
    answer = helix.opt_out("blog.shop.example").json()
    assert answer["blocked"] is True
    assert "because shop.example is blocked" in answer["message"]


@pytest.mark.parametrize(
    "host",
    ["shop.example/other", "shop.example:8080", "http://shop.example", "a@shop.example",
     "shop.example?x", "shop.example#x", "shop.example\\x", "shop .example", "shop.example\r\nX: y",
     "shop.example%2fx", "localhost", "127.0.0.1", "2130706433", "127.1", "[::1]", "x.internal",
     "inside.example", "helix.example", "..", ".", "a..b", "\ud800.example", "x" * 300 + ".example",
     "shop.example\uff0fx"],
)  # fmt: skip
def test_nothing_but_the_one_file_can_be_asked_for(
    helix: Site, internet: Internet, host: str
) -> None:
    internet.site("shop.example/")
    internet.names["inside.example"] = ["10.0.0.7"]
    error(helix.opt_out(host), 422, "address_not_allowed")
    assert internet.server.requests == []


def test_the_same_limits_and_rules_apply(helix: Site, internet: Internet) -> None:
    internet.site(f"shop.example{FILE}", 404)
    for number in range(6):
        assert helix.opt_out("shop.example", someone(number)).status_code == 200
    error(helix.opt_out("shop.example", someone(7)), 429, "site_limit")
    error(helix.check("http://shop.example/", someone(7)), 429, "site_limit")
    left = helix.check(address(internet, 1), someone(7)).json()["remaining"]
    assert left["ten_minutes"] == 7  # refusals and both kinds of question count together
    for _ in range(10):
        helix.opt_out("localhost")
    error(helix.opt_out("localhost"), 429, "visitor_limit")
    assert len(internet.server.requests) == 7
    response = helix.client.post("/api/opt-out", json={"host": "shop.example"})
    error(response, 403, "cross_site")
    error(helix.opt_out(5, someone(8)), 400, "bad_request")


def test_paused_or_without_a_store(internet: Internet) -> None:
    internet.site(f"shop.example{FILE}", body=b"opt-out")
    error(Site(Broken(), paused=True).opt_out("shop.example"), 503, "paused")
    error(Site(Broken()).opt_out("shop.example"), 503, "unavailable")
    assert internet.server.requests == []


def test_only_a_lasting_store_promises_to_remember(internet: Internet, tmp_path: Any) -> None:
    internet.site(f"shop.example{FILE}", body=b"opt-out")
    lasting = Site(SqliteStore(str(tmp_path / "x.db"))).opt_out("shop.example").json()
    assert "forget" not in lasting["message"]
    assert "forget" in Site(StopGapStore()).opt_out("shop.example").json()["message"]
