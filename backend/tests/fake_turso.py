"""A stand-in for Turso on this machine.

It speaks the documented request and response shapes of `POST /v2/pipeline` and checks the
requests strictly, so that a mistake in the client shows up here:
https://github.com/tursodatabase/libsql/blob/main/docs/HTTP_V2_SPEC.md
"""

from __future__ import annotations

import http.server
import json
import sqlite3
import threading
import time
from typing import Any

TOKEN = "planted-turso-token"


class FakeTurso(http.server.ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.database = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
        self.lock = threading.Lock()
        self.requests = 0
        #: Set by tests to misbehave: a status, a raw body, or a pause.
        self.status = 200
        self.raw: bytes | None = None
        self.pause = 0.0
        threading.Thread(target=self.serve_forever, args=(0.02,), daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}"

    def stop(self) -> None:
        self.shutdown()
        self.server_close()
        self.database.close()

    def answer(self, body: dict[str, Any]) -> dict[str, Any]:
        assert set(body) == {"baton", "requests"}
        assert body["baton"] is None
        assert body["requests"][-1] == {"type": "close"}, "the stream would stay open"
        results = []
        for request in body["requests"]:
            if request["type"] == "close":
                results.append({"type": "ok", "response": {"type": "close"}})
                continue
            assert request["type"] == "execute"
            try:
                # One statement at a time, as the real server does, and not one request.
                with self.lock:
                    cursor = self.database.execute(
                        request["stmt"]["sql"], [_read(v) for v in request["stmt"]["args"]]
                    )
                    rows = [[_write(v) for v in row] for row in cursor.fetchall()]
            except sqlite3.Error as exc:
                error = {"message": str(exc), "code": "SQLITE_UNKNOWN"}
                results.append({"type": "error", "error": error})
                continue
            result = {
                "cols": [{"name": c[0], "decltype": None} for c in cursor.description or ()],
                "rows": rows,
                "affected_row_count": max(cursor.rowcount, 0),
                "last_insert_rowid": None,
                "replication_index": None,
                "rows_read": 0,
                "rows_written": 0,
                "query_duration_ms": 0.1,
            }
            results.append({"type": "ok", "response": {"type": "execute", "result": result}})
        return {"baton": None, "base_url": None, "results": results}


class _Handler(http.server.BaseHTTPRequestHandler):
    server: FakeTurso

    def do_POST(self) -> None:
        self.server.requests += 1
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        time.sleep(self.server.pause)
        status, answer = self.server.status, self.server.raw
        if self.headers["Authorization"] != f"Bearer {TOKEN}":
            status, answer = 401, b'{"error": "unauthorized"}'
        elif self.path != "/v2/pipeline" or self.headers["Content-Type"] != "application/json":
            status, answer = 404, b""
        elif answer is None:
            answer = json.dumps(self.server.answer(body)).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(answer)))
        self.end_headers()
        self.wfile.write(answer)

    def log_message(self, format: str, *args: Any) -> None:
        pass


def _read(value: dict[str, Any]) -> str | int | float | None:
    kind = value["type"]
    if kind == "null":
        assert set(value) == {"type"}
        return None
    kinds = {"integer": (str, int), "float": (float, float), "text": (str, str)}
    sent, wanted = kinds[kind]
    assert type(value["value"]) is sent, f"{kind} sent as {type(value['value'])}"
    return wanted(value["value"])  # type: ignore[no-any-return]


def _write(value: Any) -> dict[str, Any]:
    if value is None:
        return {"type": "null"}
    if isinstance(value, int):
        return {"type": "integer", "value": str(value)}
    if isinstance(value, float):
        return {"type": "float", "value": value}
    return {"type": "text", "value": value}
