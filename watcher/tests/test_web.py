"""The one function the website calls."""

from __future__ import annotations

import json
import random
import string
import time
from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime

import pytest

from helix_watcher import web
from helix_watcher.config import Check
from helix_watcher.guard import Hosted, NotAllowed
from helix_watcher.probe import Observation
from helix_watcher.web import WebResult, check_address, full_address, kept_silent
from tests.conftest import GOOD, TIMEOUT, Internet, Pauses, no_response
from tests.test_guard import PUBLIC
from tests.test_probe import serve

HOSTED = Hosted(contact="https://helix.example/about-checks")
CONTROL = "1.0.0.1"


@pytest.fixture(scope="module")
def port() -> Iterator[int]:
    yield from serve()


@pytest.fixture
def online(internet: Internet, port: int, monkeypatch: pytest.MonkeyPatch) -> Internet:
    """Helix's own network works: one of the control addresses answers."""
    monkeypatch.setattr(web, "DEFAULT_CONTROL_URLS", ("http://control.example/ok",))
    internet.site("control.example", CONTROL, port)
    return internet


def check(address: str, hosted: Hosted = HOSTED) -> tuple[WebResult, list[float]]:
    pauses = Pauses()
    result = check_address(address, hosted, sleep=pauses)
    json.loads(json.dumps(result, allow_nan=False))
    return result, pauses.taken


def test_a_working_site(online: Internet, port: int) -> None:
    online.site("shop.example", PUBLIC, port)
    result, pauses = check("http://shop.example/moved")
    assert result["verdict"] == "working"
    assert result["cause"] is None
    assert (result["status"], result["tries"], result["failed_tries"]) == (200, 1, 0)
    assert result["address"] == "http://shop.example/moved"
    assert result["final_address"] == "http://shop.example/ok?token=[hidden]"
    assert "status 200" in result["evidence"]
    assert datetime.fromisoformat(result["checked_at"]).tzinfo is not None
    assert pauses == []
    times = result["timings_ms"]
    assert times is not None
    assert set(times) == {"lookup", "connect", "tls", "wait", "read", "total"}
    parts = sum(ms for name, ms in times.items() if name != "total")
    assert parts == pytest.approx(times["total"], abs=0.5)


def test_a_failure_is_tried_again_and_says_so(online: Internet, port: int) -> None:
    online.site("shop.example", PUBLIC, port)
    result, pauses = check("http://shop.example/secret")
    assert result["verdict"] == "broken"
    assert result["cause"] is not None
    assert result["cause"]["name"] == "database_down"  # the page says so itself
    assert result["cause"]["confidence"] == "high"
    assert result["next_step"]
    assert (result["tries"], result["failed_tries"], pauses) == (2, 2, [3.0])
    assert "failed twice, 3 seconds apart" in (result["note"] or "")


def test_one_failed_try_is_never_an_outage(
    online: Internet, monkeypatch: pytest.MonkeyPatch
) -> None:
    good = replace(GOOD, hosted=True)
    bad = replace(good, status=503, mismatches=("status 503, expected 200",))
    lost = replace(no_response(TIMEOUT), hosted=True)
    for answers, verdict, failed in (
        ([bad, good], "working", 1),
        ([bad, bad], "broken", 2),
        ([lost, good], "working", 1),
    ):
        left = iter(answers)
        monkeypatch.setattr(
            web, "probe", lambda c, h, left=left: good if c.name == "control" else next(left)
        )
        result, _ = check("http://shop.example/")
        assert (result["verdict"], result["failed_tries"]) == (verdict, failed)
    assert "failed at first" in (result["note"] or "")


def test_a_site_that_was_broken_has_to_answer_twice(
    online: Internet, monkeypatch: pytest.MonkeyPatch
) -> None:
    good = replace(GOOD, hosted=True)
    bad = replace(good, status=503, mismatches=("status 503, expected 200",))
    for answers, verdict, note in (
        ([good, good], "working", None),
        ([good, bad], "broken", "passes on some tries and fails on others"),
        ([bad, good], "broken", "passes on some tries and fails on others"),
        ([bad, bad], "broken", "failed twice, 3 seconds apart"),
    ):
        left = iter(answers)
        monkeypatch.setattr(web, "probe", lambda c, h, left=left: next(left))
        result = check_address("http://shop.example/", HOSTED, had_incident=True, sleep=Pauses())
        assert (result["verdict"], result["note"], result["tries"]) == (verdict, note, 2)


