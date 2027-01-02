"""What a visitor, a page and a stranger with bad intentions get back."""

from __future__ import annotations

import json
import sqlite3
import time
from datetime import datetime
from typing import Any

import pytest

from helix import checks
from helix.api.main import CLIENT_HEADER
from helix.store import Store, StoreDown
from tests.conftest import CONTACT, SALT, VISITOR, Internet, Site


def error(response: Any, status: int, code: str) -> dict[str, Any]:
    assert response.status_code == status, response.text
    body = response.json()
    assert set(body) == {"error"}
    found: dict[str, Any] = body["error"]
    assert set(found) == {"code", "message", "retry_at", "retry_after_seconds"}
    assert found["code"] == code
    assert found["message"].endswith(".")
    if found["retry_at"] is None:
        assert "Retry-After" not in response.headers
    else:
        assert int(response.headers["Retry-After"]) == found["retry_after_seconds"] >= 1
        assert datetime.fromisoformat(found["retry_at"]).timestamp() == pytest.approx(
            time.time() + found["retry_after_seconds"], abs=2
        )
    return found


def test_a_working_site(helix: Site, internet: Internet) -> None:
    response = helix.check(internet.site("shop.example/"))
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"result", "reused", "remaining"}
    assert body["result"]["verdict"] == "working"
    assert body["reused"] is False
    assert body["remaining"] == {"ten_minutes": 9, "day": 29}


def test_a_broken_site(helix: Site, internet: Internet) -> None:
    result = helix.check(internet.site("shop.example/", 500)).json()["result"]
    assert result["verdict"] == "broken"
    assert result["tries"] == 2


def test_a_site_whose_name_looks_like_a_key(helix: Site, internet: Internet) -> None:
    """Hosts give deployments such names, and the engine hides them in what it returns."""
    host = "shop-4f7a9c2b1-somebodys-projects-with-long-names.vercel.app"
    response = helix.check(internet.site(f"{host}/"))
    assert response.status_code == 200
    assert response.json()["result"]["verdict"] == "working"


@pytest.mark.parametrize(
    "address",
    ["http://localhost/", "127.1", "http://[::1]/", "ftp://a.example/", "a b",
     "https://x:y@a.example", "http://inside.example/", "https://helix.example/", "https://alias.example/",
     "\ud800", "x" * 5000],
)  # fmt: skip
def test_an_address_that_is_not_public(
    store: Store, internet: Internet, address: str, capsys: pytest.CaptureFixture[str]
) -> None:
    internet.names["inside.example"] = ["10.0.0.7"]
    helix = Site(store, own_hosts=("alias.example",))
    found = error(helix.check(address), 422, "address_not_allowed")
    assert internet.server.requests == []
    for text in (json.dumps(found), capsys.readouterr().out):
        assert "10.0.0.7" not in text
        assert "inside.example" not in text


@pytest.mark.parametrize(
    "body",
    [b"", b"null", b"[]", b"{}", b'{"address": 5}', b'{"address": " "}', b"[" * 30_000, b"\xff",
     b'{"address": null}', b"x" * 40_000],
)  # fmt: skip
def test_a_bad_request(helix: Site, body: bytes) -> None:
    headers = {CLIENT_HEADER: "web", "X-Forwarded-For": VISITOR}
    error(helix.client.post("/api/check", content=body, headers=headers), 400, "bad_request")


def test_the_longest_address_fits_in_a_request(helix: Site, internet: Internet) -> None:
    address = internet.site("shop.example/") + "é" * 600
    assert helix.check(address).status_code == 200


def test_another_site_cannot_start_a_check(helix: Site, internet: Internet) -> None:
    address = internet.site("shop.example/")
    # What a form or a script on another page can send without asking.
    response = helix.client.post(
        "/api/check", content=json.dumps({"address": address}), headers={"Origin": "https://evil"}
    )
    error(response, 403, "cross_site")
    # And when it asks whether it may send the header, nobody says yes.
    asked = helix.client.options(
        "/api/check",
        headers={
            "Origin": "https://evil",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": CLIENT_HEADER,
        },
    )
    assert asked.status_code == 405
    assert not [name for name in asked.headers if name.startswith("access-control")]
    assert internet.lookups == []


def test_other_addresses_and_methods(helix: Site) -> None:
    error(helix.client.get("/api/nothing"), 404, "not_found")
    error(helix.client.get("/docs"), 404, "not_found")
    error(helix.client.get("/openapi.json"), 404, "not_found")
    response = helix.client.get("/api/check")
    error(response, 405, "bad_request")
    assert response.headers["Allow"] == "POST"


class Broken(Store):
    def _run(self, statements: object) -> Any:
        raise StoreDown("planted")


def test_the_off_switch_does_no_work(internet: Internet) -> None:
    helix = Site(Broken(), paused=True)  # any use of the counters would be an error
    error(helix.check(internet.site("shop.example/")), 503, "paused")
    error(helix.client.post("/api/check"), 503, "paused")
    assert helix.client.get("/api/health").json() == {"status": "paused"}
    assert internet.lookups == []
    assert internet.server.requests == []


def test_without_counters_every_check_is_refused(internet: Internet) -> None:
    helix = Site(Broken())
    error(helix.check(internet.site("shop.example/")), 503, "unavailable")
    error(helix.check("http://localhost/"), 503, "unavailable")
    error(helix.client.get("/api/health"), 503, "unavailable")
    assert internet.lookups == []
    assert internet.server.requests == []


