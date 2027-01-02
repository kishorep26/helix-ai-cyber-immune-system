"""Starting, showing, renewing and deleting a watch, and its channels."""

from __future__ import annotations

import hashlib
import hmac
import json
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any

import pytest

from helix.settings import SettingsError
from helix.store import StopGapStore, Store, StoreDown
from helix.watches import DAY
from tests.conftest import Clock, Internet, Opener, Site
from tests.test_api import error
from tests.test_limits import address, someone
from tests.watching import DISCORD, DISCORD_TOKEN, SLACK, Services, WatchSite

TABLES = ("watch", "result", "day", "incident", "incident_event", "channel", "outbox")


def rows(store: Store, *tables: str) -> dict[str, int]:
    counts = store.ask(*((f"SELECT count(*) FROM {table}", ()) for table in tables or TABLES))
    return {
        table: int(found[0][0] or 0) for table, found in zip(tables or TABLES, counts, strict=True)
    }


def everything(store: Store) -> str:
    """All that is written down, as text."""
    names = store.ask(("SELECT name FROM sqlite_master WHERE type = 'table'", ()))[0]
    return repr(store.ask(*((f"SELECT * FROM {name}", ()) for (name,) in names)))


def seconds(time: str) -> float:
    return datetime.fromisoformat(time).timestamp()


def test_starting_a_watch(watcher: WatchSite, internet: Internet, lasting: Opener) -> None:
    response = watcher.watch(internet.site("shop.example/cart"))
    assert response.status_code == 201
    body = response.json()
    assert set(body) == {"token", "watch"}
    assert len(body["token"]) == 64  # 256 bits
    found = body["watch"]
    assert len(found["public_id"]) == 32  # 128 bits
    assert found["public_id"] not in body["token"]
    assert (found["host"], found["state"]) == ("shop.example", "working")
    assert found["address"] == "http://shop.example/cart"
    assert found["last_result"]["verdict"] == "working"
    assert found["channels"] == found["incidents"] == []
    assert seconds(found["ends_at"]) - seconds(found["started_at"]) == 90 * DAY
    assert seconds(found["data_deleted_at"]) - seconds(found["ends_at"]) == 30 * DAY
    assert watcher.read(body["token"]) == found
    written = everything(lasting())
    assert body["token"] not in written
    assert hashlib.sha256(body["token"].encode()).hexdigest() in written


def test_the_check_on_the_page_before_is_used_again(watcher: WatchSite, internet: Internet) -> None:
    site = internet.site("shop.example/")
    watcher.ask("POST", "/api/check", {"address": site})
    watcher.start(site)
    assert len(internet.server.requests) == 1


def test_a_broken_site_can_be_watched_and_has_an_incident(
    watcher: WatchSite, internet: Internet
) -> None:
    token, _ = watcher.start(internet.site("shop.example/", 500))
    found = watcher.read(token)
    assert found["state"] == "broken"
    assert found["incidents"][0]["events"][0]["kind"] == "opened"


@pytest.mark.parametrize(
    "typed",
    ["http://localhost/", "127.1", "http://[::1]/", "ftp://a.example/", "https://x:y@a.example",
     "https://helix.example/", "https://helix.example/status/x", "http://inside.example/",
     "http://shop.example:8080/", "x" * 5000],
)  # fmt: skip
def test_no_watch_for_what_helix_does_not_check(
    watcher: WatchSite, internet: Internet, lasting: Opener, typed: str
) -> None:
    internet.names["inside.example"] = ["10.0.0.7"]
    error(watcher.watch(typed), 422, "address_not_allowed")
    assert internet.server.requests == []
    assert "'watch'" not in everything(lasting()) or rows(lasting())["watch"] == 0


@pytest.mark.parametrize(
    "path", ["/?key=planted", "/?planted", "/reset/planted0planted0planted0planted0planted0p"]
)
def test_no_watch_for_an_address_that_may_hold_a_secret(
    watcher: WatchSite, internet: Internet, lasting: Opener, path: str
) -> None:
    site = internet.site("shop.example/")
    error(watcher.watch(site.rstrip("/") + path), 422, "address_has_secret")
    assert internet.server.requests == []
    assert "planted" not in everything(lasting())


