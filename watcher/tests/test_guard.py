"""Helix fetches what strangers and redirects tell it to, so it must never reach inside."""

from __future__ import annotations

import ipaddress
import random
from collections.abc import Iterator

import pytest

from helix_watcher.check import Status, check_sites
from helix_watcher.config import Check, Config, Host, Site, parse_config
from helix_watcher.guard import is_public
from helix_watcher.probe import ErrorKind, Observation, probe
from tests.conftest import Internet, Pauses, network
from tests.test_probe import serve

PUBLIC = "93.184.215.14"

#: Nothing here is a public web server, whatever Python's `is_global` says about it.
REFUSED = [
    "0.0.0.0", "0.1.2.3", "10.0.0.1", "10.255.255.255", "100.64.0.1", "100.100.100.200",
    "127.0.0.1", "127.255.255.254", "168.63.129.16", "169.254.0.1", "169.254.169.254",
    "172.16.0.1", "172.31.255.255", "192.0.0.1", "192.0.0.9", "192.0.0.192", "192.0.2.1",
    "192.88.99.1", "192.168.0.1", "198.18.0.1", "198.51.100.1", "203.0.113.1", "224.0.0.1",
    "239.255.255.255", "233.252.0.1", "240.0.0.1", "255.255.255.255",
    "::", "::1", "::127.0.0.1", "::ffff:127.0.0.1", "::ffff:93.184.215.14", "64:ff9b::a9fe:a9fe",
    "64:ff9b::7f00:1", "64:ff9b:1::a9fe:a9fe", "100::1", "2001::1", "2001:db8::1",
    "2002:7f00:1::1", "2002:a9fe:a9fe::1", "3fff::1", "5f00::1", "fc00::1", "fd00:ec2::254",
    "fe80::1", "fe80::1%en0", "fec0::1", "ff02::1", "ff0e::1", "", "no address",
]  # fmt: skip
#: The neighbours of the ranges above, and large public sites.
ALLOWED = [
    PUBLIC, "1.1.1.1", "9.255.255.255", "11.0.0.0", "100.63.255.255", "100.128.0.0",
    "126.255.255.255", "128.0.0.1", "168.63.129.15", "168.63.129.17", "169.253.255.255",
    "169.255.0.0", "172.15.255.255", "172.32.0.0", "192.167.255.255", "192.169.0.0",
    "198.17.255.255", "198.20.0.0", "223.255.255.255", "2606:4700::1111", "2a00:1450:4001::1",
    # A network that only has IPv6 shows public IPv4 sites under this prefix.
    "64:ff9b::5db8:d70e",
]  # fmt: skip


@pytest.fixture(scope="module")
def port() -> Iterator[int]:
    yield from serve()


def ask(url: str) -> Observation:
    return probe(Check("t", url, 5))


def refused(seen: Observation, kind: ErrorKind = ErrorKind.NOT_ALLOWED) -> bool:
    return seen.error is not None and seen.error.kind is kind and seen.addresses == ()


@pytest.mark.parametrize("address", REFUSED)
def test_what_is_not_public(address: str) -> None:
    assert not is_public(address)


@pytest.mark.parametrize("address", ALLOWED)
def test_what_is_public(address: str) -> None:
    assert is_public(address)


@pytest.mark.parametrize("address", REFUSED[:-2])
def test_a_name_that_leads_inside_is_refused_without_a_connection(
    internet: Internet, address: str
) -> None:
    internet.names["inside.example"] = [[address]]
    seen = ask("http://inside.example/")
    assert refused(seen)
    assert internet.attempts == []
    assert address not in repr(seen) or len(address) < 4


@pytest.mark.parametrize("answer", [[PUBLIC, "10.0.0.1"], ["10.0.0.1", PUBLIC], [PUBLIC, "::1"]])
def test_one_private_address_in_the_answer_is_enough_to_refuse(
    internet: Internet, answer: list[str]
) -> None:
    internet.names["mixed.example"] = [answer]
    assert refused(ask("http://mixed.example/"))
    assert internet.attempts == []


def spellings(number: int) -> set[str]:
    """Ways to write one IPv4 address that the system's own lookup accepts."""
    a, b, c, d = number.to_bytes(4)
    return {
        f"{a}.{b}.{c}.{d}", str(number), hex(number), hex(number).upper().replace("X", "x"),
        f"0{number:o}", f"{a}.{(b << 16) + (c << 8) + d}", f"{a}.{b}.{(c << 8) + d}",
        f"{a:#x}.{b:#x}.{c:#x}.{d:#x}", f"{a:#x}.{b}.{c:#x}.{d}",
        f"{a:#x}.{(b << 16) + (c << 8) + d}",
    }  # fmt: skip


