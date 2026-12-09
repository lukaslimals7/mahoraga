"""Email tools — let the agent read and send mail over the same IMAP/SMTP config.

These are the interactive counterpart to ``email_gateway`` (which auto-replies to
the inbox in a background loop). Here the agent calls a tool on demand:

    email_list   — recent messages (who / subject / date / read-state / uid)
    email_read   — one message's full body, by uid
    email_search — messages matching a keyword (IMAP TEXT search)
    email_draft  — compose a draft (text + optional file attachments), no send
    email_send   — send a reviewed draft (attachments included), after approval

Credentials come from ``EmailConfig.from_env()`` (``GMAIL_*`` / ``EMAIL_*`` in
the environment or ``~/.mahoraga/.env``), the same place the gateway reads them,
so a user configures email once and both work.
"""
from __future__ import annotations

import email as _email_lib
import imaplib
import itertools
import json
import mimetypes
import os
import pathlib
import re
import smtplib
import ssl
import uuid
from email import encoders
from email.mime.base import MIMEBase
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formatdate, parseaddr

from . import email_state
from .email_gateway import EmailConfig, _decode_mime_header, _extract_body


def _gate() -> str | None:
    """Return an error JSON if email is disabled (gateway not started), else None."""
    if not email_state.is_enabled():
        return json.dumps({
            "error": "email is disabled",
            "hint": "start the gateway manually to enable email tools: "
                    "`python -m mahoraga.gateway` (leave it running; Ctrl+C stops it)",
        })
    return None


def _config() -> tuple[EmailConfig | None, str | None]:
    """Return (config, error_json). error_json is set when disabled or unconfigured."""
    gate = _gate()
    if gate:
        return None, gate
    cfg = EmailConfig.from_env()
    if not cfg.address or not cfg.password:
        return None, json.dumps({
            "error": "email is not configured",
            "hint": "run `python -m mahoraga.gateway setup` (or set "
                    "GMAIL_ADDRESS and GMAIL_APP_PASSWORD in ~/.mahoraga/.env)",
        })
    return cfg, None


def _open_imap(cfg: EmailConfig, folder: str = "INBOX"):
    ctx = ssl.create_default_context()
    imap = imaplib.IMAP4_SSL(cfg.imap_host, cfg.imap_port, ssl_context=ctx)
    imap.login(cfg.address, cfg.login_password())
    imap.select(folder)
    return imap


def _short(value: str, limit: int = 90) -> str:
    value = " ".join((value or "").split())
    return value if len(value) <= limit else value[:limit - 1] + "…"


def _unread_uids(imap) -> set[bytes]:
    status, data = imap.uid("search", "UNSEEN")
    if status == "OK" and data and data[0]:
        return set(data[0].split())
    return set()


def _header_line(uid: bytes, raw_header: bytes, unread: set[bytes]) -> str:
    msg = _email_lib.message_from_bytes(raw_header)
    sender = _decode_mime_header(msg.get("From", "(unknown)"))
    subject = _decode_mime_header(msg.get("Subject", "(no subject)")) or "(no subject)"
    date = msg.get("Date", "")
    flag = "●" if uid in unread else " "
    return f"{flag} UID {uid.decode()} | {_short(sender, 48)} | {_short(subject)} | {date}"


def _collect(imap, uids: list[bytes], unread: set[bytes]) -> list[str]:
    lines = []
    for uid in reversed(uids):
        status, md = imap.uid("fetch", uid, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)])")
        if status != "OK" or not md or not isinstance(md[0], tuple):
            continue
        lines.append(_header_line(uid, md[0][1], unread))
    return lines


def email_list(count: int = 10, unread_only: bool = False, folder: str = "INBOX") -> str:
    cfg, err = _config()
    if err:
        return err
    assert cfg is not None
    count = max(1, min(int(count or 10), 50))
    try:
        imap = _open_imap(cfg, folder)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": f"IMAP: {exc}"})
    try:
        unread = _unread_uids(imap)
        crit = "UNSEEN" if unread_only else "ALL"
        status, data = imap.uid("search", crit)
        uids = data[0].split() if status == "OK" and data and data[0] else []
        if not uids:
            return f"{folder}: no messages" + (" (unread)" if unread_only else "")
        latest = uids[-count:]
        header = (f"{folder}: {len(uids)} message(s), {len(unread)} unread. "
                  f"Showing latest {len(latest)} (newest first):")
        return header + "\n" + "\n".join(_collect(imap, latest, unread))
    finally:
        try:
            imap.logout()
        except Exception:
            pass


