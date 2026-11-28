"""Anonymous visitor identity for the public demo.

There are no accounts, so each browser gets a random visitor id in an HMAC-signed, HttpOnly
cookie. In public mode every incident belongs to the visitor who injected it: visitors only see,
stream and approve/reject their own incidents, and quotas are counted per visitor and per
(salted, hashed) client IP. Outside public mode this module is inert and everything is shared.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets

from fastapi import Request, Response

from helix.config import Settings

COOKIE = "helix_vid"
COOKIE_MAX_AGE_S = 30 * 24 * 3600


def _mac(value: str, secret: str) -> str:
    return hmac.new(secret.encode(), value.encode(), hashlib.sha256).hexdigest()[:32]


def sign(visitor_id: str, secret: str) -> str:
    return f"{visitor_id}.{_mac(visitor_id, secret)}"


def verify(token: str | None, secret: str) -> str | None:
    if not token or "." not in token:
        return None
    visitor_id, mac = token.rsplit(".", 1)
    if len(visitor_id) != 32 or not hmac.compare_digest(mac, _mac(visitor_id, secret)):
        return None
    return visitor_id


def resolve_visitor(request: Request, response: Response, settings: Settings) -> str | None:
    if not settings.public_mode:
        return None
    secret = settings.session_secret or ""
    visitor_id = verify(request.cookies.get(COOKIE), secret)
    if visitor_id is None:
        visitor_id = secrets.token_hex(16)
        proto = request.headers.get("x-forwarded-proto", request.url.scheme)
        response.set_cookie(
            COOKIE,
            sign(visitor_id, secret),
            max_age=COOKIE_MAX_AGE_S,
            httponly=True,
            samesite="lax",
            secure=proto == "https",
            path="/",
        )
    return visitor_id


def client_hash(request: Request, settings: Settings) -> str | None:
    """Salted hash of the client IP (raw IPs are never stored)."""
    ip: str | None = None
    if settings.trust_proxy_headers:
        forwarded = request.headers.get("x-forwarded-for")
        ip = forwarded.split(",")[0].strip() if forwarded else request.headers.get("x-real-ip")
    if not ip and request.client is not None:
        ip = request.client.host
    if not ip:
        return None
    return _mac(ip, settings.session_secret or "helix")
