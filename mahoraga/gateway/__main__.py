"""Run the Mahoraga email gateway:  python -m mahoraga.gateway

Bring your Gmail address + App Password and the gateway answers your inbox as
Mahoraga. Two ways to provide the credentials:

  A) Put them in ``~/.mahoraga/.env`` (or export them):
         GMAIL_ADDRESS=you@gmail.com
         GMAIL_APP_PASSWORD=xxxxxxxxxxxxxxxx
     then just:  python -m mahoraga.gateway

  B) Run it with nothing set — it prompts for the address and the App Password
     (input hidden), verifies the connection, and offers to save them so the
     next run is silent. This is the "no hassle" path.

Subcommands::

    python -m mahoraga.gateway            # run the gateway (prompts if needed)
    python -m mahoraga.gateway setup      # collect + save creds, don't run
    python -m mahoraga.gateway check      # verify IMAP/SMTP, don't run
    python -m mahoraga.gateway status     # is email currently enabled for the agent?
    python -m mahoraga.gateway disable    # clear a stuck enabled marker
    python -m mahoraga.gateway signature  # show/set the user's own mail signature

Security model: running the gateway is the *only* way to enable the agent's email
tools. While it runs it holds an "email enabled" marker (its PID); the tools
refuse otherwise. Stop the gateway (Ctrl+C) and the agent can no longer read,
send, or reply to mail.
"""
from __future__ import annotations

import getpass
import logging
import os
import sys

from ..core.keys import write_env_var
from ..core.runtime import CONFIG_PATH, Mahoraga, _load_env_files
from . import email_state
from .email_gateway import EmailConfig, EmailGateway

ENV_PATH = CONFIG_PATH.parent / ".env"
LOG_FMT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"


class _NullAgent:
    """Placeholder agent used only to probe connections before the gateway runs."""

    def send(self, text: str) -> str:  # pragma: no cover - never called during probe
        return ""


def _get_log() -> logging.Logger:
    logging.basicConfig(level=logging.INFO, format=LOG_FMT)
    return logging.getLogger("mahoraga.gateway")


def _prompt_credentials(log: logging.Logger) -> EmailConfig | None:
    """Interactively collect address + app password. Returns a config, or None."""
    if not sys.stdin.isatty():
        log.error(
            "No credentials found. Set GMAIL_ADDRESS and GMAIL_APP_PASSWORD "
            "(in the environment or ~/.mahoraga/.env), then retry."
        )
        return None

    print("\nMahoraga email gateway — first-time setup")
    print("You need a Gmail App Password (not your normal password).")
    print("Create one at: https://myaccount.google.com/apppasswords")
    print("Spaces in the app password are fine — they're stripped automatically.\n")

    address = input("Gmail address: ").strip()
    if not address:
        log.error("No address given.")
        return None

    for attempt in range(1, 4):
        password = getpass.getpass("Gmail App Password (hidden): ").strip()
        if not password:
            log.error("No app password given.")
            return None

        cfg = EmailConfig.from_env(address=address, password=password)
        # Verify before saving, so a typo never gets written to disk.
        try:
            if EmailGateway(cfg, _NullAgent()).probe():
                break
        except ValueError as exc:
            log.error("%s", exc)
            return None

        if attempt < 3:
            log.error(
                "Login rejected (attempt %d/3). Usual causes: the app password "
                "was copied wrong, it was revoked, or 2-Step Verification is off. "
                "Generate a fresh one at https://myaccount.google.com/apppasswords",
                attempt,
            )
    else:
        log.error("Gave up after 3 tries — nothing saved.")
        return None

    save = input(f"Save these to {ENV_PATH} for next time? [Y/n] ").strip().lower()
    if save in ("", "y", "yes"):
        write_env_var(ENV_PATH, "GMAIL_ADDRESS", address)
        write_env_var(ENV_PATH, "GMAIL_APP_PASSWORD", cfg.login_password())
        print(f"Saved to {ENV_PATH} (mode 600). Next run needs no input.")
    print()
    return cfg


def _resolve_config(log: logging.Logger) -> EmailConfig | None:
    cfg = EmailConfig.from_env()
    if cfg.address and cfg.password:
        return cfg
    return _prompt_credentials(log)


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    command = argv[0] if argv else "run"
    log = _get_log()

    # `status` / `disable` don't need credentials — answer them first.
    if command == "status":
        s = email_state.status()
        if s.get("enabled"):
            print(f"email: enabled (gateway pid {s['pid']}) — agent email tools are LIVE")
        else:
            print("email: disabled — start `python -m mahoraga.gateway` to enable the agent's email tools")
        return 0
    if command == "disable":
        email_state.disable()
        print("email: disabled — agent email tools will refuse until the gateway runs again")
        return 0
    if command == "signature":
        rest = " ".join(argv[1:]).strip()
        home = email_state.home()
        if not rest:
            try:
                cur = (home / "signature.txt").read_text().rstrip()
            except OSError:
                cur = ""
            print("current signature:\n" + (cur or "(none set — outgoing mail has no signature)"))
            return 0
        home.mkdir(parents=True, exist_ok=True)
        (home / "signature.txt").write_text(rest + "\n")
        print(f"signature saved to {home / 'signature.txt'} — it's appended to outgoing mail")
        return 0

    # Load ~/.mahoraga/.env + ./.env into the environment BEFORE reading config,
    # so credentials saved last run are picked up automatically.
    _load_env_files(CONFIG_PATH.parent)

    cfg = _resolve_config(log)
    if cfg is None:
        return 1

    if command == "setup":
        log.info("credentials ready for %s — run `python -m mahoraga.gateway` to start", cfg.address)
        return 0

    if command == "check":
        return 0 if EmailGateway(cfg, _NullAgent()).probe() else 1

    # default: run the gateway
    log.info("starting email gateway for %s", cfg.address)
    agent = Mahoraga()
    log.info("agent ready: provider=%s model=%s", agent.active_name(), agent.current_model())

    gateway = EmailGateway(cfg, agent)
    if not gateway.probe():
        log.error("could not reach IMAP/SMTP — check the address and app password")
        return 1

    # Security gate: while running, the gateway holds the "email enabled" marker
    # (its PID), so the agent's email tools work. On exit the marker is removed
    # and the tools refuse again.
    email_state.enable(os.getpid())
    log.info("email tools ENABLED for this session (pid %d) — Ctrl+C to disable", os.getpid())
    try:
        gateway.run()
    except KeyboardInterrupt:
        log.info("stopped")
    finally:
        email_state.disable()
        log.info("email tools disabled")
    return 0


if __name__ == "__main__":
    sys.exit(main())