def test_a_long_host_name_is_no_secret(watcher: WatchSite, internet: Internet) -> None:
    host = "shop-4f7a9c2b1-somebodys-projects-with-long-names.vercel.app"
    _, public_id = watcher.start(internet.site(f"{host}/"))
    assert watcher.status(public_id)["host"] == host


def test_no_watch_for_a_site_that_opted_out(watcher: WatchSite, internet: Internet) -> None:
    site = internet.site("www.shop.example/")
    watcher.watching._store.set_blocked("shop.example", True, 1.0)
    error(watcher.watch(site), 403, "opted_out")
    assert internet.server.requests == []


def test_a_visitor_starts_3_watches_a_day(
    watcher: WatchSite, internet: Internet, days: Clock
) -> None:
    for number in range(3):
        watcher.start(address(internet, number))
    found = error(watcher.watch(address(internet, 3)), 429, "watch_limit")
    assert found["retry_after_seconds"] == DAY
    watcher.start(address(internet, 3), someone(1))
    days.now += DAY + 1
    watcher.start(address(internet, 4))


def test_a_site_gets_3_watches(watcher: WatchSite, internet: Internet) -> None:
    for number in range(3):
        watcher.start(internet.site(f"shop.example/{number}"), someone(number))
    found = watcher.watch(internet.site("shop.example/3"), someone(3))
    error(found, 409, "site_watches_full")
    watcher.start(internet.site("www.shop.example/"), someone(3))


def test_the_cap_holds_when_many_start_at_once(
    lasting: Opener, services: Services, internet: Internet
) -> None:
    """Four servers, and twelve visitors at the same moment for the last two places."""
    sites = [WatchSite(lasting(), services, max_watches=4) for _ in range(4)]
    for number in range(2):
        sites[0].start(address(internet, number), someone(number))
    asked = [address(internet, 10 + number) for number in range(12)]
    for number, site in enumerate(asked):  # so that the limit of checks at once plays no part
        sites[0].ask("POST", "/api/check", {"address": site}, visitor=someone(50 + number))
    start = threading.Barrier(12)

    def go(number: int) -> str:
        start.wait()
        response = sites[number % 4].watch(asked[number], someone(10 + number))
        return "ok" if response.status_code == 201 else str(response.json()["error"]["code"])

    with ThreadPoolExecutor(12) as pool:
        assert Counter(pool.map(go, range(12))) == {"ok": 2, "watches_full": 10}
    counts = rows(lasting())
    assert counts["watch"] == counts["result"] == 4


def test_losing_the_last_place_costs_no_watch_of_the_day(
    watcher: WatchSite, internet: Internet, monkeypatch: pytest.MonkeyPatch
) -> None:
    site = address(internet, 1)
    with monkeypatch.context() as patch:
        patch.setattr(watcher.watching._watches, "add", lambda *args: False)
        for _ in range(4):
            error(watcher.watch(site), 503, "unavailable")
    watcher.start(site)


def test_a_full_helix_says_so_before_it_checks(
    lasting: Opener, services: Services, internet: Internet
) -> None:
    helix = WatchSite(lasting(), services, max_watches=0)
    found = error(helix.watch(internet.site("shop.example/")), 409, "watches_full")
    assert "run Helix yourself" in found["message"]
    assert internet.server.requests == []


@pytest.mark.parametrize("token", [None, "", "x", "0" * 64, "0" * 63, "0" * 64 + "\n", "0" * 9999])
def test_a_wrong_token_opens_nothing(watcher: WatchSite, token: str | None) -> None:
    for method, path in (
        ("GET", "/api/watch"), ("DELETE", "/api/watch"), ("POST", "/api/watch/renew"),
        ("POST", "/api/watch/token"), ("POST", "/api/watch/channels/x/code"),
        ("DELETE", "/api/watch/channels/x"),
    ):  # fmt: skip
        if token and token.endswith("\n"):
            continue
        error(watcher.ask(method, path, token=token), 404, "link_not_valid")
    error(watcher.add_channel(token or "", "ntfy"), 404, "link_not_valid")
    error(watcher.confirm(token or "", "x", "123456"), 404, "link_not_valid")


def test_the_token_works_only_in_its_header(watcher: WatchSite, internet: Internet) -> None:
    token, public_id = watcher.start(internet.site("shop.example/"))
    for path in (f"/api/watch?token={token}", f"/api/watch?x-helix-token={token}"):
        error(watcher.ask("GET", path), 404, "link_not_valid")
    error(watcher.ask("GET", f"/api/watch/{token}"), 404, "not_found")
    error(watcher.ask("GET", f"/api/status/{token}"), 404, "not_found")
    error(watcher.ask("GET", "/api/watch", token=public_id), 404, "link_not_valid")


