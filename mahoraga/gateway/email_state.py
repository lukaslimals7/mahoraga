"""Email enable/disable gate — the security switch for the agent's email tools.

Design: the agent's email tools (read/send/reply) are **disabled unless the user
has manually started the email gateway**. Starting `python -m mahoraga.gateway`
writes a marker holding that process's PID; the tools refuse unless the PID is
alive. Stopping the gateway removes the marker, and a stale marker (process gone)
is treated as disabled and cleaned up.

So the gateway process is the capability grant: no gateway running → the agent
cannot touch the mailbox.
"""
from __future__ import annotations

import json
import os
import pathlib


def home() -> pathlib.Path:
    """Mahoraga's data dir (honours MAHORAGA_HOME, default ~/.mahoraga)."""
    return pathlib.Path(os.environ.get("MAHORAGA_HOME", os.path.expanduser("~/.mahoraga")))


def state_path() -> pathlib.Path:
    return home() / "email.enabled"


def _alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True          # exists, just owned by another user
    except OSError:
        return False
    return True


def enable(pid: int | None = None) -> pathlib.Path:
    """Mark email enabled for the given (default: this) process."""
    p = state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps({"pid": int(pid or os.getpid())}))
    os.chmod(tmp, 0o600)
    os.replace(tmp, p)
    return p


def disable() -> None:
    """Clear the marker (idempotent)."""
    try:
        state_path().unlink()
    except FileNotFoundError:
        pass


def status() -> dict:
    """Return {'enabled': bool, ...}; cleans up a stale marker."""
    p = state_path()
    try:
        data = json.loads(p.read_text())
    except (OSError, ValueError):
        return {"enabled": False}
    pid = int(data.get("pid", 0))
    if not _alive(pid):
        try:
            p.unlink()       # stale: the gateway that wrote it is gone
        except OSError:
            pass
        return {"enabled": False, "stale_pid": pid}
    return {"enabled": True, "pid": pid}


def is_enabled() -> bool:
    return bool(status().get("enabled"))