def octal(number: int) -> str:
    """Linux reads 012 as ten and macOS as twelve, which can be a public address."""
    return ".".join(f"0{part:o}" for part in number.to_bytes(4))


def inside(count: int = 40) -> list[int]:
    """The same pseudo-random private addresses on every run."""
    pick = random.Random(7)
    blocks = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "127.0.0.0/8", "169.254.0.0/16")]
    return [int(pick.choice(blocks)[pick.randrange(1, 65535)]) for _ in range(count)]


def test_no_spelling_of_a_private_address_gets_through(internet: Internet) -> None:
    for number in (*inside(), 2130706433, 2852039166):
        for spelling in spellings(number):
            assert refused(ask(f"http://{spelling}/")), spelling
    for address in REFUSED:
        if ":" in address and "%" not in address:
            assert refused(ask(f"http://[{address}]/")), address
    assert internet.attempts == []
    for number in inside():
        ask(f"http://{octal(number)}/")
    assert all(is_public(address) for address, _ in internet.attempts)


def test_the_connection_goes_to_the_address_that_was_vetted(internet: Internet, port: int) -> None:
    """A name server can answer with a public address first and a private one a moment later."""
    internet.site("shop.example", PUBLIC, port)
    internet.names["shop.example"] = [[PUBLIC], ["127.0.0.1"]]
    assert ask("http://shop.example/ok").ok
    assert internet.lookups == ["shop.example"]
    assert internet.attempts == [(PUBLIC, 80)]


def test_a_redirect_back_to_the_first_host_is_vetted_again(internet: Internet, port: int) -> None:
    internet.site("shop.example", PUBLIC, port)
    internet.names["shop.example"] = [[PUBLIC], ["127.0.0.1"]]
    seen = ask("http://shop.example/moved")
    assert refused(seen, ErrorKind.REDIRECT)
    assert internet.attempts == [(PUBLIC, 80)]


def site(url: str, allow_private: bool = False) -> Site:
    return Site("Shop", Host.GENERIC, (Check("home", url, 5, allow_private=allow_private),))


def test_a_private_site_says_which_setting_allows_it(internet: Internet, port: int) -> None:
    internet.names["intranet.example"] = [["10.1.2.3"]]
    internet.routes["10.1.2.3", 80] = port
    url = "http://intranet.example/ok"
    pauses = Pauses()
    (result,) = check_sites(Config((site(url),)), control=network(True), sleep=pauses)
    (check,) = result.checks
    assert check.status is Status.NOT_CHECKED  # not an outage, and not a quiet success either
    assert check.watcher_failed
    assert "allow_private: true" in (check.note or "")
    assert pauses.taken == []
    assert internet.attempts == []
    (result,) = check_sites(Config((site(url, True),)), control=network(True))
    assert result.status is Status.OK


def test_the_setting_is_off_by_default_and_belongs_to_one_site() -> None:
    config = parse_config(
        """
        sites:
          - {name: Shop, checks: [https://shop.example/]}
          - {name: Intranet, allow_private: true, checks: [http://10.1.2.3/]}
        """
    )
    assert [s.checks[0].allow_private for s in config.sites] == [False, True]


def test_a_private_control_address_is_asked_only_with_the_setting(
    internet: Internet, port: int
) -> None:
    internet.names["control.example"] = [["10.1.2.3"]]
    internet.names["down.example"] = [["10.9.9.9"]]
    internet.routes["10.1.2.3", 80] = port
    controls = ("http://control.example/ok",)
    config = Config((site("http://down.example/", True),), controls)
    (result,) = check_sites(config, sleep=Pauses())
    assert result.status is Status.FAILING  # the control address answered

    internet.names["down.example"] = [[PUBLIC]]
    config = Config((site("http://down.example/"),), controls)
    (result,) = check_sites(config, sleep=Pauses())
    assert result.status is Status.NOT_CHECKED


def test_a_redirect_with_a_broken_address_is_a_result_and_not_a_crash(internet: Internet) -> None:
    for page in serve(redirect="http://[bad/"):
        internet.site("shop.example", PUBLIC, page)
        seen = ask("http://shop.example/redirect")
        assert seen.error is not None
        assert seen.error.kind is ErrorKind.REDIRECT