def test_an_unknown_visitor_is_refused(helix: Site, internet: Internet) -> None:
    address = internet.site("shop.example/")
    for forwarded in ("", "unknown", "1.2.3.4, 5.6.7.8", "evil'--"):
        error(helix.check(address, forwarded), 503, "unavailable")
    headers = [(CLIENT_HEADER, "web"), ("X-Forwarded-For", VISITOR), ("X-Forwarded-For", "1.2.3.4")]
    twice = helix.client.post("/api/check", json={"address": address}, headers=headers)
    error(twice, 503, "unavailable")
    assert internet.server.requests == []


def test_health(helix: Site, store: Store, monkeypatch: pytest.MonkeyPatch) -> None:
    assert helix.client.get("/api/health").json() == {"status": "ok"}
    # A flood of health checks does not become a flood of writes.
    monkeypatch.setattr(store, "_run", Broken()._run)
    assert helix.client.get("/api/health").status_code == 200


def test_about_says_what_is_true(helix: Site, internet: Internet) -> None:
    response = helix.client.get("/api/about")
    about = response.json()
    helix.check(internet.site("shop.example/"))
    assert about["user_agent"] == internet.server.requests[0][2]
    assert about["contact"] == CONTACT
    assert about["limits"] == {
        "visitor_per_10_minutes": 10,
        "visitor_per_day": 30,
        "site_per_10_minutes": 6,
        "server_per_10_minutes": 30,
        "everyone_per_day": 300,
        "at_once": 5,
        "visitor_at_once": 2,
        "sleeping_at_once": 2,
        "same_result_for_seconds": 60,
    }
    assert about["region"] is None
    assert about["opt_out"]["path"] == "/.well-known/helix.txt"
    assert about["opt_out"]["stay_away_line"] == "opt-out"
    assert about["opt_out"]["come_back_line"] == "opt-in"
    assert "opt-out" in about["opt_out"]["rule"]
    assert "s-maxage" in response.headers["Cache-Control"]


def test_every_response_is_protected(
    helix: Site, internet: Internet, monkeypatch: pytest.MonkeyPatch
) -> None:
    responses = [
        helix.check(internet.site("shop.example/")),
        helix.check("http://localhost/"),
        helix.client.get("/api/health"),
        helix.client.get("/api/about"),
        helix.client.get("/nothing"),
        helix.client.get("/api/check"),
    ]

    def crash(*args: object) -> None:
        raise RuntimeError("planted-message")

    monkeypatch.setattr(checks, "check_address", crash)
    responses.append(helix.check("http://other.example/"))
    error(responses[-1], 503, "unavailable")
    for response in responses:
        assert response.headers["Content-Type"] == "application/json"
        assert response.headers["X-Content-Type-Options"] == "nosniff"
        assert "default-src 'none'" in response.headers["Content-Security-Policy"]
        assert response.headers["Referrer-Policy"] == "no-referrer"
        assert response.headers["X-Frame-Options"] == "DENY"
        assert "Set-Cookie" not in response.headers
    assert responses[0].headers["Cache-Control"] == "no-store"


def test_nothing_secret_leaves_or_stays(
    internet: Internet, store: Store, capsys: pytest.CaptureFixture[str]
) -> None:
    """Planted in every place: cookies, body, headers, the address, redirects, and a crash."""
    helix = Site(store, turso_token="planted-turso", region="iad1")
    page = (
        b"planted-body <script>alert(1)</script> token=planted-in-body "
        b"Cannot connect to database: password=planted-password"
    )
    hostile = {
        "Set-Cookie": "sid=planted-cookie",
        "Server": "<img src=x onerror=alert(1)>",
        "X-Secret": "planted-header",
    }
    addresses = [
        internet.site("broken.example/", 500, hostile, page) + "?q=planted-query&planted-bare",
        internet.site("moved.example/", 302, {"Location": "/?code=planted-to"}) + "#planted",
        "http://gone.example/?q=planted-query",
        "http://localhost/?q=planted-query",
        "http://user:planted-login@shop.example/",
        "planted<script>alert(1)</script>",
    ]  # fmt: skip
    texts = []
    for address in [*addresses, *addresses[:3]]:  # the last three are reused results
        response = helix.check(address, **{"Cookie": "a=planted-visitor-cookie"})
        texts += [response.text, str(response.headers)]
    assert json.loads(texts[-2])["reused"] is True
    logged = capsys.readouterr().out
    assert "broken.example" in logged
    for line in logged.splitlines():
        assert json.loads(line)["event"]
    connection: sqlite3.Connection = store._connection  # type: ignore[attr-defined]
    kept = "\n".join(connection.iterdump())
    assert "broken.example" in kept
    for text in (*texts, logged, kept):
        for secret in ("planted", VISITOR, SALT, "alert(1)</script>"):
            assert secret not in text
    for text in texts:
        assert "<" not in text


def test_hostile_text_comes_back_as_text(helix: Site, internet: Internet) -> None:
    address = internet.site("shop.example/<script>alert(1)</script>")
    response = helix.check(address)
    assert "<" not in response.text
    assert "script" in response.json()["result"]["address"]
    assert response.headers["Content-Type"] == "application/json"


def test_a_crash_says_where_and_nothing_more(
    helix: Site, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def crash(*args: object) -> None:
        raise RuntimeError("planted-message")

    monkeypatch.setattr(checks, "check_address", crash)
    response = helix.check("http://shop.example/")
    captured = capsys.readouterr()
    fault = next(f for f in map(json.loads, captured.out.splitlines()) if f["event"] == "fault")
    assert fault["error"] == "RuntimeError"
    assert fault["where"].startswith("test_api.py:")
    assert "planted" not in captured.out + captured.err + response.text
