"""An alert can reach three hosts and no other, and nobody else can read where it goes."""

from __future__ import annotations

import http.client
import ssl
import time

import pytest

from helix import channels
from helix.channels import HOSTS, Outcome, SecretBox, new_topic, read_webhook, send
from tests.watching import DISCORD, DISCORD_TOKEN, KEY, SLACK, Services

TOPIC = "helix-" + "0" * 32
ID = "123456789012345678"
SECRETS = {
    "ntfy": TOPIC,
    "discord": f"{ID}/{DISCORD_TOKEN}",
    "slack": "T0PLANTED/B0PLANTED/plantedplantedplanted123",
}


def test_only_the_id_and_the_token_of_a_webhook_are_kept() -> None:
    assert read_webhook("discord", f" {DISCORD}\n") == SECRETS["discord"]
    old = DISCORD.replace("discord.com", "discordapp.com")
    assert read_webhook("discord", old) == SECRETS["discord"]
    assert read_webhook("slack", SLACK) == SECRETS["slack"]


@pytest.mark.parametrize(
    "typed",
    [
        "", "x", "https://discord.com", "https://discord.com/api/webhooks/",
        DISCORD.replace("https:", "http:"),
        DISCORD.replace("https://", ""),
        DISCORD.replace("https://", "//"),
        DISCORD.replace("https://", "HTTPS://evil.example/?"),
        DISCORD.replace("discord.com", "discord.com.evil.example"),
        DISCORD.replace("discord.com", "evil-discord.com"),
        DISCORD.replace("discord.com", "evil.discord.com"),
        DISCORD.replace("discord.com", "discordxcom"),
        DISCORD.replace("discord.com", "d\u0456scord.com"),
        DISCORD.replace("discord.com", "discord.com@evil.example"),
        DISCORD.replace("discord.com", "discord.com:443@evil.example"),
        DISCORD.replace("discord.com", "a:b@discord.com"),
        DISCORD.replace("discord.com", "discord.com:8443"),
        DISCORD.replace("discord.com", "discord.com\\.evil.example"),
        DISCORD.replace("discord.com/", "discord.com/../"),
        DISCORD.replace("/api/", "/%61pi/"),
        DISCORD.replace("/api/", "//api/"),
        DISCORD.replace("/api/", "/api/v10/"),
        DISCORD + "/", DISCORD + "/slack", DISCORD + "/../x", DISCORD + "%2F..", DISCORD + "?a=b",
        DISCORD + "#x", DISCORD + "\n\nX: y", DISCORD + "\r\nHost: evil.example", DISCORD + "é",
        DISCORD + "x" * 60, DISCORD + " " + DISCORD,
        DISCORD.replace(ID, "1"), DISCORD.replace(ID, "\u0661" * 18),
        DISCORD.replace(ID, "../" + ID),
        DISCORD.replace(DISCORD_TOKEN, "short"),
        SLACK,
    ],
)  # fmt: skip
def test_anything_else_is_not_a_webhook_of_discord(typed: str) -> None:
    assert read_webhook("discord", typed) is None


@pytest.mark.parametrize(
    "typed",
    [
        SLACK.replace("https:", "http:"), SLACK.replace("slack.com", "slack.com.evil.example"),
        SLACK.replace("hooks.slack.com", "hooks.slack.com@evil.example"),
        SLACK.replace("hooks.", ""), SLACK.replace("hooks.slack", "hooksxslack"),
        SLACK.replace("services", "workflows"), SLACK.replace("services", "services/.."),
        SLACK + "/", SLACK + "/x", SLACK + "%2f", SLACK + "?x", SLACK + "\nx", SLACK.lower(),
        SLACK.replace("/T0", "/X0"), DISCORD,
    ],
)  # fmt: skip
def test_anything_else_is_not_a_webhook_of_slack(typed: str) -> None:
    assert read_webhook("slack", typed) is None


@pytest.mark.parametrize("kind", HOSTS)
def test_a_message_goes_to_the_fixed_host(services: Services, kind: str) -> None:
    assert send(kind, SECRETS[kind], "Hello.\nYou", "helix/1", services.connect) is Outcome.SENT
    (post,) = services.posts
    assert services.hosts == [HOSTS[kind]] == [post.host]
    assert post.headers["User-Agent"] == "helix/1"
    assert post.text == "Hello.\nYou"
    assert (
        post.path
        == {
            "ntfy": "/",  # the topic is a secret, so it is not in the address
            "discord": f"/api/webhooks/{SECRETS['discord']}",
            "slack": f"/services/{SECRETS['slack']}",
        }[kind]
    )