def email_read(uid: str, max_chars: int = 4000, folder: str = "INBOX") -> str:
    cfg, err = _config()
    if err:
        return err
    assert cfg is not None
    try:
        imap = _open_imap(cfg, folder)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": f"IMAP: {exc}"})
    try:
        status, md = imap.uid("fetch", str(uid), "(RFC822)")
        if status != "OK" or not md or not isinstance(md[0], tuple):
            return json.dumps({"error": f"no message with UID {uid}"})
        msg = _email_lib.message_from_bytes(md[0][1])
        body = _extract_body(msg)
        max_chars = max(200, min(int(max_chars or 4000), 20000))
        clipped = body[:max_chars] + (f"\n… (truncated at {max_chars} chars)"
                                      if len(body) > max_chars else "")
        return (
            f"From: {_decode_mime_header(msg.get('From', ''))}\n"
            f"To: {_decode_mime_header(msg.get('To', ''))}\n"
            f"Subject: {_decode_mime_header(msg.get('Subject', ''))}\n"
            f"Date: {msg.get('Date', '')}\n"
            f"UID: {uid}\n\n{clipped}"
        )
    finally:
        try:
            imap.logout()
        except Exception:
            pass


def email_search(query: str, count: int = 10, folder: str = "INBOX") -> str:
    cfg, err = _config()
    if err:
        return err
    assert cfg is not None
    q = (query or "").strip()
    if not q:
        return json.dumps({"error": "empty query"})
    try:
        imap = _open_imap(cfg, folder)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": f"IMAP: {exc}"})
    try:
        unread = _unread_uids(imap)
        # one criteria string so spaces in the query are handled by IMAP quoting
        status, data = imap.uid("search", f'TEXT "{q}"')
        uids = data[0].split() if status == "OK" and data and data[0] else []
        if not uids:
            return f"no messages match {q!r}"
        latest = uids[-max(1, min(int(count or 10), 50)):]
        return (f"{len(uids)} match(es) for {q!r} (latest {len(latest)}):\n"
                + "\n".join(_collect(imap, latest, unread)))
    finally:
        try:
            imap.logout()
        except Exception:
            pass


# ---- compose -> draft -> review -> send -----------------------------------
# Drafts live in memory for this process. The model composes with email_draft
# (which never sends), shows the preview to the user, and only calls email_send
# after the user approves — send always goes through the approval prompt.
_DRAFTS: dict[str, dict] = {}
_DRAFT_SEQ = itertools.count(1)

# A local model sometimes hands its *own* status/chat text to the tool as the
# email body ("confirming the draft d2 was sent… I can run `email_read(uid=166)`").
# That goes verbatim to a human, so refuse it and make the model write the email.
_CHATTER_RULES = [
    (r"(?<![\w.])email_(read|draft|send|reply|list|search|cancel|set_signature)\s*\(",
     "a tool call"),
    (r"\bdraft\s*\**\s*d\d+\b", "a draft id"),
    (r"\bdraft\s+\w+\s+ready\b", "a draft preview header"),
    (r"not sent yet|show this to the user|only call email_send|threads to:",
     "a draft preview"),
    (r"\bno new emails (were|have been) added\b", "status narration"),
]
_CHATTER_RE = [(re.compile(p, re.I), label) for p, label in _CHATTER_RULES]

# Echoed tool arguments the model sometimes leaves in the body, e.g.
# "Attachments: [~/Desktop/cv]" — leaks a local path to the recipient.
_ARG_ECHO_RE = re.compile(r"\s*attachments?\s*:\s*\[[^\]]*\]\s*", re.I)


