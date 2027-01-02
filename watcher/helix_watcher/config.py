"""Read and validate `helix.yml`.

Validation collects every problem before failing, and each message names the place in the file
and what to write instead, so one edit is usually enough to fix the file.
"""

from __future__ import annotations

import difflib
import json
import re
from collections.abc import Hashable, Mapping
from dataclasses import dataclass, field, replace
from enum import StrEnum
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml

MAX_CHECKS = 50
MAX_NAME_LENGTH = 80
MAX_TIMEOUT_SECONDS = 180
#: Reading and form-style methods only. A watcher has no business sending PUT or DELETE.
METHODS = ("GET", "HEAD", "POST")

#: Two unrelated operators, so one of them having a bad day is not mistaken for the runner's
#: network being down.
DEFAULT_CONTROL_URLS = (
    "https://www.gstatic.com/generate_204",
    "https://www.cloudflare.com/cdn-cgi/trace",
)

#: owner/name on GitHub. Names of managed company accounts contain an underscore.
REPOSITORY = re.compile(r"[A-Za-z0-9_-]+/[A-Za-z0-9._-]+")

type JsonScalar = str | int | float | bool | None


class Host(StrEnum):
    VERCEL = "vercel"
    RENDER = "render"
    GENERIC = "generic"


#: A free Render service that is asleep takes about a minute to answer (63 s observed).
DEFAULT_TIMEOUT_SECONDS = {Host.VERCEL: 30.0, Host.RENDER: 120.0, Host.GENERIC: 30.0}

_HOST_SUFFIXES = {".vercel.app": Host.VERCEL, ".onrender.com": Host.RENDER}