@pytest.mark.parametrize("kind", HOSTS)
@pytest.mark.parametrize(
    "secret", ["", "x", "//evil.example/", "../../x", "@evil.example/", "a\r\nHost: evil.example"]
)
def test_a_changed_secret_reaches_nobody(services: Services, kind: str, secret: str) -> None:
    for tampered in (secret, SECRETS[kind] + secret if secret else ""):
        if read_ok(kind, tampered):
            continue
        assert send(kind, tampered, "x", "helix/1", services.connect) is Outcome.FAILED
    assert services.hosts == []


def read_ok(kind: str, secret: str) -> bool:
    """A token with one more letter is still a token."""
    return secret == SECRETS[kind] + "x" and kind != "ntfy"


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_no_redirect_is_followed(services: Services, status: int) -> None:
    services.status = status
    services.headers = {"Location": "http://127.0.0.1/elsewhere"}
    for kind, secret in SECRETS.items():
        assert send(kind, secret, "x", "helix/1", services.connect) is Outcome.FAILED
    assert len(services.posts) == len(services.hosts) == 3


@pytest.mark.parametrize(
    ("status", "outcome"),
    [(200, Outcome.SENT), (204, Outcome.SENT), (404, Outcome.GONE), (410, Outcome.GONE),
     (400, Outcome.FAILED), (401, Outcome.FAILED), (403, Outcome.FAILED), (429, Outcome.FAILED),
     (500, Outcome.FAILED), (503, Outcome.FAILED)],
)  # fmt: skip
def test_what_an_answer_means(services: Services, status: int, outcome: Outcome) -> None:
    services.status = status
    assert send("slack", SECRETS["slack"], "x", "helix/1", services.connect) is outcome


def test_a_slow_service_is_given_up(services: Services, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(channels, "SECONDS", 0.3)
    services.pause = 2
    began = time.monotonic()
    assert send("ntfy", TOPIC, "x", "helix/1", services.connect) is Outcome.FAILED
    assert time.monotonic() - began < 1


def test_nobody_listening_is_a_failure(services: Services) -> None:
    def closed(host: str) -> http.client.HTTPConnection:
        return http.client.HTTPConnection("127.0.0.1", 1, timeout=1)

    assert send("ntfy", TOPIC, "x", "helix/1", closed) is Outcome.FAILED


def test_the_real_connection_checks_the_certificate_and_waits_5_seconds() -> None:
    for host in HOSTS.values():
        made = channels.connect(host)
        assert isinstance(made, http.client.HTTPSConnection)
        assert (made.host, made.port, made.timeout) == (host, 443, 5)
        context = made._context  # type: ignore[attr-defined]
        assert context.check_hostname
        assert context.verify_mode is ssl.CERT_REQUIRED


def test_no_text_can_call_people_or_make_a_link(services: Services) -> None:
    text = "@everyone <!channel> <@1> [x](https://evil.example) *a* & `b`"
    send("discord", SECRETS["discord"], text, "helix/1", services.connect)
    send("slack", SECRETS["slack"], text, "helix/1", services.connect)
    discord, slack = (post.body for post in services.posts)
    assert discord["allowed_mentions"] == {"parse": []}
    assert r"\[x\](https" in str(discord["content"])
    assert r"\<@1\>" in str(discord["content"])
    assert slack["text"] == text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def test_secrets_are_encrypted_and_keys_can_change() -> None:
    box = SecretBox([KEY])
    locked = box.lock(TOPIC)
    assert TOPIC not in locked
    assert locked != box.lock(TOPIC)
    assert box.unlock(locked) == TOPIC
    other = KEY.replace("c", "d")
    assert SecretBox([other, KEY]).unlock(locked) == TOPIC
    assert SecretBox([other]).unlock(locked) is None
    assert box.unlock(locked[:-6] + "AAAAA=") is None


def test_topics_cannot_be_guessed() -> None:
    topics = {new_topic() for _ in range(100)}
    assert len(topics) == 100
    assert all(len(topic) == 6 + 32 for topic in topics)
