"""Refuse to touch secret-bearing paths at the tool layer.

Model judgement is not a security boundary. The same agent can read files and
send mail, so one bad tool call (or a prompt injection) can turn into
exfiltration. These rules deny high-value targets by path, by filename, and by
the *resolved* target of a symlink. They are deliberately strict: the agent
loses the ability to read ``~/.ssh``, ``~/.aws``, ``.env``, key files, etc.

Used by the email attachment resolver, the file tools, and the shell guard.
"""
from __future__ import annotations

import os
import pathlib
import re

# Directories that hold credentials/keys. Checked relative to $HOME.
_SENSITIVE_DIRS = (
    ".ssh", ".aws", ".gnupg", ".gpg", ".kube", ".docker", ".hermes",
    ".mahoraga", ".password-store", ".config/gh", ".config/gcloud",
    ".local/share/keyrings",
)

# Exact (lowercase) filenames that are credentials.
_SENSITIVE_NAMES = {
    ".env", ".netrc", ".pgpass", ".npmrc", ".pypirc", ".my.cnf",
    "credentials", "credentials.json", "secrets", "secrets.json",
    "service_account.json", "token", "tokens.json", "auth.json",
}

# Private-key filename prefixes (id_rsa, id_ed25519, id_ed25519_work, ...).
_SENSITIVE_PREFIXES = ("id_rsa", "id_dsa", "id_ecdsa", "id_ed25519")

# Key/credential file types.
_SENSITIVE_SUFFIXES = (
    ".pem", ".key", ".p12", ".pfx", ".kdbx", ".jks", ".keystore",
    ".ovpn", ".mobileconfig", ".ppk", ".gpg", ".asc",
)

# Never attach/read system files that commonly hold secrets.
_DENY_ROOTS = ("/etc", "/root", "/boot", "/proc", "/sys", "/dev")

# Shell commands that name a sensitive path/file. Best-effort: it stops the
# obvious "cat ~/.ssh/id_ed25519" class, not determined obfuscation.
_SECRET_CMD = re.compile(
    r"(?:^|[\s'\"=:(])(?:~|\$HOME|/home/[^/\s]+)?/?"
    r"(?:\.ssh|\.aws|\.gnupg|\.gpg|\.kube|\.docker|\.hermes|\.mahoraga|"
    r"\.password-store|\.config/gh|\.config/gcloud)(?:/|\b)"
    r"|\b(?:id_rsa|id_dsa|id_ecdsa|id_ed25519(?:[_-][\w-]+)?)\b"
    r"|(?:^|[\s'\"=:(])\.env(?:\.[\w-]+)?\b"
    r"|\b(?:credentials|secrets)(?:\.json)?\b"
    r"|\b[\w.-]+\.(?:pem|key|p12|pfx|kdbx|jks|keystore|ovpn|ppk|gpg|asc)\b",
    re.I,
)


def _reason_for(p: pathlib.Path, home: pathlib.Path) -> str | None:
    s = str(p)
    for root in _DENY_ROOTS:
        if s == root or s.startswith(root + os.sep):
            return f"sensitive system path {root}"
    try:
        rel = p.relative_to(home)
        rel_s = str(rel).replace(os.sep, "/")
        for d in _SENSITIVE_DIRS:
            if rel_s == d or rel_s.startswith(d + "/"):
                return f"sensitive directory ~/{d}"
    except ValueError:
        pass
    name = p.name
    low = name.lower()
    if low in _SENSITIVE_NAMES or low.startswith(".env"):
        return f"sensitive file {name!r}"
    for pref in _SENSITIVE_PREFIXES:
        if low.startswith(pref):
            return f"sensitive key file {name!r}"
    if low.endswith(_SENSITIVE_SUFFIXES):
        return f"sensitive file type {p.suffix!r}"
    for part in p.parts:
        if part.startswith(".") and part not in (".", ".."):
            return f"hidden path component {part!r}"
    return None


def is_sensitive_path(path) -> str | None:
    """Return a short reason if *path* must not be read/attached/written."""
    home = pathlib.Path(os.path.expanduser("~"))
    p = pathlib.Path(os.path.expanduser(str(path)))
    try:
        resolved = p.resolve()
    except (OSError, RuntimeError):
        resolved = p
    for cand in (p, resolved):
        reason = _reason_for(cand, home)
        if reason:
            return reason
    return None


def command_reason(command: str) -> str | None:
    """Return a short reason if a shell command names a sensitive path."""
    if _SECRET_CMD.search(command or ""):
        return "command references a sensitive path or key file"
    return None
