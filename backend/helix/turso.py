"""The counters on Turso, which is SQLite behind an HTTPS address.

Speaks version 2 of the documented protocol with the standard library:
https://docs.turso.tech/sdk/http/reference
https://github.com/tursodatabase/libsql/blob/main/docs/HTTP_V2_SPEC.md
"""

from __future__ import annotations

import http.client
import json
import ssl
from collections.abc import Sequence
from typing import Any
from urllib.parse import urlsplit

from helix.store import Row, Statement, Store, StoreDown, Value

MAX_ANSWER_BYTES = 1024 * 1024


class TursoStore(Store):
    """Nothing is tried twice: after a timeout nobody knows whether the use was counted, and
    refusing one visitor is better than counting wrongly.
    """

    def __init__(self, url: str, token: str, timeout: float = 5) -> None:
        super().__init__()
        parts = urlsplit(url)
        self._host = parts.netloc
        self._token = token
        self._timeout = timeout
        # Plain http is for the stand-in that the tests use. The settings refuse it.
        self._tls = None if parts.scheme == "http" else ssl.create_default_context()

    def _run(self, statements: Sequence[Statement]) -> list[list[Row]]:
        requests: list[dict[str, Any]] = [
            {"type": "execute", "stmt": {"sql": sql, "args": [_to_json(arg) for arg in args]}}
            for sql, args in statements
        ]
        answer = self._send({"baton": None, "requests": [*requests, {"type": "close"}]})
        try:
            results = answer["results"]
            if len(results) != len(requests) + 1:
                raise StoreDown("turso: incomplete answer")
            return [_rows(result) for result in results[:-1]]
        except (KeyError, TypeError, ValueError, AttributeError):
            raise StoreDown("turso: unexpected answer") from None

    def _send(self, body: dict[str, Any]) -> Any:
        connection = (
            http.client.HTTPConnection(self._host, timeout=self._timeout)
            if self._tls is None
            else http.client.HTTPSConnection(self._host, timeout=self._timeout, context=self._tls)
        )
        try:
            connection.request(
                "POST",
                "/v2/pipeline",
                json.dumps(body),
                {"Authorization": f"Bearer {self._token}", "Content-Type": "application/json"},
            )
            response = connection.getresponse()
            if response.status != 200:
                raise StoreDown(f"turso: status {response.status}")
            data = response.read(MAX_ANSWER_BYTES + 1)
            if len(data) > MAX_ANSWER_BYTES:
                raise StoreDown("turso: answer too large")
            return json.loads(data)
        except (OSError, http.client.HTTPException, ValueError) as exc:
            # Only the kind of error: a message could quote the address or the token.
            raise StoreDown(f"turso: {type(exc).__name__}") from None
        finally:
            connection.close()


def _rows(result: Any) -> list[Row]:
    if result["type"] != "ok":
        raise StoreDown(f"turso: statement refused, code {result['error'].get('code')}")
    return [tuple(_from_json(v) for v in row) for row in result["response"]["result"]["rows"]]


def _to_json(value: Value) -> dict[str, Any]:
    if value is None:
        return {"type": "null"}
    if isinstance(value, int):
        return {"type": "integer", "value": str(value)}
    if isinstance(value, float):
        return {"type": "float", "value": value}
    return {"type": "text", "value": value}


def _from_json(value: dict[str, Any]) -> Value:
    kind = value["type"]
    if kind == "null":
        return None
    if kind == "integer":
        return int(value["value"])
    if kind == "float":
        return float(value["value"])
    if kind == "text":
        return str(value["value"])
    raise ValueError
