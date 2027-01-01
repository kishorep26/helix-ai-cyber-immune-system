from __future__ import annotations

import json
import time

import pytest

from helix_watcher.redact import HIDDEN, keep_headers, redact, redact_url

SECRET = "hunter2hunter2"


@pytest.mark.parametrize(
    "text",
    [
        f'{{"password": "{SECRET}"}}',
        f'{{"db_password":"{SECRET}"}}',
        f"{{'password': '{SECRET}'}}",
        json.dumps({"log": json.dumps({"api_key": SECRET})}),
        f'"client_secret": "{SECRET}',
        f"PASSWORD={SECRET}&next=1",
        f"api-key: {SECRET}",
        f"Set-Cookie: id={SECRET}; HttpOnly",
        f"Authorization: Digest {SECRET}",
        f"sent Bearer {SECRET}",
        f"postgresql+asyncpg://user:{SECRET}@db.example/app",
        f"https://user:{SECRET}@shop.example/",
        f"-----BEGIN RSA PRIVATE KEY-----\n{SECRET}\n-----END RSA PRIVATE KEY-----",
        f"-----BEGIN PRIVATE KEY-----\n{SECRET}",
        f"ghp_{SECRET}",
        f"key sk-{SECRET} was refused",
        f"npg_{SECRET}",
        f"AKIA{SECRET}",
        f"eyJhbGciOiJ.{SECRET}.{SECRET}",
        f"id {SECRET * 3}",
        "someone@example.com",
    ],
)
def test_secrets_are_hidden(text: str) -> None:
    hidden = redact(text)
    assert SECRET not in hidden
    assert "someone" not in hidden
    assert redact(hidden) == hidden


@pytest.mark.parametrize(
    "text",
    [
        "The page could not be found\n\nNOT_FOUND\n\nsfo1::00000-0000000000000-000000000000",
        '{"status":"degraded","database":false,"database_error":"OperationalError"}',
        "Your project has exceeded the compute time quota.",
        "response header x-vercel-error: DEPLOYMENT_PAUSED",
    ],
)
def test_useful_text_survives(text: str) -> None:
    assert redact(text) == text


def test_json_stays_readable_as_json() -> None:
    text = '{"token": "abc", "nested": {"secret": 5}, "database": false}'
    assert json.loads(redact(text)) == {
        "token": HIDDEN,
        "nested": {"secret": HIDDEN},
        "database": False,
    }


def test_query_values_are_hidden_whatever_their_name() -> None:
    assert redact_url("https://a.example/x?code=abc&b=") == (
        f"https://a.example/x?code={HIDDEN}&b={HIDDEN}"
    )
    assert "abc" not in redact_url("https://a.example/x?abc#abc")
    assert "abc" not in redact_url("https://me:abc@a.example/")


def test_only_listed_headers_are_kept() -> None:
    kept = keep_headers(
        {"Set-Cookie": "a=b", "X-Api-Key": "x", "Server": "Vercel", "Location": "/in?token=abc"}
    )
    assert kept == {"server": "Vercel", "location": f"/in?token={HIDDEN}"}


@pytest.mark.parametrize(
    "unit", ["a", "a-", "a.", '"a', "token", "x@", '\\"', "a://", "password: "]
)
def test_long_hostile_text_does_not_stall(unit: str) -> None:
    start = time.monotonic()
    redact(unit * (64 * 1024 // len(unit)))
    assert time.monotonic() - start < 5


@pytest.mark.parametrize(
    "text",
    [
        f"vck_{SECRET}",
        f"vca_{SECRET}",
        f"whsec_{SECRET}",
        f"<password>{SECRET}</password>",
        f"<td>DB_PASSWORD</td>\n  <td><pre>{SECRET}</pre></td>",
        f'"password" => "{SECRET}"',
        f"https://hooks.slack.com/services/T0/B0/{SECRET}",
        f"https://api.telegram.org/bot123456789:AAF{SECRET}abcdefghijklmnopq/getMe",
        f"GET https://api.example/v1?q=x&key={SECRET} failed",
        f"/callback?code={SECRET}",
        f"sqlserver://user:{SECRET}@db.example:1433",
        f"jdbc:postgresql://db.example/app?user=a&password={SECRET}",
        f'{{"headers": {{"X-Auth-Token": "{SECRET}"}}}}',
        f"vercel token: {SECRET}",
        f"GROQ_API_KEY=gsk_{SECRET}",
        f"github_pat_11ABC_{SECRET}",
    ],
)
def test_more_secrets_as_error_pages_show_them(text: str) -> None:
    hidden = redact(text)
    assert SECRET not in hidden
    assert redact(hidden) == hidden


@pytest.mark.parametrize("unit", ["<password>", "password</", "?key=", "1234567890:", "a=", "<td>"])
def test_more_hostile_text_does_not_stall(unit: str) -> None:
    start = time.monotonic()
    redact(unit * (64 * 1024 // len(unit)))
    assert time.monotonic() - start < 5


@pytest.mark.parametrize(
    "text",
    [
        # Each more tag used to multiply the work by 20, and six tags took 10 seconds.
        "token" + "<aaaaaaaaaaaaaaaaaaaaaaaa>" * 6,
        "token" + "<aaaaaaaaaaaaaaaaaaaaaaaa>" * 600,
    ],
)
def test_no_short_text_keeps_the_processor_busy(text: str) -> None:
    start = time.process_time()
    redact(text)
    assert time.process_time() - start < 0.3
