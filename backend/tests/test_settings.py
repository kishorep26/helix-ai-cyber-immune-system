from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from helix.settings import Settings, SettingsError
from helix.store import SqliteStore, StopGapStore
from helix.turso import TursoStore

GOOD = {
    "HELIX_ENV": "production",
    "HELIX_CONTACT": "https://helix.example/about-checks",
    "HELIX_SALT": "planted-salt-planted-salt-planted-salt",
    "TURSO_DATABASE_URL": "libsql://helix-someone.turso.io",
    "TURSO_AUTH_TOKEN": "planted-token",
}

LOCAL = {"HELIX_ENV": "local"}


def test_local_defaults_are_safe() -> None:
    first, second = Settings.from_env(LOCAL), Settings.from_env(LOCAL)
    assert (first.production, first.paused, first.store) == (False, False, "sqlite")
    assert isinstance(first.open_store(), SqliteStore)
    assert len(first.salt) >= 32
    assert first.salt != second.salt


def test_production() -> None:
    settings = Settings.from_env(GOOD)
    assert settings.production
    assert settings.turso_url == "https://helix-someone.turso.io"
    assert isinstance(settings.open_store(), TursoStore)
    assert "planted" not in repr(settings)


@pytest.mark.parametrize(
    ("change", "named"),
    [
        ({"HELIX_SALT": ""}, "HELIX_SALT"),
        ({"HELIX_SALT": "planted-short"}, "HELIX_SALT"),
        ({"HELIX_CONTACT": ""}, "HELIX_CONTACT"),
        ({"HELIX_CONTACT": "http://planted.example/"}, "HELIX_CONTACT"),
        ({"HELIX_CONTACT": "https:// planted"}, "HELIX_CONTACT"),
        ({"TURSO_DATABASE_URL": ""}, "TURSO_DATABASE_URL"),
        ({"TURSO_DATABASE_URL": "http://planted.example"}, "TURSO_DATABASE_URL"),
        ({"TURSO_DATABASE_URL": "https://planted@x.example"}, "TURSO_DATABASE_URL"),
        ({"TURSO_AUTH_TOKEN": ""}, "TURSO_AUTH_TOKEN"),
        ({"TURSO_AUTH_TOKEN": "planted\ntoken"}, "TURSO_AUTH_TOKEN"),
        ({"HELIX_STORE": "memory"}, "HELIX_ALLOW_STOPGAP_STORE"),
        ({"HELIX_STORE": "sqlite"}, "HELIX_ALLOW_STOPGAP_STORE"),
        ({"HELIX_STORE": "planted"}, "HELIX_STORE"),
        ({"HELIX_ENV": "planted"}, "HELIX_ENV"),
        ({"HELIX_PAUSED": "planted"}, "HELIX_PAUSED"),
        ({"HELIX_OWN_HOSTS": "https://planted/"}, "HELIX_OWN_HOSTS"),
    ],
)
def test_production_refuses_to_start(change: dict[str, str], named: str) -> None:
    with pytest.raises(SettingsError) as caught:
        Settings.from_env(GOOD | change)
    assert named in str(caught.value)
    assert "planted" not in str(caught.value)


def test_the_stop_gap_has_to_be_asked_for_twice() -> None:
    env = GOOD | {"HELIX_STORE": "memory", "HELIX_ALLOW_STOPGAP_STORE": "true"}
    assert isinstance(Settings.from_env(env).open_store(), StopGapStore)


@pytest.mark.parametrize("env", [{}, LOCAL | {"VERCEL": "1"}, LOCAL | {"VERCEL_ENV": "preview"}])
def test_local_rules_have_to_be_asked_for_and_not_on_the_platform(env: dict[str, str]) -> None:
    with pytest.raises(SettingsError, match="HELIX_SALT"):
        Settings.from_env(env)


WATCHING = GOOD | {
    "HELIX_WATCHING": "true",
    "CRON_SECRET": "planted-secret-planted-secret-planted",
    "HELIX_CHANNEL_KEY": "cGxhbnRlZC1rZXktb2YtdGhpcnR5LXR3by1ieXRlcyE=",
}


def test_watching_has_to_be_switched_on() -> None:
    assert not Settings.from_env(GOOD).watching
    settings = Settings.from_env(WATCHING)
    assert (settings.watching, settings.max_watches) == (True, 25)
    assert settings.status_pages == "https://helix.example/status/"
    assert "planted" not in repr(settings)
    assert WATCHING["HELIX_CHANNEL_KEY"] not in repr(settings)
    two = WATCHING | {"HELIX_CHANNEL_KEY": f"{'A' * 43}=, {WATCHING['HELIX_CHANNEL_KEY']}"}
    assert len(Settings.from_env(two | {"HELIX_MAX_WATCHES": "40"}).channel_keys) == 2