def test_only_silence_counts_as_silence(online: Internet, monkeypatch: pytest.MonkeyPatch) -> None:
    good = replace(GOOD, hosted=True)
    silent = replace(no_response(TIMEOUT), hosted=True)
    refused = replace(good, status=403, mismatches=("status 403, expected 200",))
    bad = replace(good, status=503, mismatches=("status 503, expected 200",))
    for answers, expected in (
        ([silent, silent], True),
        ([silent, good], False),
        ([silent, bad], False),
        ([silent, refused], False),
        ([refused, refused], False),
    ):
        left = iter(answers)
        monkeypatch.setattr(
            web, "probe", lambda c, h, left=left: good if c.name == "control" else next(left)
        )
        assert kept_silent(check("http://shop.example/")[0]) is expected


def test_a_patient_check_waits_long_once(online: Internet, monkeypatch: pytest.MonkeyPatch) -> None:
    good = replace(GOOD, hosted=True)
    slow = replace(good, seconds=45.2)
    silent = replace(no_response(TIMEOUT), hosted=True, seconds=90.0)
    bad = replace(good, status=503, mismatches=("status 503, expected 200",))
    for answers, had_incident, verdict, waits, quiet in (
        ([slow], False, "working", [90], False),
        ([slow, good], True, "working", [90, 10], False),
        ([slow, bad], True, "broken", [90, 10], False),
        ([good], False, "working", [90], False),
        ([silent], False, "could not check", [90], True),
        ([silent], True, "could not check", [90], True),
        ([bad, bad], False, "broken", [90, 10], False),
        ([bad, good], False, "working", [90, 10], False),
    ):
        left = iter(answers)
        asked: list[float] = []

        def answer(
            check: Check,
            hosted: Hosted,
            left: Iterator[Observation] = left,
            asked: list[float] = asked,
        ) -> Observation:
            if check.name == "control":
                return good
            assert check.timeout <= hosted.try_seconds(check.url)  # or the probe would cut it
            asked.append(round(check.timeout))
            return next(left)

        monkeypatch.setattr(web, "probe", answer)
        result = check_address(
            "http://shop.example/", HOSTED, had_incident=had_incident, patient=True, sleep=Pauses()
        )
        assert (result["verdict"], asked, kept_silent(result)) == (verdict, waits, quiet)
        said = result["note"] or ""
        assert ("slow to start: it answered after 45 seconds" in said) is (
            answers[0] is slow and verdict == "working"
        )
        if quiet:
            assert "Helix waited 90 seconds" in said
            assert "twice" not in result["summary"]


def test_a_patient_check_without_a_network_of_its_own(
    internet: Internet, monkeypatch: pytest.MonkeyPatch
) -> None:
    silent = replace(no_response(TIMEOUT), hosted=True)
    monkeypatch.setattr(web, "probe", lambda c, h: silent)
    result = check_address("http://shop.example/", HOSTED, patient=True, sleep=Pauses())
    assert "Helix's own network" in result["summary"]
    assert not kept_silent(result)


def test_silence_without_a_network_of_its_own_is_not_silence(
    internet: Internet, monkeypatch: pytest.MonkeyPatch
) -> None:
    silent = replace(no_response(TIMEOUT), hosted=True)
    monkeypatch.setattr(web, "probe", lambda c, h: silent)
    assert not kept_silent(check("http://shop.example/")[0])


def test_the_full_address_is_what_would_be_opened(online: Internet, port: int) -> None:
    online.site("shop.example", PUBLIC, port)
    url = full_address(" http://SHOP.example/ok#part ", HOSTED)
    assert url == "http://shop.example/ok" == check(url)[0]["address"]
    assert full_address("shop.example", HOSTED) == "https://shop.example/"
    assert full_address("shop.example/?a=b", HOSTED) == "https://shop.example/?a=b"
    for address in ("http://127.0.0.1/", "ftp://a.example/", "https://helix.example/", "localhost"):
        with pytest.raises(NotAllowed):
            full_address(address, HOSTED)


