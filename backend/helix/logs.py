"""One JSON line per event, on standard output, where the platform collects it.

Callers pass facts they chose, never a whole request, an exception's text or a typed address.
"""

from __future__ import annotations

import json
import traceback


def log(event: str, **facts: str | int | float | bool | None) -> None:
    print(json.dumps({"event": event, **facts}), flush=True)


def log_fault(event: str, exc: BaseException) -> None:
    """Say where a fault happened, but not its message, which can quote what somebody typed."""
    frames = traceback.extract_tb(exc.__traceback__)
    where = f"{frames[-1].filename.rpartition('/')[2]}:{frames[-1].lineno}" if frames else None
    log(event, error=type(exc).__name__, where=where)
