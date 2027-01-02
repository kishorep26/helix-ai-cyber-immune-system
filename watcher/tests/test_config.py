from __future__ import annotations

from pathlib import Path

import pytest

from helix_watcher.config import ConfigError, Host, load_config, parse_config

EXAMPLE = Path(__file__).parent.parent / "examples" / "helix.yml"


def problems(text: str) -> list[str]:
    with pytest.raises(ConfigError) as caught:
        parse_config(text)
    return caught.value.problems


def check_problems(settings: str) -> list[str]:
    return problems(
        f"sites: [{{name: Shop, checks: [{{url: 'https://shop.example/', {settings}}}]}}]"
    )


def test_the_example_file_is_valid() -> None:
    assert load_config(EXAMPLE).sites


def test_a_bare_url_is_enough() -> None:
    config = parse_config("sites: [{name: Shop, checks: ['https://shop.vercel.app/cart']}]")
    site = config.sites[0]
    check = site.checks[0]
    assert (site.host, check.name, check.method) == (Host.VERCEL, "/cart", "GET")
    assert (check.expect_status, check.timeout) == ((200,), 30)


def test_a_render_address_gets_time_to_wake_up() -> None:
    config = parse_config("sites: [{name: A, checks: ['https://a.onrender.com']}]")
    assert config.sites[0].host is Host.RENDER
    assert config.sites[0].checks[0].timeout == 120


def test_every_setting() -> None:
    config = parse_config(
        """
        control_urls: [https://one.example/]
        sites:
          - name: Shop
            host: generic
            repo: someone/shop
            checks:
              - name: price
                url: https://shop.example/price
                method: post
                body: {item: 1}
                expect_status: [200, 201]
                expect_text: EUR
                expect_json: {checks.database: true, status: ok}
                timeout: 12.5
        """
    )
    check = config.sites[0].checks[0]
    assert (check.method, check.body, check.body_type) == (
        "POST",
        b'{"item": 1}',
        "application/json",
    )
    assert check.expect_status == (200, 201)
    assert check.expect_json == {"checks.database": True, "status": "ok"}
    assert check.timeout == 12.5
    assert config.sites[0].repo == "someone/shop"
    assert config.control_urls == ("https://one.example/",)


@pytest.mark.parametrize("text", ["", "hello", "- a", "sites:", "sites: []", "sites: {}"])
def test_a_file_without_sites(text: str) -> None:
    assert "sites" in problems(text)[0]


def test_all_problems_are_reported_at_once_with_their_place() -> None:
    found = problems(
        """
        sites:
          - name: Shop
            hots: vercel
            checks:
              - url: shop.example
                methd: GET
          - checks: []
        """
    )
    assert "sites[1] (Shop): 'hots' is not a setting here; did you mean 'host'?" in found
    assert any(p.startswith("sites[1] (Shop) checks[1] url: must be a full address") for p in found)
    assert any("did you mean 'method'?" in p for p in found)
    assert any(p.startswith("sites[2] name: is missing") for p in found)
    assert any(p.startswith("sites[2] checks: must be a list") for p in found)


@pytest.mark.parametrize(
    ("settings", "expected"),
    [
        ("timeout: 0", "timeout: must be a number of seconds"),
        ("timeout: 0.01", "timeout: must be a number of seconds from 1"),
        ("timeout: .nan", "timeout: must be a number of seconds"),
        ("timeout: 9999", "timeout: must be a number of seconds"),
        ("timeout: yes", "timeout: must be a number of seconds"),
        ("expect_status: '200'", "expect_status: must be a status code"),
        ("expect_status: []", "expect_status: must be a status code"),
        ("expect_status: true", "expect_status: must be a status code"),
        ("expect_text: 5", "expect_text: must be text"),
        ("expect_json: ok", "expect_json: must list fields"),
        ("expect_json: {a: {b: 1}}", "use dots"),
        ("method: DELETE", "method: must be one of"),
        ("method: HEAD, expect_text: x", "a HEAD response has no body"),
        ("body: hello", "can only be sent with method: POST"),
        ("method: POST, body: {day: 2026-01-01}", "quote dates"),
    ],
)
def test_check_settings(settings: str, expected: str) -> None:
    assert expected in " ".join(check_problems(settings))


@pytest.mark.parametrize(
    "url",
    [
        "ftp://a.example/",
        "https://",
        "https://a b.example/",
        "https://a.example:99999/",
        "https://[::1/",
        "https://a..example/",
        "https://user:pass@a.example/",
        "file:///etc/passwd",
    ],
)
def test_bad_addresses(url: str) -> None:
    assert "url: " in problems(f"sites: [{{name: A, checks: ['{url}']}}]")[0]


def test_the_password_in_an_address_is_not_repeated() -> None:
    found = problems("sites: [{name: A, checks: ['https://user:hunter2@a.example/']}]")
    assert "hunter2" not in " ".join(found)


def test_broken_yaml_names_the_line() -> None:
    assert problems("sites:\n  - name: A\n   checks: []")[0].startswith("line 3")


def test_a_setting_written_twice_is_refused() -> None:
    assert "'name' is written twice" in problems("sites:\n  - name: A\n    name: B")[0]


def test_yaml_cannot_create_python_objects() -> None:
    assert problems("sites: !!python/object/apply:os.getcwd []")


def test_names_must_be_unique() -> None:
    text = "sites: [{name: A, checks: ['https://a.example/', 'https://b.example/']}]"
    assert "two entries are called '/'" in problems(text)[0]
    site = "{name: A, checks: ['https://a.example/']}"
    assert "two entries are called 'A'" in problems(f"sites: [{site}, {site}]")[0]


def test_a_missing_file_says_how_to_go_on(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="--config"):
        load_config(tmp_path / "helix.yml")


def test_allow_private_must_be_true_or_false() -> None:
    text = "sites: [{name: A, allow_private: 'no', checks: ['https://a.example/']}]"
    assert "allow_private: must be true or false" in problems(text)[0]