def test_without_a_network_of_its_own_helix_blames_nobody(internet: Internet) -> None:
    internet.names["shop.example"] = [[PUBLIC]]
    result, _ = check("http://shop.example/")  # everything is refused, control addresses too
    assert result["verdict"] == "could not check"
    assert "Helix's own network" in result["summary"]


def test_a_name_that_does_not_exist(online: Internet) -> None:
    online.names["gone.example"] = [[]]
    result, _ = check("https://gone.example/")
    assert result["verdict"] == "broken"
    assert result["cause"] is not None
    assert (result["cause"]["name"], result["cause"]["confidence"]) == ("dns", "high")


def test_an_ipv6_only_site_could_not_be_checked(online: Internet) -> None:
    online.names["six.example"] = [["2606:4700::1111"]]
    result, pauses = check("https://six.example/")
    assert (result["verdict"], result["summary"]) == (
        "could not check",
        "Helix cannot reach IPv6-only sites",
    )
    assert pauses == []


@pytest.mark.parametrize(
    ("typed", "opened"),
    [
        ("shop.example", "https://shop.example/"),
        ("  Shop.Example/a b  ", None),
        ("  Shop.Example/caf\u00e9 ", "https://shop.example/caf%C3%A9"),
        ("//shop.example", "https://shop.example/"),
        ("HTTP://shop.example:80/a#part", "http://shop.example:80/a"),
        ("shop.example:443", "https://shop.example:443/"),
        ("b\u00fccher.example", "https://xn--bcher-kva.example/"),
        ("shop.example/?next=http://x.example/", "https://shop.example/?next=[hidden]"),
    ],
)
def test_what_people_type(online: Internet, typed: str, opened: str | None) -> None:
    for name in ("shop.example", "xn--bcher-kva.example"):
        online.names[name] = [[PUBLIC]]
    result, _ = check(typed)
    assert result["address"] == opened
    assert (result["verdict"] == "not allowed") == (opened is None)


def test_an_assumed_https_is_mentioned_when_it_fails(online: Internet) -> None:
    online.names["shop.example"] = [[PUBLIC]]
    assert "http://" in (check("shop.example")[0]["next_step"] or "")
    assert "http://" not in (check("https://shop.example")[0]["next_step"] or "")


@pytest.mark.parametrize(
    "address",
    [
        "", " ", "http://", "localhost", "127.1", "2130706433", "0x7f.1", "[::1]",
        "http://169.254.169.254/latest/meta-data/", "https://user:hunter2@shop.example/",
        "user:hunter2@shop.example", "javascript:alert('hunter2')", "file:///hunter2",
        "data:text/html,<script>hunter2</script>", "https://<script>hunter2</script>/",
        "https://shop.example\r\nX-Evil: hunter2", "https://shop.example/\x00", "https://[hunter2/",
        "\uff11\uff12\uff17.\uff10.\uff10.\uff11",
        "127\u30020\u30020\u30021", "\u2460\u2461\u2466.1",
        "https://shop.example/" + "hunter2" * 2000, "helix.example", "https://\udcff.example/",
        "https://shop.example:22/hunter2", "x" * 70 + ".example", "https://1.1.1.1/?a=hunter2",
        "https://\u202eelpmaxe.pohs\u202c/", "https://shop.example@169.254.169.254/",
    ],
)  # fmt: skip
def test_a_refusal_connects_to_nothing_and_repeats_nothing(
    internet: Internet, address: str
) -> None:
    result, pauses = check(address)
    assert result["verdict"] == "not allowed"
    assert result["summary"]
    assert result["address"] is None
    assert (result["evidence"], result["timings_ms"], result["final_address"]) == ([], None, None)
    text = json.dumps(result)
    for part in ("hunter2", "<", "script", "X-Evil", "169.254", "127", "shop", "\\u"):
        assert part not in text
    assert (internet.lookups, internet.attempts, pauses) == ([], [], [])


