"""Shared, on-disk store for email drafts awaiting approval.

The gateway runs in its own process from the TUI. When new mail arrives it drafts
a threaded reply and must **not** send it — the human approves. This module is the
hand-off: the gateway saves a draft here, and the agent's ``email_pending`` /
``email_send`` tools (a different process) read, show and send it.

File lives at ``~/.mahoraga/email_drafts.json`` (honours ``MAHORAGA_HOME``), mode
600 because it contains mail content.
"""
from __future__ import annotations

import json
import os
import pathlib
import threading
import time

from . import email_state

_LOCK = threading.Lock()


def _path() -> pathlib.Path:
    return email_state.home() / "email_drafts.json"


def _read() -> dict:
    try:
        data = json.loads(_path().read_text())
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, ValueError, OSError):
        return {}


def _write(data: dict) -> None:
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    os.chmod(tmp, 0o600)
    os.replace(tmp, p)


def save(draft: dict) -> str:
    """Insert/replace a draft (keyed by its ``id``); returns the id."""
    did = str(draft["id"])
    with _LOCK:
        data = _read()
        item = dict(draft)
        item.setdefault("created", time.strftime("%Y-%m-%dT%H:%M:%S%z"))
        item["status"] = "draft"
        data[did] = item
        _write(data)
    return did


def all_drafts() -> list[dict]:
    """Every pending draft, oldest first."""
    with _LOCK:
        data = _read()
    return sorted(data.values(), key=lambda d: d.get("created", ""))


def get(did: str) -> dict | None:
    with _LOCK:
        return _read().get(str(did))


def remove(did: str) -> bool:
    with _LOCK:
        data = _read()
        hit = data.pop(str(did), None)
        if hit is not None:
            _write(data)
    return hit is not None


def count() -> int:
    with _LOCK:
        return len(_read())
