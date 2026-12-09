"""Export / import a whole Mahoraga instance: memory + config (+ optional secrets).

Move your setup to a new machine in one file:

    python -m mahoraga.migrate export ~/mahoraga-backup.zip
    python -m mahoraga.migrate import ~/mahoraga-backup.zip

The bundle is a plain ZIP containing:
    config.json   providers, models, limits
    memory.md     persistent facts
    user.md       user profile
    signature.txt your email signature (if set)
    .env          ONLY with --with-secrets (API keys, app passwords)

SECURITY: a bundle can hold sensitive data. Without --with-secrets it carries no
keys (you re-add them on the new machine). With it, the .env goes in and anyone
holding the file can reach your accounts. The exported file is written mode 600
and you handle it at your own risk. Import writes a safety copy of anything it
overwrites first, and refuses path-traversal entries.
"""
from __future__ import annotations

import json
import os
import pathlib
import shutil
import sys
import time
import zipfile

DATA_FILES = ("config.json", "memory.md", "user.md", "signature.txt")
SECRET_FILES = (".env",)
ALLOWED = set(DATA_FILES) | set(SECRET_FILES) | {"MANIFEST.json"}
BUNDLE_VERSION = 1

WARNING = (
    "WARNING — this backup may contain sensitive data: your memory, provider "
    "config, and (if you include it) your .env with API keys and app passwords. "
    "Keep the file private and encrypted; anyone who has it may access your "
    "accounts. You proceed at your own risk."
)


def default_dir() -> pathlib.Path:
    return pathlib.Path.home() / ".mahoraga"


def _ts() -> str:
    return time.strftime("%Y%m%d-%H%M%S")


def export_bundle(dest=None, data_dir=None, include_secrets: bool = False) -> dict:
    """Write a bundle and return {path, files, includes_secrets, warning}."""
    d = pathlib.Path(data_dir).expanduser() if data_dir else default_dir()
    d.mkdir(parents=True, exist_ok=True)
    names = [n for n in DATA_FILES if (d / n).is_file()]
    if include_secrets:
        names += [n for n in SECRET_FILES if (d / n).is_file()]
    if not names:
        raise FileNotFoundError(f"nothing to back up in {d}")

    dest = pathlib.Path(dest).expanduser() if dest else d
    if dest.is_dir() or not dest.suffix:
        dest.mkdir(parents=True, exist_ok=True)
        dest = dest / f"mahoraga-backup-{_ts()}.zip"

    manifest = {
        "app": "mahoraga",
        "version": BUNDLE_VERSION,
        "created": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "includes_secrets": bool(include_secrets),
        "files": names,
        "warning": WARNING,
    }
    tmp = dest.with_name(dest.name + ".tmp")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("MANIFEST.json", json.dumps(manifest, indent=2))
        for n in names:
            z.writestr(n, (d / n).read_bytes())
    os.chmod(tmp, 0o600)
    os.replace(tmp, dest)
    return {"path": str(dest), "files": names,
            "includes_secrets": bool(include_secrets), "warning": WARNING}


def import_bundle(src, data_dir=None, include_secrets: bool = False,
                  backup: bool = True) -> dict:
    """Restore a bundle into data_dir. Returns a report dict.

    Skips .env unless include_secrets is True, even if the bundle has one.
    Copies anything it will overwrite into ``.migrate-backup-<ts>/`` first.
    """
    d = pathlib.Path(data_dir).expanduser() if data_dir else default_dir()
    src = pathlib.Path(src).expanduser()
    if not src.is_file():
        raise FileNotFoundError(f"no such bundle: {src}")

    with zipfile.ZipFile(src) as z:
        names = z.namelist()
        for n in names:
            if n not in ALLOWED:
                raise ValueError(f"unsafe entry in bundle (path traversal?): {n!r}")
        if "MANIFEST.json" not in names:
            raise ValueError("not a Mahoraga bundle — MANIFEST.json missing")
        manifest = json.loads(z.read("MANIFEST.json"))
        if manifest.get("app") != "mahoraga":
            raise ValueError("not a Mahoraga bundle (app != mahoraga)")

        d.mkdir(parents=True, exist_ok=True)
        to_write = [n for n in names if n != "MANIFEST.json"]
        skipped_secrets = []
        if not include_secrets:
            skipped_secrets = [n for n in to_write if n in SECRET_FILES]
            to_write = [n for n in to_write if n not in SECRET_FILES]

        safety = None
        if backup and any((d / n).exists() for n in to_write):
            safety = d / f".migrate-backup-{_ts()}"
            safety.mkdir(parents=True, exist_ok=True)
            for n in to_write:
                if (d / n).exists():
                    shutil.copy2(d / n, safety / n)

        written = []
        for n in to_write:
            target = d / n
            target.write_bytes(z.read(n))
            os.chmod(target, 0o600 if n in SECRET_FILES else 0o644)
            written.append(n)

    return {
        "written": written,
        "skipped_secrets": skipped_secrets,
        "safety_dir": str(safety) if safety else None,
        "includes_secrets": bool(include_secrets),
        "warning": WARNING,
    }


def main(argv: list[str] | None = None) -> int:
    import argparse
    p = argparse.ArgumentParser(
        prog="python -m mahoraga.migrate",
        description="Back up or restore a Mahoraga instance (memory + config).")
    sub = p.add_subparsers(dest="cmd", required=True)

    e = sub.add_parser("export", help="write a backup bundle")
    e.add_argument("dest", nargs="?", help="zip path or directory (default: ~/.mahoraga)")
    e.add_argument("--with-secrets", action="store_true",
                   help="include .env (API keys, app passwords) — sensitive!")
    e.add_argument("--data-dir", default=None, help="source dir (default ~/.mahoraga)")

    i = sub.add_parser("import", help="restore a backup bundle")
    i.add_argument("src", help="bundle zip to restore")
    i.add_argument("--with-secrets", action="store_true",
                   help="also restore .env (API keys, app passwords) — sensitive!")
    i.add_argument("--yes", "-y", action="store_true", help="skip the confirmation")
    i.add_argument("--data-dir", default=None, help="target dir (default ~/.mahoraga)")

    a = p.parse_args(argv)
    if a.cmd == "export":
        print(WARNING)
        try:
            rep = export_bundle(a.dest, a.data_dir, a.with_secrets)
        except Exception as exc:  # noqa: BLE001
            print(f"error: {exc}", file=sys.stderr)
            return 1
        print(f"exported {rep['path']}")
        print("  files:", ", ".join(rep["files"]))
        if rep["includes_secrets"]:
            print("  includes .env — keep this file private and encrypted")
        else:
            print("  no secrets included — re-add API keys / app password on the new machine")
        return 0

    print(WARNING)
    if not a.yes:
        try:
            ans = input(f"Restore {a.src} over the Mahoraga config? type 'yes': ")
        except (EOFError, KeyboardInterrupt):
            ans = ""
        if ans.strip().lower() not in ("yes", "y"):
            print("cancelled")
            return 1
    try:
        rep = import_bundle(a.src, a.data_dir, a.with_secrets)
    except Exception as exc:  # noqa: BLE001
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print("restored:", ", ".join(rep["written"]) or "nothing")
    if rep["skipped_secrets"]:
        print("skipped .env (pass --with-secrets to restore keys):",
              ", ".join(rep["skipped_secrets"]))
    if rep["safety_dir"]:
        print("previous files saved to:", rep["safety_dir"])
    print("restart Mahoraga to apply config/provider changes.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
