"""Guardrails for outgoing email text — one place, every send path.

Any model (small local ones especially) can leak its own narration into a mail:

    "The email is the latest message, confirming the draft **d2** was sent.
     If you'd like, I can run `email_read(uid=166)`. Let me know what you need!"

or echo tool args ("Attachments: [~/Desktop/cv]"), wrap the body in a markdown
fence, or paste the draft-preview envelope. This module turns raw model output
into a clean email body or refuses to send when it is nothing but chatter.

Both the agent tools (``email_draft``/``email_reply``/``email_send``) and the
background gateway (``send_reply``) call :func:`prepare_outgoing`, so the rule is
the same no matter which model is behind the wheel.
"""
from __future__ import annotations

import re

# A body that matches any of these is the agent talking to itself, not a letter.
_CHATTER: list[tuple[re.Pattern, str]] = [
    (re.compile(r"(?<![\w.])email_(?:read|draft|send|reply|list|search|cancel|set_signature)\s*\(",
                re.I), "a tool call"),
    (re.compile(r"\bdraft\s*\**\s*d\d+\b", re.I), "a draft id"),
    (re.compile(r"\bdraft\s+\w+\s+ready\b", re.I), "a draft preview"),
    (re.compile(r"not sent yet|show this to the user|only call email_send|threads to:",
                re.I), "a draft preview"),
    (re.compile(r"\bno new emails (?:were|have been) added\b", re.I), "status narration"),
    (re.compile(r"\buid\s*=\s*\d+", re.I), "a message UID"),
]

# "Attachments: [~/Desktop/cv]" — an echoed tool arg; leaks a local path.
_ARG_ECHO = re.compile(r"\s*attachments?\s*:\s*\[[^\]]*\]\s*", re.I)

# A pasted draft preview:  ----\n<body>\n----   (only trusted when the surrounding
# text is clearly the preview envelope, see sanitize_body).
_FENCE_BODY = re.compile(r"-{3,}\s*\n(.*?)\n\s*-{3,}", re.S)
_ENVELOPE_MARKERS = ("not sent yet", "show this to the user", "only call email_send")

# A full markdown code fence wrapping the whole body.
_CODE_FENCE = re.compile(r"^\s*```[a-zA-Z0-9_-]*\s*\n(.*?)\n\s*```\s*$", re.S)

# A leading "Subject: ..." / "Re: ..." line the model may prepend.
_SUBJECT_LINE = re.compile(r"^\s*(?:subject|re)\s*:[^\n]*\n?", re.I)

# "Sure — here's the email:" style preamble on its own line.
_PREAMBLE = re.compile(
    r"^\s*(?:sure[,!.\s—-]*)?(?:here(?:'s| is)\s+(?:the|your)?\s*"
    r"(?:email|draft|reply|message)[^\n:]*:)[ \t]*\n?", re.I)


def agent_chatter(body: str) -> str | None:
    """Return a short reason if *body* looks like the agent's own chatter."""
    text = body or ""
    for rx, label in _CHATTER:
        if rx.search(text):
            return label
    return None


def strip_self_signoff(body: str) -> str:
    """Drop a trailing sign-off that is just the agent's name ("Mahoraga").

    Outgoing mail must carry the *user's* identity, so a trailing standalone name
    line (with any dash/comma/punctuation) is removed, plus a bare salutation
    directly above it.
    """
    lines = (body or "").rstrip().splitlines()

    def _bare(line: str) -> str:
        return line.strip().strip("-—–,:;. ").strip().lower()

    names = {"mahoraga", "the mahoraga", "mahoraga agent", "your mahoraga"}
    signoffs = {"best", "thanks", "thank you", "regards", "cheers",
                "sincerely", "warmly", "yours"}
    changed = True
    while changed and lines:
        changed = False
        if lines and _bare(lines[-1]) in names:
            lines.pop()
            changed = True
            if lines and _bare(lines[-1]) in signoffs:
                lines.pop()
    return "\n".join(lines).rstrip()


def sanitize_body(body: str) -> str:
    """Turn raw model output into a clean, plain-text email body.

    - pulls the real body out of a pasted draft-preview envelope
    - unwraps a markdown code fence
    - drops a leading "Subject:" line and "here's the email:" preamble
    - removes echoed tool args like ``Attachments: [...]``
    - normalizes whitespace
    """
    t = body or ""

    # 1. Pasted draft preview -> keep only the text between the ---- fences.
    low = t.lower()
    if any(marker in low for marker in _ENVELOPE_MARKERS):
        m = _FENCE_BODY.search(t)
        if m:
            t = m.group(1)

    # 2. A whole-body markdown fence.
    fm = _CODE_FENCE.match(t.strip())
    if fm:
        t = fm.group(1)

    # 3. Leading subject line / "here's the email:" preamble.
    t = _SUBJECT_LINE.sub("", t, count=1)
    t = _PREAMBLE.sub("", t, count=1)

    # 4. Echoed tool args.
    t = _ARG_ECHO.sub(" ", t)

    # 5. Whitespace tidy.
    t = re.sub(r"[ \t]+\n", "\n", t)
    t = re.sub(r"\n{3,}", "\n\n", t).strip()
    return t


def prepare_outgoing(body: str, signature: str = "",
                     *, drop_agent_signoff: bool = True) -> tuple[str | None, str | None]:
    """Return ``(clean_body, error)`` for text about to be mailed.

    ``clean_body`` is None when the text is empty or is nothing but agent chatter;
    ``error`` then says why. On success ``error`` is None and the user's signature
    is appended once (if given).
    """
    text = sanitize_body(body)
    if drop_agent_signoff:
        text = strip_self_signoff(text)
    reason = agent_chatter(text)
    if reason:
        return None, f"body looks like agent chatter ({reason})"
    if not text.strip():
        return None, "body is empty"

    sig = (signature or "").strip()
    if sig and sig not in text:
        text = (text.rstrip() + "\n\n" + sig).strip()
    return text, None
