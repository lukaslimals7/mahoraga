"""Detect when the user is asking about email, so the runtime can pre-fetch it.

Small local models often ignore tool instructions, so "check my latest mail" can
produce a made-up answer instead of an ``email_list`` call. The runtime uses
``wants_mail`` to fetch the inbox itself and inject a fresh snapshot — the same
result whether the model is a 1B local one or a frontier cloud one.
"""
from __future__ import annotations

import re

# A mail noun. "messages" helps phrasing like "any new messages?".
_WORD = re.compile(r"\b(e-?mail|mail|inbox|gmail|messages?)\b", re.I)

# A read-ish verb or adjective.
_READ = re.compile(
    r"\b(check|show|see|read|latest|newest|new|unread|any|what|list|scan|look|"
    r"inbox|notifications?)\b", re.I)

# Reply-ish intent (replying needs the UID, so it also wants the inbox).
_REPLY = re.compile(r"\b(reply|respond|answer|draft|forward)\b", re.I)

# Sending something new is not a read request.
_SEND = re.compile(r"\b(send|compose|write|forward)\b", re.I)

# A short follow-up in an email conversation ("reply to it", "yes, send it").
_FOLLOW = re.compile(
    r"\b(it|that|this|these|those|them|yes|ok|okay|send|approve|discard|reply|draft)\b",
    re.I)


def wants_mail(text: str) -> bool:
    """True if the message is a request to see/read/reply to mail."""
    t = text or ""
    if not _WORD.search(t):
        return False
    if _SEND.search(t) and not _REPLY.search(t):
        return False          # "send a new email to Bob" — not a read request
    return bool(_READ.search(t) or _REPLY.search(t))


def is_followup(text: str) -> bool:
    """True for a short email-thread follow-up ("reply to it", "yes, send it")."""
    t = (text or "").strip()
    return len(t) <= 80 and bool(_FOLLOW.search(t))