def _agent_chatter(body: str) -> str | None:
    """Return a short reason if `body` looks like agent chatter, not email text."""
    for rx, label in _CHATTER_RE:
        if rx.search(body or ""):
            return label
    return None


def _strip_arg_echo(body: str) -> str:
    """Remove tool-argument echoes (``Attachments: [...]``) from a draft body."""
    return _ARG_ECHO_RE.sub(" ", body or "").strip()


def _strip_self_signoff(body: str) -> str:
    """Drop a trailing sign-off that is just the agent's name ("Mahoraga").

    Models sometimes append '— Mahoraga' / 'Best, Mahoraga'. Outgoing mail must
    carry the *user's* identity, so a trailing standalone name line (with any
    dash/comma/punctuation) is removed, plus a bare salutation directly above it.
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


def _compose_body(body: str, cfg: EmailConfig) -> str:
    """Clean the agent's draft and append the *user's* signature (if set)."""
    text = _strip_self_signoff(_strip_arg_echo(body))
    sig = cfg.signature()
    if sig and sig not in text:
        text = (text.rstrip() + "\n\n" + sig).strip() if text.strip() else sig
    return text


# ---- attachments ----------------------------------------------------------
MAX_FILE_BYTES = 25 * 1024 * 1024      # Gmail rejects >25 MB; keep one under it
MAX_TOTAL_BYTES = 25 * 1024 * 1024


def _human_size(n: int) -> str:
    size = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{size:.1f} GB"


def _resolve_attachments(items) -> tuple[list[str] | None, str | None]:
    """Turn the model's `attachments` arg into concrete file paths.

    Accepts a path string or a list of them. A **directory** attaches the regular
    files inside it (non-recursive, dotfiles skipped) — so "attach the PDF in
    ~/Desktop/cv" works even when the model passes the folder. Enforces the
    25 MB per-file and total limits. Returns (paths, error_json).
    """
    if not items:
        return [], None
    if isinstance(items, str):
        items = [items]
    resolved: list[str] = []
    total = 0
    for raw in items:
        if not isinstance(raw, str) or not raw.strip():
            continue
        p = pathlib.Path(os.path.expanduser(raw.strip()))
        if not p.exists():
            return None, json.dumps({"error": f"attachment not found: {raw}"})
        if p.is_dir():
            files = sorted(f for f in p.iterdir()
                           if f.is_file() and not f.name.startswith("."))
            if not files:
                return None, json.dumps({"error": f"no files to attach in directory: {raw}"})
        else:
            files = [p]
        for f in files:
            size = f.stat().st_size
            if size > MAX_FILE_BYTES:
                return None, json.dumps({
                    "error": f"attachment too large: {f.name} ({size} bytes, max 25 MB)"})
            total += size
            if total > MAX_TOTAL_BYTES:
                return None, json.dumps({"error": "attachments exceed the 25 MB total limit"})
            resolved.append(str(f))
    return resolved, None


def _attach(msg: MIMEMultipart, path: str) -> None:
    """Add one file to `msg` as a base64 attachment with a sensible MIME type."""
    p = pathlib.Path(path)
    ctype, encoding = mimetypes.guess_type(str(p))
    if not ctype or encoding is not None:
        ctype = "application/octet-stream"
    maintype, _, subtype = ctype.partition("/")
    part = MIMEBase(maintype, subtype or "octet-stream")
    part.set_payload(p.read_bytes())
    encoders.encode_base64(part)
    if p.name.isascii():
        part.add_header("Content-Disposition", "attachment", filename=p.name)
    else:
        part.add_header("Content-Disposition", "attachment",
                        filename=("utf-8", "", p.name))
    msg.attach(part)


def _attachment_summary(paths: list[str]) -> str:
    if not paths:
        return ""
    lines = [f"Attachments ({len(paths)}):"]
    for path in paths:
        try:
            size = os.path.getsize(path)
        except OSError:
            size = 0
        lines.append(f"  - {os.path.basename(path)} ({_human_size(size)})")
    return "\n".join(lines) + "\n"


def _approve_send(draft: dict) -> bool:
    """Ask the human before sending (approval card in the TUI, stdin elsewhere)."""
    from ..policy import approval
    try:
        return approval.ask("email_send", {
            "to": draft["to"], "subject": draft["subject"], "body": draft["body"],
            "thread": "reply" if draft.get("in_reply_to") else "new thread",
            "attachments": [os.path.basename(p) for p in draft.get("attachments") or []]})
    except Exception:  # noqa: BLE001 - never send if we could not confirm
        return False


def email_draft(to: str = "", subject: str = "", body: str = "",
                attachments=None, reply_to_uid: str = "", new_thread: bool = False,
                folder: str = "INBOX") -> str:
    """Compose a draft (a threaded reply if reply_to_uid is set, else a new email).

    Does NOT send. Returns a preview the user reviews; call email_send(draft_id)
    only after they approve.

    Safety: this **refuses to start a new thread implicitly**. A new email must
    pass ``new_thread=True``; to answer an existing message use ``email_reply``
    (or pass ``reply_to_uid``) so the reply lands in the same thread.
    """
    cfg, err = _config()
    if err:
        return err
    assert cfg is not None
    if not reply_to_uid and not new_thread:
        return json.dumps({
            "error": "refusing to start a new email thread implicitly",
            "hint": "to answer a message call email_reply(uid=...); to intentionally "
                    "start a separate/new email, pass new_thread=true. Do not create "
                    "a separate thread for a reply.",
        })
    reason = _agent_chatter(body)
    if reason:
        return json.dumps({
            "error": f"refusing to draft: the body looks like your own status/chat "
                     f"({reason}), not an email to a person",
            "hint": "The body is sent verbatim to a human. Write ONLY the email they "
                    "should read — greeting, answer, sign-off. Do not mention drafts, "
                    "UIDs, tool names (email_*), status, or what you can run. Rewrite "
                    "the body and call again.",
        })
    body = _compose_body(body, cfg)
    files, aerr = _resolve_attachments(attachments)
    if aerr:
        return aerr
    in_reply_to = references = ""
    if reply_to_uid:
        try:
            imap = _open_imap(cfg, folder)
        except Exception as exc:  # noqa: BLE001
            return json.dumps({"error": f"IMAP: {exc}"})
        try:
            status, md = imap.uid("fetch", str(reply_to_uid), "(RFC822)")
            if status != "OK" or not md or not isinstance(md[0], tuple):
                return json.dumps({"error": f"no message with UID {reply_to_uid}"})
            orig = _email_lib.message_from_bytes(md[0][1])
        finally:
            try:
                imap.logout()
            except Exception:
                pass
        _, orig_from = parseaddr(orig.get("From", ""))
        to = to or orig_from.strip()
        base = _decode_mime_header(orig.get("Subject", "")) or "(no subject)"
        if not subject:
            subject = base if base.lower().startswith("re:") else "Re: " + base
        in_reply_to = (orig.get("Message-ID") or "").strip()
        refs = (orig.get("References") or "").strip()
        references = f"{refs} {in_reply_to}".strip() if refs else in_reply_to

    to = (to or "").strip()
    if "@" not in to:
        return json.dumps({"error": "no valid recipient — pass `to` (or reply_to_uid)"})
    subject = (subject or "").strip() or "(no subject)"

    did = f"d{next(_DRAFT_SEQ)}"
    _DRAFTS[did] = {"to": to, "subject": subject, "body": body,
                    "attachments": files,
                    "in_reply_to": in_reply_to, "references": references}
    if in_reply_to:
        head = (f"Draft {did} ready — REPLY in the same thread — NOT sent yet.\n"
                f"To: {to}\n"
                f"Subject: {subject}\n"
                f"Threads to: {in_reply_to}\n")
    else:
        head = (f"Draft {did} ready — ⚠ NEW THREAD (not a reply) — NOT sent yet.\n"
                f"To: {to}\n"
                f"Subject: {subject}\n")
    return (
        head
        + _attachment_summary(files or [])
        + "----\n" + (body or "") + "\n----\n"
        f"Show this to the user. Only call email_send(\"{did}\") if they approve "
        f"this exact draft. Never add your own signature."
    )


def email_reply(uid: str, body: str = "", attachments=None,
                folder: str = "INBOX") -> str:
    """Reply to an existing message by UID — always in the SAME thread.

    Fetches the original, then composes a draft with In-Reply-To/References and
    a `Re:` subject so it lands in the same conversation. Never starts a new
    thread. (Thin wrapper over the threaded path of `email_draft`.)
    """
    uid = (uid or "").strip()
    if not uid:
        return json.dumps({
            "error": "email_reply needs the UID of the message to reply to",
            "hint": "find it with email_list or email_search first"})
    return email_draft(body=body, attachments=attachments,
                       reply_to_uid=uid, folder=folder)


def email_send(draft_id: str) -> str:
    """Send a previously composed draft — after the user approves it."""
    cfg, err = _config()
    if err:
        return err
    assert cfg is not None
    key = str(draft_id).strip()
    draft = _DRAFTS.get(key)
    if not draft:
        return json.dumps({"error": f"no draft {draft_id!r} — create one with email_draft"})
    if not _approve_send(draft):
        return "cancelled — the user did not approve sending; the draft is still here."
    body = draft["body"] or ""
    files = draft.get("attachments") or []
    if files:
        msg = MIMEMultipart("mixed")
        msg.attach(MIMEText(body, "plain", "utf-8"))
        for path in files:
            try:
                _attach(msg, path)
            except OSError as exc:
                return json.dumps({"error": f"could not attach {path}: {exc}"})
    else:
        msg = MIMEText(body, "plain", "utf-8")
    msg["From"] = cfg.address
    msg["To"] = draft["to"]
    msg["Subject"] = draft["subject"]
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = f"<{uuid.uuid4().hex[:12]}@{cfg.address.split('@')[1]}>"
    if draft["in_reply_to"]:
        msg["In-Reply-To"] = draft["in_reply_to"]
        msg["References"] = draft["references"] or draft["in_reply_to"]
    try:
        ctx = ssl.create_default_context()
        smtp = smtplib.SMTP(cfg.smtp_host, cfg.smtp_port, timeout=30)
        smtp.starttls(context=ctx)
        smtp.login(cfg.address, cfg.login_password())
        smtp.send_message(msg)
        smtp.quit()
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": f"SMTP: {exc}"})
    _DRAFTS.pop(key, None)
    tail = f" — with {len(files)} attachment(s)" if files else ""
    return f"sent to {draft['to']} — subject: {draft['subject']}{tail}"


def email_cancel(draft_id: str) -> str:
    """Discard a draft without sending."""
    key = str(draft_id).strip()
    if _DRAFTS.pop(key, None) is not None:
        return f"discarded draft {key}"
    return f"no draft {draft_id!r}"


def email_set_signature(signature: str = "") -> str:
    """Set (or clear) the user's own email signature used on outgoing mail.

    Persists to ``~/.mahoraga/signature.txt`` so ``_compose_body`` appends it to
    every future draft — this is the "remember my signature" action. An empty
    string clears it.
    """
    home = email_state.home()
    path = home / "signature.txt"
    sig = (signature or "").strip()
    if not sig:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        return "email signature cleared — outgoing mail will carry no signature"
    home.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(sig + "\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    return f"email signature saved ({len(sig)} chars) to {path} — it will be appended to outgoing mail"


def register_email_tools(reg) -> None:
    """Register the email tools into a Registry."""
    reg.register(
        "email_list",
        "List the user's email inbox (IMAP). Use THIS whenever the user asks to "
        "check / show / see their email or inbox — do NOT use the shell or the "
        "`mail` command for email. Returns sender, subject, date, read-state and "
        "UID for each message; pass a UID to email_read to read one.",
        {"type": "object", "properties": {
            "count": {"type": "integer", "default": 10,
                      "description": "how many recent messages to list (1-50)"},
            "unread_only": {"type": "boolean", "default": False},
            "folder": {"type": "string", "default": "INBOX"}},
         "required": []},
        email_list)

    reg.register(
        "email_read",
        "Read one email in full by its UID (from email_list / email_search). "
        "Use to summarise or answer a specific message.",
        {"type": "object", "properties": {
            "uid": {"type": "string", "description": "message UID from email_list"},
            "max_chars": {"type": "integer", "default": 4000},
            "folder": {"type": "string", "default": "INBOX"}},
         "required": ["uid"]},
        email_read)

    reg.register(
        "email_search",
        "Search the user's email for a keyword across headers and body (IMAP TEXT). "
        "Use to find a specific message; returns UIDs for email_read.",
        {"type": "object", "properties": {
            "query": {"type": "string"},
            "count": {"type": "integer", "default": 10},
            "folder": {"type": "string", "default": "INBOX"}},
         "required": ["query"]},
        email_search)

    reg.register(
        "email_draft",
        "Compose a NEW email — a separate message in a NEW thread, NOT a reply. "
        "Only use this when the user explicitly wants to start a new email; you "
        "MUST pass new_thread=true to confirm. To answer an existing message, use "
        "email_reply(uid=...) instead so it stays in the same thread — do NOT "
        "start a new thread to reply. Attach files via `attachments` (a file or "
        "directory path, or a list). Returns a preview; it does NOT send. The "
        "`body` is what the recipient reads — never include your own status, tool "
        "names, draft ids or UIDs.",
        {"type": "object", "properties": {
            "to": {"type": "string", "description": "recipient email address"},
            "subject": {"type": "string"},
            "body": {"type": "string", "description": "the email text only (what the "
                     "recipient reads) — no status, tool names, draft ids/UIDs, or signature"},
            "attachments": {
                "type": "array", "items": {"type": "string"},
                "description": "file or directory paths to attach (a directory "
                               "attaches the files inside it)"},
            "new_thread": {
                "type": "boolean",
                "description": "must be true to start a new email thread"},
            "folder": {"type": "string", "default": "INBOX"}},
         "required": ["body", "to", "subject"]},
        email_draft)

    reg.register(
        "email_reply",
        "Reply to an existing email by UID, in the SAME thread (sets In-Reply-To/"
        "References and a 'Re:' subject). Use this whenever the user asks to "
        "reply / respond / answer a message — never start a new thread for a "
        "reply. Get the UID from email_list or email_search. Attachments "
        "optional. Returns a draft preview; it does NOT send.",
        {"type": "object", "properties": {
            "uid": {"type": "string", "description": "UID of the message to reply to"},
            "body": {"type": "string", "description": "the reply text only (what the "
                     "recipient reads) — no status, tool names, draft ids/UIDs, or signature"},
            "attachments": {
                "type": "array", "items": {"type": "string"},
                "description": "file or directory paths to attach"},
            "folder": {"type": "string", "default": "INBOX"}},
         "required": ["uid", "body"]},
        email_reply)

    reg.register(
        "email_send",
        "Send a draft created by email_draft or email_reply, AFTER the user has "
        "reviewed it and approved. This opens a confirmation prompt; it only "
        "sends if approved. Do NOT call it in the same step that creates the "
        "draft — show the draft, wait for the user to say send, then call this "
        "with the draft id.",
        {"type": "object", "properties": {
            "draft_id": {"type": "string", "description": "id returned by email_draft/email_reply, e.g. d1"}},
         "required": ["draft_id"]},
        email_send)

    reg.register(
        "email_cancel",
        "Discard an email draft without sending it.",
        {"type": "object", "properties": {
            "draft_id": {"type": "string"}},
         "required": ["draft_id"]},
        email_cancel)

    reg.register(
        "email_set_signature",
        "Set or update the user's email signature appended to outgoing mail. Call "
        "this whenever the user tells you their signature, says to REMEMBER how "
        "they sign emails, or wants to change/clear it. Pass the signature text "
        "(name, title, links); empty string clears it. This is how a remembered "
        "signature reaches their mail.",
        {"type": "object", "properties": {
            "signature": {"type": "string",
                          "description": "signature text; empty string to clear"}},
         "required": ["signature"]},
        email_set_signature)