def test_odd_input_never_crashes_and_never_reaches_inside(internet: Internet) -> None:
    pick = random.Random(11)
    pieces = [
        "http://", "https://", "//", "/", "\\", "@", ":", "[", "]", "%", "%2e", "%00", "#", "?",
        "127.0.0.1", "localhost", "169.254.169.254", "::1", "::ffff:", "0x7f", "0177", ".", "1",
        "\u3002", "\uff0e", "\u00df", "\u200d", "\t", "\n", " ", "\x00", "\ud800",
        "a.example", "xn--", "-",
    ]  # fmt: skip
    for _ in range(4000):
        address = "".join(pick.choices(pieces + list(string.printable), k=pick.randint(1, 8)))
        result = check_address(address, HOSTED, sleep=lambda _: None)
        assert result["verdict"] != "working", address
    assert internet.attempts == []


def test_a_refused_redirect_does_not_say_where_it_led(online: Internet) -> None:
    for page in serve(redirect="http://inside.example/hunter2"):
        online.site("shop.example", PUBLIC, page)
        online.names["inside.example"] = [["10.1.2.3"]]
        result, pauses = check("http://shop.example/redirect")
        assert result["verdict"] == "not allowed"
        assert "redirects" in result["summary"]
        text = json.dumps(result)
        assert not any(part in text for part in ("10.1.2.3", "inside.example", "hunter2"))
        assert pauses == []


def test_secrets_never_reach_the_result(online: Internet) -> None:
    secret = "hunter2"
    body = json.dumps(
        {
            "checks": {
                "database": {"ok": False, "url": f"postgres://u:{secret}@db.example/x"},
                f"token={secret}": False,
                "<img src=x onerror=alert(1)>\u202e\x1b[31m": "down",
            }
        }
    )
    for page in serve(
        page=("application/json", "", body.encode()),
        redirect=f"/page?session={secret}&{secret}#{secret}",
    ):
        online.site("shop.example", PUBLIC, page)
        for path in (f"/redirect?key={secret}", f"/secret?{secret}", f"/page?a={secret}"):
            result, _ = check(f"http://shop.example{path}#{secret}")
            text = json.dumps(result, ensure_ascii=False)
            assert secret not in text
            assert PUBLIC not in text
            assert "\u202e" not in text


def test_evidence_is_short_plain_lines(online: Internet, monkeypatch: pytest.MonkeyPatch) -> None:
    parts = {f"part{n}\n\u202e" + "x" * 1000: False for n in range(50)}
    seen = replace(
        GOOD, hosted=True, status=503, body=json.dumps({"checks": parts}),
        mismatches=("status 503",), certificate_issuer="Evil\x1b[31m\n" + "y" * 5000,
        tls_version="TLSv1.3",
    )  # fmt: skip
    monkeypatch.setattr(web, "probe", lambda c, h: seen)
    result, _ = check("http://shop.example/")
    assert result["cause"] is not None
    assert result["cause"]["name"] == "dependency_down"
    assert 1 < len(result["evidence"]) <= 10
    for line in result["evidence"]:
        assert len(line) <= 300
        assert line.isprintable()


def test_the_whole_check_ends_in_time(online: Internet, port: int) -> None:
    online.site("shop.example", PUBLIC, port)
    hosted = Hosted(
        HOSTED.contact, seconds_per_try=0.6, seconds_in_total=1, seconds_per_control=0.1
    )
    start = time.monotonic()
    result = check_address("http://shop.example/silent", hosted, sleep=lambda _: None)
    assert time.monotonic() - start < 1.3
    assert (result["verdict"], result["tries"]) == ("could not check", 2)  # it may be asleep
    assert "did not answer in time" in result["summary"]


def test_a_fault_in_helix_is_not_blamed_on_the_site(
    online: Internet, monkeypatch: pytest.MonkeyPatch
) -> None:
    def crash(*args: object) -> Observation:
        raise RuntimeError("hunter2")

    monkeypatch.setattr(web, "probe", crash)
    result, _ = check("http://shop.example/")
    assert result["verdict"] == "could not check"
    assert "RuntimeError" in (result["note"] or "")
    assert "hunter2" not in json.dumps(result)
