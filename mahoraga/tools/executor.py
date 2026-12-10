"""Executor: the single place tool calls actually run (policy-checked).

Shell gets per-command danger classification; everything else runs and is
audited. This is the only path a tool call should take.
"""
from __future__ import annotations
import json
from .registry import Registry
from ..policy import approval, audit, permissions

MAX_RESULT = 12_000  # chars kept per tool result

# Tool results that carry third-party content. Once one lands in a general
# turn, the rest of that turn may only use tools that cannot act locally or
# send data — a page/email that says "run this" gets no hands.
TAINT_TOOLS = {"http_get", "email_read", "email_list", "email_search"}
SAFE_AFTER_TAINT = {"http_get", "clarify"}

SHELL_ALIASES = {"shell", "bash", "run_command", "execute_command"}


def execute(reg: Registry, name: str, args: dict, yolo: bool = False,
            allowlist: set[str] | None = None) -> str:
    """Classify, (maybe) approve, run, audit, cap.

    ``allowlist`` is a hard per-turn restriction (used for untrusted email
    turns): a tool not in it is refused even if the model hallucinated it.
    """
    if allowlist is not None and name not in allowlist:
        audit.log(name, args, ok=False)
        return json.dumps({"error": f"tool {name!r} is not available for this turn"})
    if name in SHELL_ALIASES:
        risk = permissions.shell_risk(str(args.get("command", "")))
        if risk == permissions.BLOCK:
            audit.log(name, args, ok=False)
            return ("[refused] hard-blocked (disk/system destruction) — this one "
                    "cannot be whitelisted. Run it yourself if you truly mean it.")
        if risk == permissions.ASK and not approval.ask(name, args, yolo=yolo):
            audit.log(name, args, ok=False)
            return ("[user denied this tool call — whitelist it with "
                    "/allow <pattern> in the TUI to skip the prompt next time]")
    result = reg.execute(name, args)
    audit.log(name, args, ok='"error"' not in result[:20])
    return result[:MAX_RESULT]