class ConfigError(Exception):
    """`helix.yml` cannot be used. `problems` holds one readable line per mistake."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("\n".join(problems))
        self.problems = problems


@dataclass(frozen=True)
class Check:
    name: str
    url: str
    timeout: float
    method: str = "GET"
    expect_status: tuple[int, ...] = (200,)
    expect_text: str | None = None
    expect_json: Mapping[str, JsonScalar] = field(default_factory=dict)
    body: bytes | None = None
    body_type: str | None = None
    #: The owner of the settings file wants this host checked although it is not public.
    allow_private: bool = False


@dataclass(frozen=True)
class Site:
    name: str
    host: Host
    checks: tuple[Check, ...]
    repo: str | None = None


@dataclass(frozen=True)
class Config:
    sites: tuple[Site, ...]
    control_urls: tuple[str, ...] = DEFAULT_CONTROL_URLS


def load_config(path: Path) -> Config:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ConfigError(
            [f"{path} does not exist. Create it, or pass its location with --config."]
        ) from None
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError([f"{path} cannot be read: {exc}"]) from None
    return parse_config(text)


def parse_config(text: str) -> Config:
    try:
        data = yaml.load(text, Loader=_Loader)
    except yaml.YAMLError as exc:
        raise ConfigError([_yaml_problem(exc)]) from None
    except (RecursionError, ValueError) as exc:
        raise ConfigError([f"the file is not valid YAML: {exc}"]) from None
    return _Reader().config(data)


class _Loader(yaml.SafeLoader):
    """A safe loader that also refuses a key written twice, which YAML would silently drop."""

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Hashable, Any]:
        seen: set[object] = set()
        for key_node, _ in node.value:
            if not isinstance(key_node, yaml.ScalarNode):
                continue
            if key_node.value in seen:
                raise yaml.constructor.ConstructorError(
                    None, None, f"'{key_node.value}' is written twice", key_node.start_mark
                )
            seen.add(key_node.value)
        return super().construct_mapping(node, deep=deep)


def _yaml_problem(exc: yaml.YAMLError) -> str:
    if isinstance(exc, yaml.MarkedYAMLError) and exc.problem_mark is not None:
        mark = exc.problem_mark
        return (
            f"line {mark.line + 1}, column {mark.column + 1}: {exc.problem}. "
            "Check the indentation (spaces, not tabs) and quotes around there."
        )
    return f"the file is not valid YAML: {exc}"


class _Reader:
    """Turns parsed YAML into a Config, noting every problem on the way."""

    def __init__(self) -> None:
        self.problems: list[str] = []

    def config(self, data: object) -> Config:
        if not isinstance(data, dict):
            raise ConfigError(["the file must start with 'sites:', followed by a list of sites"])
        self._known_keys(data, {"sites", "control_urls"}, "top level")
        sites = [
            site
            for index, raw in enumerate(self._list(data.get("sites"), "sites", "site"))
            if (site := self._site(raw, f"sites[{index + 1}]")) is not None
        ]
        self._unique([s.name for s in sites], "sites", "site")
        if sum(len(s.checks) for s in sites) > MAX_CHECKS:
            self._problem("sites", f"more than {MAX_CHECKS} checks; split them over two files")
        controls: tuple[str, ...] = DEFAULT_CONTROL_URLS
        if "control_urls" in data:
            raw_urls = self._list(data["control_urls"], "control_urls", "URL")
            controls = tuple(
                self._url(u, f"control_urls[{i + 1}]") or "" for i, u in enumerate(raw_urls)
            )
        if self.problems:
            raise ConfigError(self.problems)
        return Config(tuple(sites), controls)

    def _site(self, raw: object, where: str) -> Site | None:
        if not isinstance(raw, dict):
            self._problem(where, "must have a 'name:' and a 'checks:' list")
            return None
        name = self._name(raw.get("name"), where)
        if name:
            where = f"{where} ({name})"
        self._known_keys(raw, {"name", "host", "repo", "allow_private", "checks"}, where)
        repo = self._repo(raw.get("repo"), where)
        raw_checks = self._list(raw.get("checks"), f"{where} checks", "check")
        host = self._host(raw.get("host"), raw_checks, where)
        private = raw.get("allow_private", False)
        if not isinstance(private, bool):
            self._problem(f"{where} allow_private", "must be true or false, without quotes")
            private = False
        checks = [
            replace(check, allow_private=private)
            for index, raw_check in enumerate(raw_checks)
            if (check := self._check(raw_check, host, f"{where} checks[{index + 1}]")) is not None
        ]
        self._unique([c.name for c in checks], f"{where} checks", "check")
        return Site(name=name, host=host, checks=tuple(checks), repo=repo)

    def _check(self, raw: object, host: Host, where: str) -> Check | None:
        if isinstance(raw, str):  # a bare URL is enough for the common case
            raw = {"url": raw}
        if not isinstance(raw, dict):
            self._problem(where, "must be a URL, or a block with 'url:'")
            return None
        allowed = {"name", "url", "method", "timeout", "body"}
        self._known_keys(raw, allowed | {"expect_status", "expect_text", "expect_json"}, where)
        url = self._url(raw.get("url"), f"{where} url") or ""
        name = self._name(raw["name"], where) if "name" in raw else (urlsplit(url).path or "/")
        method = self._method(raw.get("method", "GET"), where)
        body, body_type = self._body(raw.get("body"), method, where)
        text = raw.get("expect_text")
        if text is not None and (not isinstance(text, str) or not text):
            self._problem(f"{where} expect_text", "must be text; put quotes around it")
            text = None
        expect_json = self._expect_json(raw.get("expect_json"), where)
        if method == "HEAD" and (text or expect_json):
            self._problem(where, "a HEAD response has no body to compare; use method: GET")
        return Check(
            name=name[:MAX_NAME_LENGTH],
            url=url,
            timeout=self._timeout(raw.get("timeout"), host, where),
            method=method,
            expect_status=self._statuses(raw.get("expect_status", 200), where),
            expect_text=text,
            expect_json=expect_json,
            body=body,
            body_type=body_type,
        )

    def _name(self, value: object, where: str) -> str:
        if not isinstance(value, str) or not value.strip():
            self._problem(f"{where} name", 'is missing or not text, for example name: "My shop"')
            return ""
        name = value.strip()
        if len(name) > MAX_NAME_LENGTH or not name.isprintable():
            self._problem(f"{where} name", f"must be one line of at most {MAX_NAME_LENGTH} letters")
            return ""
        return name

    def _host(self, value: object, raw_checks: list[object], where: str) -> Host:
        if value is None:
            return _host_of_checks(raw_checks)
        if isinstance(value, str) and value.lower() in list(Host):
            return Host(value.lower())
        self._problem(f"{where} host", f"must be one of: {', '.join(Host)} (got {value!r})")
        return Host.GENERIC

    def _repo(self, value: object, where: str) -> str | None:
        if value is None:
            return None
        if isinstance(value, str) and REPOSITORY.fullmatch(value):
            return value
        self._problem(f"{where} repo", f"must look like owner/name (got {value!r})")
        return None

    def _url(self, value: object, where: str) -> str | None:
        if value is None:
            self._problem(where, "is missing, for example url: https://example.com/")
            return None
        if not isinstance(value, str) or not re.fullmatch(r"https?://[!-~]+", value):
            self._problem(
                where,
                "must be a full address starting with https:// or http://, without spaces "
                "(write other letters percent-encoded)",
            )
            return None
        try:
            parts = urlsplit(value)
            host, _ = parts.hostname, parts.port
        except ValueError as exc:
            self._problem(where, f"is not a valid address: {exc}")
            return None
        if not host or not valid_hostname(host):
            self._problem(where, "has no valid host name")
            return None
        if parts.username is not None or parts.password is not None:
            self._problem(where, "must not contain a user name or password; this file is public")
            return None
        return value

    def _method(self, value: object, where: str) -> str:
        if isinstance(value, str) and value.upper() in METHODS:
            return value.upper()
        self._problem(f"{where} method", f"must be one of: {', '.join(METHODS)} (got {value!r})")
        return "GET"

    def _body(self, value: object, method: str, where: str) -> tuple[bytes | None, str | None]:
        if value is None:
            return None, None
        if method != "POST":
            self._problem(f"{where} body", "can only be sent with method: POST")
            return None, None
        if isinstance(value, str):
            return value.encode(), "text/plain; charset=utf-8"
        try:
            return json.dumps(value).encode(), "application/json"
        except (TypeError, ValueError):
            self._problem(f"{where} body", "has a value JSON cannot hold; quote dates and times")
            return None, None

    def _statuses(self, value: object, where: str) -> tuple[int, ...]:
        values = value if isinstance(value, list) else [value]
        statuses = [v for v in values if type(v) is int and 100 <= v <= 599]
        if not values or len(statuses) != len(values):
            self._problem(
                f"{where} expect_status",
                f"must be a status code such as 200, or a list such as [200, 204] (got {value!r})",
            )
            return (200,)
        return tuple(statuses)

    def _expect_json(self, value: object, where: str) -> dict[str, JsonScalar]:
        if value is None:
            return {}
        where = f"{where} expect_json"
        if not isinstance(value, dict) or not value:
            self._problem(where, "must list fields and values, for example 'status: ok'")
            return {}
        expected: dict[str, JsonScalar] = {}
        for key, item in value.items():
            if isinstance(item, str | int | float | bool | None):
                expected[str(key)] = item
            else:
                self._problem(
                    f"{where} {key}",
                    "must be plain text, a number, true, false or null. "
                    "For a nested field use dots: 'checks.database: true'",
                )
        return expected

    def _timeout(self, value: object, host: Host, where: str) -> float:
        if value is None:
            return DEFAULT_TIMEOUT_SECONDS[host]
        # `1 <= nan` is false, so not-a-number is refused too.
        if type(value) in (int, float) and 1 <= value <= MAX_TIMEOUT_SECONDS:  # type: ignore[operator]
            return float(value)  # type: ignore[arg-type]
        self._problem(
            f"{where} timeout",
            f"must be a number of seconds from 1 to {MAX_TIMEOUT_SECONDS} (got {value!r})",
        )
        return DEFAULT_TIMEOUT_SECONDS[host]

    def _list(self, value: object, where: str, item: str) -> list[object]:
        if isinstance(value, list) and value:
            return value
        self._problem(where, f"must be a list with at least one {item}, each starting with '- '")
        return []

    def _known_keys(self, data: dict[Any, Any], known: set[str], where: str) -> None:
        for key in data:
            if key not in known:
                close = difflib.get_close_matches(str(key), known, n=1)
                hint = (
                    f"did you mean '{close[0]}'?" if close else f"use: {', '.join(sorted(known))}"
                )
                self._problem(where, f"'{key}' is not a setting here; {hint}")

    def _unique(self, names: list[str], where: str, item: str) -> None:
        for name in sorted({n for n in names if n and names.count(n) > 1}):
            self._problem(where, f"two entries are called '{name}'; give each {item} its own name")

    def _problem(self, where: str, message: str) -> None:
        self.problems.append(f"{where}: {message}")


def valid_hostname(host: str) -> bool:
    if ":" in host:  # an IPv6 address; urlsplit has already checked the brackets
        return True
    labels = host.removesuffix(".").split(".")
    return len(host) <= 253 and all(re.fullmatch(r"[A-Za-z0-9_-]{1,63}", x) for x in labels)


def _host_of_checks(raw_checks: list[object]) -> Host:
    """The host type from a well-known address, so a sleeping Render site gets its long timeout."""
    for raw in raw_checks:
        url = raw.get("url") if isinstance(raw, dict) else raw
        if not isinstance(url, str):
            continue
        if (host := guess_host(url)) is not Host.GENERIC:
            return host
    return Host.GENERIC


def guess_host(url: str) -> Host:
    try:
        hostname = (urlsplit(url).hostname or "").removesuffix(".")
    except ValueError:
        return Host.GENERIC
    for suffix, host in _HOST_SUFFIXES.items():
        if hostname.endswith(suffix):
            return host
    return Host.GENERIC