@pytest.mark.parametrize(
    ("change", "named"),
    [
        ({"HELIX_STORE": "memory", "HELIX_ALLOW_STOPGAP_STORE": "true"}, "HELIX_WATCHING"),
        ({"HELIX_STORE": "sqlite", "HELIX_ALLOW_STOPGAP_STORE": "true"}, "HELIX_WATCHING"),
        ({"HELIX_WATCHING": "planted"}, "HELIX_WATCHING"),
        ({"CRON_SECRET": ""}, "CRON_SECRET"),
        ({"CRON_SECRET": "planted-short"}, "CRON_SECRET"),
        ({"HELIX_CHANNEL_KEY": ""}, "HELIX_CHANNEL_KEY"),
        ({"HELIX_CHANNEL_KEY": "planted"}, "HELIX_CHANNEL_KEY"),
        ({"HELIX_CHANNEL_KEY": "cGxhbnRlZA=="}, "HELIX_CHANNEL_KEY"),
        ({"HELIX_MAX_WATCHES": "planted"}, "HELIX_MAX_WATCHES"),
        ({"HELIX_MAX_WATCHES": "-1"}, "HELIX_MAX_WATCHES"),
        ({"HELIX_MAX_WATCHES": "501"}, "HELIX_MAX_WATCHES"),
    ],
)
def test_watching_refuses_to_start(change: dict[str, str], named: str) -> None:
    with pytest.raises(SettingsError) as caught:
        Settings.from_env(WATCHING | change)
    assert named in str(caught.value)
    assert "planted" not in str(caught.value)


def test_watching_works_locally_with_a_file() -> None:
    keys = ("HELIX_WATCHING", "CRON_SECRET", "HELIX_CHANNEL_KEY")
    settings = Settings.from_env(LOCAL | {key: WATCHING[key] for key in keys})
    assert (settings.watching, settings.store) == (True, "sqlite")
    with pytest.raises(SettingsError, match="HELIX_WATCHING"):
        Settings.from_env(LOCAL | {key: WATCHING[key] for key in keys} | {"HELIX_STORE": "memory"})


def test_every_name_of_the_deployment_is_helix_itself() -> None:
    settings = Settings.from_env(
        GOOD
        | {"HELIX_OWN_HOSTS": "a.example, B.example", "VERCEL_URL": "helix-1.vercel.app",
           "VERCEL_BRANCH_URL": "helix-git-web.vercel.app",
           "VERCEL_PROJECT_PRODUCTION_URL": "helix.vercel.app"}
    )  # fmt: skip
    assert settings.own_hosts == (
        "a.example", "b.example", "helix-1.vercel.app", "helix-git-web.vercel.app",
        "helix.vercel.app",
    )  # fmt: skip


def test_the_region_comes_from_the_platform() -> None:
    assert Settings.from_env(GOOD | {"VERCEL_REGION": "iad1"}).region == "iad1"


@pytest.mark.parametrize("value", ["true", "TRUE", "1", "on", "yes"])
def test_the_off_switch(value: str) -> None:
    assert Settings.from_env(LOCAL | {"HELIX_PAUSED": value}).paused


def start(extra: dict[str, str], folder: Path) -> subprocess.CompletedProcess[str]:
    """Import the entry point in a new process, as the platform does."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("HELIX_", "TURSO_", "VERCEL"))}
    code = "import helix.api.asgi, helix_watcher; print(helix_watcher.__file__)"
    return subprocess.run(
        [sys.executable, "-c", code], cwd=folder, env=env | extra, capture_output=True, text=True
    )


def test_the_entry_point(tmp_path: Path) -> None:
    started = start(LOCAL | {"HELIX_SQLITE_PATH": str(tmp_path / "x.db")}, Path.cwd())
    assert started.returncode == 0, started.stderr
    assert json.loads(started.stdout.splitlines()[0])["event"] == "start"
    refused = start(GOOD | {"HELIX_SALT": "planted-short"}, Path.cwd())
    assert refused.returncode != 0
    assert "HELIX_SALT" in refused.stderr
    assert "planted" not in refused.stderr


def test_a_copy_of_the_engine_next_to_the_service_is_used_first(tmp_path: Path) -> None:
    """The other layout: the service folder alone, with the engine copied into it."""
    backend = Path(__file__).resolve().parents[1]
    (tmp_path / "helix").symlink_to(backend / "helix")
    (tmp_path / "helix_watcher").symlink_to(backend.parent / "watcher" / "helix_watcher")
    started = start(LOCAL | {"HELIX_SQLITE_PATH": str(tmp_path / "x.db")}, tmp_path)
    assert started.returncode == 0, started.stderr
    assert started.stdout.splitlines()[-1].startswith(str(tmp_path))
