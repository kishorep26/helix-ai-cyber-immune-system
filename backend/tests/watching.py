"""Helix with watching switched on, and local stand-ins for ntfy, Discord and Slack."""

from __future__ import annotations

import base64
import http.client
import http.server
import itertools
import json
import re
import threading
import time
from dataclasses import dataclass
from typing import Any

from fastapi.testclient import TestClient

from helix.api.main import CLIENT_HEADER, create_app
from helix.settings import Settings
from helix.store import Store
from helix.watching import Watching
from tests.conftest import CONTACT, SALT, VISITOR

SECRET = "planted-cron-secret-planted-cron-secret"
KEY = base64.urlsafe_b64encode(b"planted-key-of-thirty-two-bytes!").decode()
DISCORD_TOKEN = "planted_Discord-token" * 3 + "12345"
DISCORD = f"https://discord.com/api/webhooks/123456789012345678/{DISCORD_TOKEN}"
# Built from parts: GitHub refuses a push that holds anything shaped like a real Slack address.
_SLACK_PARTS = ("T0PLANTED", "B0PLANTED", "plantedplantedplanted123")
SLACK = "https://hooks.slack.com/services/" + "/".join(_SLACK_PARTS)


@dataclass(frozen=True)
class Post:
    host: str
    path: str
    headers: dict[str, str]
    body: dict[str, Any]

    @property
    def text(self) -> str:
        return str(self.body.get("message") or self.body.get("content") or self.body.get("text"))


class Services(http.server.ThreadingHTTPServer):
    """One server for all three. `connect` notes which host Helix asked for."""

    daemon_threads = True
    request_queue_size = 128

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.posts: list[Post] = []
        self.hosts: list[str] = []
        self.status = 200
        self.headers: dict[str, str] = {}
        #: Statuses for single hosts.
        self.statuses: dict[str, int] = {}
        self.pause = 0.0
        threading.Thread(target=self.serve_forever, args=(0.02,), daemon=True).start()

    def connect(self, host: str) -> http.client.HTTPConnection:
        self.hosts.append(host)
        port = self.server_address[1]

        class Connection(http.client.HTTPConnection):
            def putheader(self, header: Any, *values: Any) -> None:
                # The real one names the host it is made for.
                super().putheader(header, *([host] if header == "Host" else values))

        return Connection("127.0.0.1", port, timeout=5)

    @property
    def texts(self) -> list[str]:
        return [post.text for post in self.posts]

    def alerts(self) -> list[str]:
        """First lines of everything but codes."""
        return [text.splitlines()[0] for text in self.texts if "code is" not in text]

    def last_code(self) -> str:
        found = re.findall(r"code is ([0-9]{6})\.", self.posts[-1].text)
        return str(found[0])

    def stop(self) -> None:
        self.shutdown()
        self.server_close()


class _Handler(http.server.BaseHTTPRequestHandler):
    server: Services

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        host = self.headers["Host"]
        self.server.posts.append(Post(host, self.path, dict(self.headers), body))
        time.sleep(self.server.pause)
        self.send_response(self.server.statuses.get(host, self.server.status))
        for name, value in self.server.headers.items():
            self.send_header(name, value)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def do_GET(self) -> None:
        raise AssertionError("Helix followed a redirect")

    def log_message(self, format: str, *args: Any) -> None:
        pass


_ids = itertools.count(1)


class WatchSite:
    """Helix as the pages and the timer of the platform meet it."""

    def __init__(self, store: Store, services: Services, **settings: Any) -> None:
        options: dict[str, Any] = {
            "contact": CONTACT, "salt": SALT, "production": True, "watching": True,
            "cron_secret": SECRET, "channel_keys": (KEY,),
        }  # fmt: skip
        self.app = create_app(Settings(**(options | settings)), store, services.connect)
        self.client = TestClient(self.app, raise_server_exceptions=False)
        self.services = services

    @property
    def watching(self) -> Watching:
        found = self.app.state.watching
        assert isinstance(found, Watching)
        return found

    def ask(
        self,
        method: str,
        path: str,
        body: object = None,
        token: str | None = None,
        visitor: str = VISITOR,
    ) -> Any:
        headers = {CLIENT_HEADER: "web", "X-Forwarded-For": visitor}
        if token is not None:
            headers["X-Helix-Token"] = token
        content = None if body is None else json.dumps(body)
        return self.client.request(method, path, content=content, headers=headers)

    def watch(self, address: str, visitor: str = VISITOR) -> Any:
        return self.ask("POST", "/api/watches", {"address": address}, visitor=visitor)

    def start(self, address: str, visitor: str = VISITOR) -> tuple[str, str]:
        """Start a watch and return its token and its public id."""
        response = self.watch(address, visitor)
        assert response.status_code == 201, response.text
        body = response.json()
        return body["token"], body["watch"]["public_id"]

    def read(self, token: str) -> dict[str, Any]:
        response = self.ask("GET", "/api/watch", token=token)
        assert response.status_code == 200, response.text
        found: dict[str, Any] = response.json()["watch"]
        return found

    def status(self, public_id: str) -> dict[str, Any]:
        response = self.client.get(f"/api/status/{public_id}")
        assert response.status_code == 200, response.text
        found: dict[str, Any] = response.json()
        return found

    def add_channel(self, token: str, kind: str = "ntfy", webhook: str | None = None) -> Any:
        body = {"kind": kind} | ({"webhook": webhook} if webhook else {})
        return self.ask("POST", "/api/watch/channels", body, token)

    def confirm(self, token: str, channel: str, code: str) -> Any:
        return self.ask("POST", f"/api/watch/channels/{channel}/confirm", {"code": code}, token)

    def connect(self, token: str, kind: str = "ntfy", webhook: str | None = None) -> str:
        """Add a channel, type its code, and return its id."""
        added = self.add_channel(token, kind, webhook)
        assert added.status_code == 201, added.text
        channel = str(added.json()["channel"]["id"])
        confirmed = self.confirm(token, channel, self.services.last_code())
        assert confirmed.status_code == 200, confirmed.text
        return channel

    def tick(self, execution: str | None = None, secret: str = SECRET) -> Any:
        headers = {
            "Authorization": f"Bearer {secret}",
            "ce-id": execution or f"schx_{next(_ids):026}",
        }
        return self.client.post("/api/tick", headers=headers)