def test_comparing_tokens_tells_nothing(
    watcher: WatchSite, internet: Internet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The store only ever sees a hash, which a guess cannot steer, and the last comparison takes
    the same time wherever the difference is."""
    token, _ = watcher.start(internet.site("shop.example/"))
    asked: list[Any] = []
    compared: list[tuple[str, str]] = []
    find = watcher.watching._watches.find
    compare = hmac.compare_digest

    def note_find(token_hash: str) -> tuple[str, str] | None:
        asked.append(token_hash)
        return find(token_hash)

    def note_compare(a: str, b: str) -> bool:
        compared.append((a, b))
        return compare(a, b)

    monkeypatch.setattr(watcher.watching._watches, "find", note_find)
    monkeypatch.setattr(hmac, "compare_digest", note_compare)
    near = token[:-1] + ("0" if token[-1] != "0" else "1")
    error(watcher.ask("GET", "/api/watch", token=near), 404, "link_not_valid")
    assert asked == [hashlib.sha256(near.encode()).hexdigest()]
    assert compared == []
    watcher.read(token)
    assert compared == [(asked[1], asked[1])]


def test_looking_changes_nothing(watcher: WatchSite, internet: Internet, lasting: Opener) -> None:
    token, public_id = watcher.start(internet.site("shop.example/"))
    before = everything(lasting())
    for _ in range(2):
        watcher.read(token)
        watcher.status(public_id)
    assert everything(lasting()) == before


def test_replacing_the_link(watcher: WatchSite, internet: Internet) -> None:
    token, public_id = watcher.start(internet.site("shop.example/"))
    response = watcher.ask("POST", "/api/watch/token", token=token)
    new = response.json()["token"]
    assert response.json() == {"token": new}
    assert len(new) == 64
    assert new != token
    error(watcher.ask("GET", "/api/watch", token=token), 404, "link_not_valid")
    assert watcher.read(new)["public_id"] == public_id


def test_deleting_everything(watcher: WatchSite, internet: Internet, lasting: Opener) -> None:
    other, _ = watcher.start(internet.site("other.example/", 500))
    left = rows(lasting())
    token, public_id = watcher.start(internet.site("shop.example/", 500))
    watcher.connect(token)
    store = lasting()
    store.ask(
        ("INSERT INTO outbox (watch, channel, text, created_at, next_try)"
         " SELECT watch, id, 'x', 0, 0 FROM channel", ()),
    )  # fmt: skip
    assert all(rows(store).values())
    response = watcher.ask("DELETE", "/api/watch", token=token)
    assert response.json() == {"deleted": True}
    assert rows(store) == left
    assert public_id not in everything(store)
    error(watcher.ask("GET", "/api/watch", token=token), 404, "link_not_valid")
    error(watcher.client.get(f"/api/status/{public_id}"), 404, "not_found")
    assert watcher.read(other)["state"] == "broken"


def test_a_watch_ends_after_90_days_and_can_be_renewed(
    watcher: WatchSite, internet: Internet, days: Clock, lasting: Opener
) -> None:
    token, public_id = watcher.start(internet.site("shop.example/"))
    days.now += 80 * DAY
    renewed = watcher.ask("POST", "/api/watch/renew", token=token).json()["watch"]
    assert seconds(renewed["ends_at"]) == pytest.approx(days.now + 90 * DAY, abs=1)
    days.now += 90 * DAY
    assert watcher.read(token)["state"] == "ended"
    status = watcher.status(public_id)
    assert (status["state"], status["ended_because"]) == ("ended", "time")
    internet.server.requests.clear()
    assert watcher.tick().json()["checked"] == 0
    assert internet.server.requests == []
    error(watcher.add_channel(token), 409, "watch_ended")

    days.now += 29 * DAY
    watcher.tick()
    assert watcher.ask("POST", "/api/watch/renew", token=token).status_code == 200
    assert watcher.tick().json()["checked"] == 1

    days.now += 120 * DAY - 10
    watcher.tick()
    assert rows(lasting())["watch"] == 1
    days.now += 20
    watcher.tick()
    assert not any(rows(lasting()).values())
    error(watcher.ask("GET", "/api/watch", token=token), 404, "link_not_valid")


def test_an_ended_watch_needs_room_to_come_back(
    lasting: Opener, services: Services, internet: Internet, days: Clock
) -> None:
    helix = WatchSite(lasting(), services, max_watches=1)
    token, _ = helix.start(internet.site("shop.example/"))
    days.now += 91 * DAY
    other, _ = helix.start(internet.site("other.example/"))
    error(helix.ask("POST", "/api/watch/renew", token=token), 409, "watches_full")
    assert helix.ask("POST", "/api/watch/renew", token=other).status_code == 200
    helix.ask("DELETE", "/api/watch", token=other)
    assert helix.ask("POST", "/api/watch/renew", token=token).status_code == 200


# --- The public page -------------------------------------------------------------------------


def test_the_public_page_shows_the_name_and_no_more(watcher: WatchSite, internet: Internet) -> None:
    down = {"Content-Type": "application/json", "Set-Cookie": "session=planted-cookie"}
    body = b'{"status": "down", "checks": {"database": "down"}, "note": "planted-body"}'
    token, public_id = watcher.start(internet.site("shop.example/planted-path", 503, down, body))
    watcher.connect(token, "slack", SLACK)
    response = watcher.client.get(f"/api/status/{public_id}")
    found = response.json()
    assert set(found) == {"host", "state", "checked_at", "started_at", "ends_at", "ended_because",
                          "paused_at", "results", "days", "incidents", "last_round_at"}  # fmt: skip
    assert (found["host"], found["state"]) == ("shop.example", "broken")
    (result,) = found["results"]
    assert set(result) == {"at", "verdict", "stopped_at", "timings_ms"}
    assert set(result["timings_ms"]) == {"lookup", "connect", "tls", "wait", "read", "total"}
    (event,) = found["incidents"][0]["events"]
    assert set(event) == {"at", "kind", "cause", "summary"}
    assert event["cause"] == {"name": "database_down", "confidence": "high"}
    assert "planted" not in response.text
    assert token not in response.text
    assert response.headers["X-Robots-Tag"] == "noindex"
    # Who has the private link sees the address and the evidence, and no body either.
    private = json.dumps(watcher.read(token))
    assert "planted-path" in private
    assert "database" in private
    for secret in ("planted-cookie", "planted-body", "PLANTED", "81.2.69"):
        assert secret not in private


def test_nothing_private_is_written_down(
    watcher: WatchSite, internet: Internet, lasting: Opener, capsys: pytest.CaptureFixture[str]
) -> None:
    headers = {"Set-Cookie": "session=planted-cookie", "Location": "/next?key=planted-key"}
    internet.site("shop.example/next", 500, {"Set-Cookie": "planted-cookie=1"}, b"planted-body")
    token, _ = watcher.start(internet.site("shop.example/", 302, headers))
    watcher.connect(token, "discord", DISCORD)
    topic = watcher.add_channel(token, "ntfy").json()["topic"]
    code = watcher.services.last_code()
    watcher.tick()
    for text in (everything(lasting()), capsys.readouterr().out):
        for secret in ("planted", DISCORD_TOKEN, topic, token, "81.2.69"):
            assert secret not in text
    assert code not in everything(lasting())


def test_no_data_after_an_hour(watcher: WatchSite, internet: Internet, days: Clock) -> None:
    token, public_id = watcher.start(internet.site("shop.example/"))
    days.now += 3599 - (days.now % 1)
    assert watcher.status(public_id)["state"] == "working"
    days.now += 3
    assert watcher.status(public_id)["state"] == watcher.read(token)["state"] == "no_data"
    watcher.tick()
    assert watcher.status(public_id)["state"] == "working"


@pytest.mark.parametrize("public_id", ["x", "0" * 32, "0" * 33, "%27", "..%2Fwatch"])
def test_a_page_that_is_not_there(watcher: WatchSite, public_id: str) -> None:
    response = watcher.client.get(f"/api/status/{public_id}")
    error(response, 404, "not_found")
    assert response.headers["Cache-Control"] == "no-store"


# --- Channels --------------------------------------------------------------------------------


def test_a_channel_works_only_after_its_code(
    watcher: WatchSite, internet: Internet, services: Services
) -> None:
    token, _ = watcher.start(internet.site("shop.example/"))
    added = watcher.add_channel(token)
    assert added.status_code == 201
    body = added.json()
    assert services.posts[0].body["topic"] == body["topic"]
    assert "shop.example" not in services.texts[0]  # a stranger may get this
    assert body["channel"]["state"] == "waiting"
    channel, code = body["channel"]["id"], services.last_code()

    internet.site("shop.example/", 500)
    watcher.watching._store.ask(("UPDATE watch SET next_due = 0", ()))
    watcher.tick()
    assert len(services.posts) == 1  # no alert without the code

    wrong = f"{(int(code) + 1) % 10**6:06}"
    found = error(watcher.confirm(token, channel, wrong), 422, "code_wrong")
    assert "4 more tries" in found["message"]
    response = watcher.confirm(token, channel, f" {code[:3]} {code[3:]} ")
    assert response.json()["watch"]["channels"][0]["state"] == "active"
    assert watcher.confirm(token, channel, code).status_code == 200  # pressed twice
    assert "topic" not in json.dumps(watcher.read(token))


def test_a_code_cannot_be_guessed(
    watcher: WatchSite, internet: Internet, services: Services
) -> None:
    token, _ = watcher.start(internet.site("shop.example/"))
    channel = watcher.add_channel(token).json()["channel"]["id"]
    code = services.last_code()
    wrong = [f"{(int(code) + n) % 10**6:06}" for n in range(1, 21)]
    with ThreadPoolExecutor(20) as pool:
        answers = list(pool.map(lambda typed: watcher.confirm(token, channel, typed), wrong))
    assert Counter(a.json()["error"]["code"] for a in answers) == {
        "code_wrong": 5,
        "code_expired": 15,
    }
    error(watcher.confirm(token, channel, code), 410, "code_expired")
    for typed in ("", "12345", "1234567", "abcdef", "\u0661" * 6):
        assert watcher.confirm(token, channel, typed).status_code in (400, 422)

    assert watcher.ask("POST", f"/api/watch/channels/{channel}/code", token=token).json() == {
        "code_valid_seconds": 900
    }
    assert watcher.confirm(token, channel, services.last_code()).status_code == 200


def test_a_code_runs_out(
    watcher: WatchSite, internet: Internet, services: Services, days: Clock, lasting: Opener
) -> None:
    token, _ = watcher.start(internet.site("shop.example/"))
    channel = watcher.add_channel(token).json()["channel"]["id"]
    days.now += 901
    error(watcher.confirm(token, channel, services.last_code()), 410, "code_expired")
    days.now += 3600
    watcher.tick()
    assert rows(lasting())["channel"] == 0


def test_a_channel_belongs_to_one_watch(
    watcher: WatchSite, internet: Internet, services: Services
) -> None:
    token, _ = watcher.start(internet.site("shop.example/"))
    other, _ = watcher.start(internet.site("other.example/"))
    channel = watcher.add_channel(token).json()["channel"]["id"]
    code = services.last_code()
    error(watcher.confirm(other, channel, code), 404, "no_such_channel")
    path = f"/api/watch/channels/{channel}"
    error(watcher.ask("POST", f"{path}/code", token=other), 404, "no_such_channel")
    error(watcher.ask("DELETE", path, token=other), 404, "no_such_channel")
    assert watcher.confirm(token, channel, code).status_code == 200
    assert watcher.ask("DELETE", path, token=token).json()["watch"]["channels"] == []


@pytest.mark.parametrize("kind", ["webhook", "telegram", "ntfy.sh", "https://evil.example"])
def test_other_kinds_of_channel(watcher: WatchSite, internet: Internet, kind: str) -> None:
    token, _ = watcher.start(internet.site("shop.example/"))
    error(watcher.add_channel(token, kind, "https://evil.example/"), 400, "bad_request")
    assert watcher.services.hosts == []


def test_a_webhook_of_another_host(watcher: WatchSite, internet: Internet) -> None:
    token, _ = watcher.start(internet.site("shop.example/"))
    for kind, webhook in (
        ("discord", DISCORD.replace("discord.com", "evil.example")),
        ("slack", SLACK.replace("hooks.slack.com", "hooks.slack.com.evil.example")),
        ("discord", SLACK),
        ("slack", None),
    ):
        error(watcher.add_channel(token, kind, webhook), 422, "webhook_not_valid")
    # Who asks for ntfy cannot choose the topic.
    body = {"kind": "ntfy", "topic": "planted", "webhook": "https://evil.example/planted"}
    answer = watcher.ask("POST", "/api/watch/channels", body, token)
    assert "planted" not in answer.text
    assert watcher.services.hosts == ["ntfy.sh"]


def test_a_channel_that_refuses_the_code_is_not_kept(
    watcher: WatchSite, internet: Internet, services: Services, lasting: Opener
) -> None:
    token, _ = watcher.start(internet.site("shop.example/"))
    for status, word in ((404, "does not exist"), (410, "does not exist"), (429, "did not take")):
        services.status = status
        found = error(watcher.add_channel(token, "discord", DISCORD), 502, "channel_refused")
        assert word in found["message"]
    assert rows(lasting())["channel"] == 0


def test_limits_of_channels_and_codes(
    watcher: WatchSite, internet: Internet, services: Services
) -> None:
    token, _ = watcher.start(internet.site("shop.example/"))
    channels = [watcher.add_channel(token).json()["channel"]["id"] for _ in range(3)]
    error(watcher.add_channel(token), 409, "channels_full")
    path = f"/api/watch/channels/{channels[0]}/code"
    for _ in range(5):  # six messages to one channel
        assert watcher.ask("POST", path, token=token).status_code == 200
    error(watcher.ask("POST", path, token=token), 429, "code_limit")
    for _ in range(2):  # ten messages for one visitor
        path = f"/api/watch/channels/{channels[1]}/code"
        assert watcher.ask("POST", path, token=token).status_code == 200
    error(watcher.ask("POST", path, token=token), 429, "code_limit")
    assert watcher.ask("POST", path, token=token, visitor=someone(1)).status_code == 200
    assert len(services.posts) == 11


# --- Switches and faults --------------------------------------------------------------------


def test_everything_is_off_by_default(internet: Internet) -> None:
    helix = Site(StopGapStore(), cron_secret="x" * 40)
    assert helix.client.get("/api/about").json()["watching"]["on"] is False
    for method, path in (("POST", "/api/watches"), ("GET", "/api/watch"), ("DELETE", "/api/watch"),
                         ("GET", f"/api/status/{'0' * 32}")):  # fmt: skip
        error(helix.client.request(method, path), 503, "watching_off")
    headers = {"Authorization": "Bearer " + "x" * 40, "ce-id": "schx_1"}
    response = helix.client.post("/api/tick", headers=headers)
    assert response.json() == {"status": "off", "checked": 0, "sent": 0}
    assert helix.client.get("/api/health").json() == {"status": "ok"}


def test_watching_needs_a_store_that_lasts(services: Services) -> None:
    with pytest.raises(SettingsError):
        WatchSite(StopGapStore(), services)


def test_the_off_switch(lasting: Opener, services: Services, internet: Internet) -> None:
    token, _ = WatchSite(lasting(), services).start(internet.site("shop.example/"))
    paused = WatchSite(lasting(), services, paused=True)
    internet.server.requests.clear()
    error(paused.watch("http://shop.example/"), 503, "paused")
    error(paused.add_channel(token), 503, "paused")
    assert paused.tick().json()["status"] == "paused"
    assert internet.server.requests == []
    assert services.posts == []
    assert paused.ask("DELETE", "/api/watch", token=token).status_code == 200


def test_another_site_cannot_start_a_watch(watcher: WatchSite) -> None:
    response = watcher.client.post("/api/watches", content=b'{"address": "shop.example"}')
    error(response, 403, "cross_site")


def test_when_the_store_is_down(
    watcher: WatchSite, internet: Internet, monkeypatch: pytest.MonkeyPatch
) -> None:
    token, public_id = watcher.start(internet.site("shop.example/"))

    def down(*args: object) -> Any:
        raise StoreDown("planted")

    monkeypatch.setattr(watcher.watching._store, "_run", down)
    monkeypatch.setattr(watcher.watching._store, "_run_together", down)
    for answer in (
        watcher.watch("http://shop.example/"), watcher.ask("GET", "/api/watch", token=token),
        watcher.ask("DELETE", "/api/watch", token=token), watcher.tick(),
        watcher.client.get(f"/api/status/{public_id}"), watcher.client.get("/api/health"),
    ):  # fmt: skip
        found = error(answer, 503, "unavailable")
        assert "planted" not in found["message"]
