"""Everything that can be set from outside, read from environment variables and checked at start.

A message about a wrong setting names the variable and never repeats its value.
"""

from __future__ import annotations

import base64
import binascii
import os
import re
import secrets
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from helix.engine import Hosted
from helix.store import SqliteStore, StopGapStore, Store
from helix.turso import TursoStore

MIN_SECRET_CHARS = 32
DEFAULT_MAX_WATCHES = 25
#: Far more than one tick can check in its two minutes. It only catches typing mistakes.
MOST_WATCHES = 500
_YES_NO = {"true": True, "yes": True, "on": True, "1": True} | {
    "false": False, "no": False, "off": False, "0": False, "": False,
}  # fmt: skip
#: Names under which the platform says where this deployment can be reached.
_PLATFORM_HOSTS = ("VERCEL_URL", "VERCEL_BRANCH_URL", "VERCEL_PROJECT_PRODUCTION_URL")


def _all_deployments(url: str) -> list[str]:
    """Every deployment of a project keeps an address of its own, and so does each branch. The
    platform names only those of this deployment, but all are made alike:
    https://vercel.com/docs/deployments/generated-urls
    """
    parts = re.fullmatch(r"(.+?)-[a-z0-9]{9}-(.+\.vercel\.app)", url)
    return [f"{parts[1]}-*-{parts[2]}", f"{parts[1]}-{parts[2]}"] if parts else []


def _is_channel_key(text: str) -> bool:
    """Whether this is a key as `cryptography` makes them: 32 bytes, written in base64."""
    try:
        return len(base64.b64decode(text, altchars=b"-_", validate=True)) == 32
    except (binascii.Error, ValueError):
        return False


class SettingsError(Exception):
    """Helix must not start like this."""


@dataclass(frozen=True)
class Settings:
    contact: str
    own_hosts: tuple[str, ...] = ()
    salt: str = field(default="", repr=False)
    store: str = "sqlite"
    sqlite_path: str = ""
    turso_url: str = ""
    turso_token: str = field(default="", repr=False)
    paused: bool = False
    #: Only then may a header say who the visitor is.
    production: bool = False
    region: str | None = None
    watching: bool = False
    max_watches: int = DEFAULT_MAX_WATCHES
    #: The first one encrypts. The others can still read what was encrypted with them.
    channel_keys: tuple[str, ...] = field(default=(), repr=False)
    cron_secret: str = field(default="", repr=False)

    @property
    def status_pages(self) -> str:
        """Where the public page of a watch is, up to its id."""
        parts = urlsplit(self.contact)
        return f"{parts.scheme}://{parts.netloc}/status/"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        env = os.environ if env is None else env
        wrong: list[str] = []

        def get(name: str, default: str = "") -> str:
            return env.get(name, "").strip() or default

        def yes(name: str) -> bool:
            answer = _YES_NO.get(get(name).lower())
            if answer is None:
                wrong.append(f"{name} must be true or false")
            return bool(answer)

        mode = get("HELIX_ENV", "production")
        if mode not in ("local", "production"):
            wrong.append("HELIX_ENV must be local or production")
        # Local rules have to be asked for, and never apply on the platform. The platform only says
        # that it is one when a box in its settings is ticked, so silence means production.
        production = mode != "local" or bool(get("VERCEL") or get("VERCEL_ENV"))

        contact = get("HELIX_CONTACT")
        if not contact and production:
            wrong.append("HELIX_CONTACT is missing: the full address of the page about the checks")
        elif production and not contact.startswith("https://"):
            wrong.append("HELIX_CONTACT must start with https://")
        contact = contact or "http://localhost:3000/about-checks"

        hosts = [h.strip().lower() for h in get("HELIX_OWN_HOSTS").split(",") if h.strip()]
        if not all(re.fullmatch(r"[a-z0-9.-]+", host) for host in hosts):
            wrong.append("HELIX_OWN_HOSTS must be host names separated by commas")
        hosts += [get(name).lower() for name in _PLATFORM_HOSTS if get(name)]
        hosts += _all_deployments(get("VERCEL_URL").lower())
        try:
            Hosted(contact=contact, own_hosts=tuple(hosts))
        except ValueError:
            wrong.append("HELIX_CONTACT must be a full web address")

        salt = get("HELIX_SALT")
        if not salt and not production:
            salt = secrets.token_hex(32)  # counts then start again with every start
        elif not salt:
            wrong.append("HELIX_SALT is missing: a long random text")
        elif len(salt) < MIN_SECRET_CHARS:
            wrong.append(f"HELIX_SALT must have at least {MIN_SECRET_CHARS} characters")

        store = get("HELIX_STORE", "turso" if production else "sqlite")
        url = re.sub(r"^libsql://", "https://", get("TURSO_DATABASE_URL"))
        token = get("TURSO_AUTH_TOKEN")
        allowed = yes("HELIX_ALLOW_STOPGAP_STORE")
        if store not in ("sqlite", "turso", "memory"):
            wrong.append("HELIX_STORE must be sqlite, turso or memory")
        elif store == "turso":
            if not re.fullmatch(r"https://[A-Za-z0-9.-]+(?::[0-9]+)?/?", url):
                wrong.append("TURSO_DATABASE_URL is missing or not a libsql:// or https:// address")
            if not re.fullmatch(r"[!-~]+", token):
                wrong.append("TURSO_AUTH_TOKEN is missing or not valid")
        elif production and not allowed:
            wrong.append(
                f"HELIX_STORE={store} does not hold the limits across several servers. Use turso, "
                "or accept that for now with HELIX_ALLOW_STOPGAP_STORE=true"
            )

        paused = yes("HELIX_PAUSED")

        watching = yes("HELIX_WATCHING")
        most = get("HELIX_MAX_WATCHES", str(DEFAULT_MAX_WATCHES))
        if not re.fullmatch(r"[0-9]{1,3}", most) or int(most) > MOST_WATCHES:
            wrong.append(f"HELIX_MAX_WATCHES must be a number from 0 to {MOST_WATCHES}")
            most = "0"
        cron_secret = get("CRON_SECRET")
        keys = tuple(key.strip() for key in get("HELIX_CHANNEL_KEY").split(",") if key.strip())
        if watching:
            if store == "memory":
                wrong.append("HELIX_WATCHING needs a store that lasts: HELIX_STORE=turso")
            elif store == "sqlite" and production:
                wrong.append("HELIX_WATCHING needs HELIX_STORE=turso in production")
            if len(cron_secret) < MIN_SECRET_CHARS:
                wrong.append(
                    f"CRON_SECRET must have at least {MIN_SECRET_CHARS} characters for watching"
                )
            if not keys or not all(_is_channel_key(key) for key in keys):
                wrong.append("HELIX_CHANNEL_KEY is missing or not a key of 32 bytes in base64")
        if wrong:
            raise SettingsError("Helix cannot start: " + "; ".join(wrong))
        return cls(
            contact=contact,
            own_hosts=tuple(dict.fromkeys(hosts)),
            salt=salt,
            store=store,
            sqlite_path=get(
                "HELIX_SQLITE_PATH", str(Path(tempfile.gettempdir()) / "helix-local.db")
            ),
            turso_url=url,
            turso_token=token,
            paused=paused,
            production=production,
            region=get("VERCEL_REGION") or None,
            watching=watching,
            max_watches=int(most),
            channel_keys=keys,
            cron_secret=cron_secret,
        )

    def open_store(self) -> Store:
        if self.store == "turso":
            return TursoStore(self.turso_url, self.turso_token)
        if self.store == "memory":
            return StopGapStore()
        return SqliteStore(self.sqlite_path)
