"""The one place that knows where the checking engine lives.

Three layouts work without any change here:
1. `helix_watcher` is installed (pip install ../watcher).
2. A copy of `watcher/helix_watcher` lies next to this package, in `backend/`.
3. `watcher/` lies next to `backend/`, as in the repository.
"""

from __future__ import annotations

import sys
from importlib.util import find_spec
from pathlib import Path
from urllib.parse import urlsplit

if find_spec("helix_watcher") is None:
    sys.path.append(str(Path(__file__).resolve().parents[2] / "watcher"))

from helix_watcher import __version__ as ENGINE_VERSION
from helix_watcher.config import DEFAULT_CONTROL_URLS, Check
from helix_watcher.guard import Hosted, NotAllowed, ascii_name
from helix_watcher.probe import MAX_BODY_BYTES_HOSTED, ErrorKind, Observation, probe
from helix_watcher.redact import redact, redact_url
from helix_watcher.web import WebResult, check_address, full_address, kept_silent

__all__ = [
    "DEFAULT_CONTROL_URLS",
    "ENGINE_VERSION",
    "MAX_BODY_BYTES_HOSTED",
    "Check",
    "ErrorKind",
    "Hosted",
    "NotAllowed",
    "Observation",
    "WebResult",
    "ascii_name",
    "check_address",
    "full_address",
    "host_of",
    "kept_silent",
    "probe",
    "redact",
    "redact_url",
    "user_agent",
]


def host_of(url: str) -> str:
    """The name of the site in an address, in the one spelling that is counted and compared."""
    return (urlsplit(url).hostname or "").removesuffix(".")


def user_agent(contact: str) -> str:
    """What checked sites see. A test compares it with what the engine really sends."""
    return f"helix-watcher/{ENGINE_VERSION} (+{contact})"
