"""Email tools — let the agent read and send mail over the same IMAP/SMTP config.

These are the interactive counterpart to ``email_gateway`` (which auto-replies to
the inbox in a background loop). Here the agent calls a tool on demand:

    email_list   — recent messages (who / subject / date / read-state / uid)
    email_read   — one message's full body, by uid
    email_search — messages matching a keyword (IMAP TEXT search)
    email_send   — send a plain-text email

Credentials come from ``EmailConfig.from_env()`` (``GMAIL_*`` / ``EMAIL_*`` in
the environment or ``~/.mahoraga/.env``), the same place the gateway reads them,
so a user configures email once and both work.
"""
from __future__ import annotations

import email as _email_lib
import imaplib
import itertools
import json
import os
import smtplib
import ssl
import uuid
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
    text = _strip_self_signoff(body)
    sig = cfg.signature()
    if sig and sig not in text:
        text = (text.rstrip() + "\n\n" + sig).strip() if text.strip() else sig
    return text


def _approve_send(draft: dict) -> bool:
    """Ask the human before sending (approval card in the TUI, stdin elsewhere)."""
    from ..policy import approval
    try:
        return approval.ask("email_send", {
            "to": draft["to"], "subject": draft["subject"], "body": draft["body"]})
    except Exception:  # noqa: BLE001 - never send if we could not confirm
        return False


def email_draft(to: str = "", subject: str = "", body: str = "",
                reply_to_uid: str = "", folder: str = "INBOX") -> str:
    """Compose a draft (new mail, or a threaded reply if reply_to_uid is set).

    Does NOT send. Returns a preview the user reviews; call email_send(draft_id)
    only after they approve.
    """
    cfg, err = _config()
    if err:
        return err
    assert cfg is not None
    body = _compose_body(body, cfg)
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
                    "in_reply_to": in_reply_to, "references": references}
    kind = "reply" if in_reply_to else "new email"
    return (
        f"Draft {did} ready ({kind}) — NOT sent yet.\n"
        f"To: {to}\n"
        f"Subject: {subject}\n"
        + (f"Threads to: {in_reply_to}\n" if in_reply_to else "")
        + "----\n" + (body or "") + "\n----\n"
        f"Show this to the user. If they approve, call email_send(\"{did}\"). "
        f"If they want changes, compose a new draft. Never add your own signature."
    )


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
    msg = MIMEText(draft["body"] or "", "plain", "utf-8")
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
    return f"sent to {draft['to']} — subject: {draft['subject']}"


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
        "Compose an email draft (does NOT send). Use this instead of sending "
        "directly: give the body (and `to` + `subject` for a new mail, or "
        "`reply_to_uid` to reply to a message). It returns a preview to show the "
        "user. The user's own signature is added automatically; never sign as "
        "the assistant/Mahoraga and never add your own signature.",
        {"type": "object", "properties": {
            "to": {"type": "string", "description": "recipient (optional when replying)"},
            "subject": {"type": "string"},
            "body": {"type": "string", "description": "message text, no signature"},
            "reply_to_uid": {"type": "string",
                             "description": "UID of a message to reply to (threaded)"},
            "folder": {"type": "string", "default": "INBOX"}},
         "required": ["body"]},
        email_draft)

    reg.register(
        "email_send",
        "Send a draft created by email_draft, AFTER the user has reviewed it and "
        "approved. This opens a confirmation prompt; it only sends if approved. "
        "Do NOT call it in the same step as email_draft — show the draft, wait "
        "for the user to say send, then call this with the draft id.",
        {"type": "object", "properties": {
            "draft_id": {"type": "string", "description": "id returned by email_draft, e.g. d1"}},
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
