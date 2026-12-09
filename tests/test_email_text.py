"""Outgoing-email guardrails: chatter detection + body sanitizing.

Offline. Run: python3 tests/test_email_text.py
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from mahoraga.gateway import email_text as xt

fails = []


def check(label, got, want):
    ok = got == want
    print(("PASS" if ok else "FAIL"), "-", label,
          "" if ok else f"(got {got!r}, want {want!r})")
    if not ok:
        fails.append(label)


def contains(label, needle, hay):
    ok = needle in (hay or "")
    print(("PASS" if ok else "FAIL"), "-", label,
          "" if ok else f"({needle!r} missing)")
    if not ok:
        fails.append(label)


# ---- agent_chatter --------------------------------------------------------
contains("tool call detected", "tool call",
         xt.agent_chatter("just run `email_read(uid=166)`") or "")
contains("draft id detected", "draft id",
         xt.agent_chatter("confirming the draft **d2** was sent") or "")
contains("preview detected", "draft preview",
         xt.agent_chatter("This is NOT sent yet — show this to the user") or "")
contains("status detected", "status narration",
         xt.agent_chatter("No new emails were added.") or "")
contains("uid detected", "message UID",
         xt.agent_chatter("see uid=42") or "")
check("clean body -> None",
      xt.agent_chatter("Hi Gyaanix, thanks for the note. I can start Monday."), None)

# ---- sanitize_body --------------------------------------------------------
check("arg echo stripped",
      xt.sanitize_body("Hello. Attachments: [~/Desktop/cv]"), "Hello.")
check("code fence unwrapped", xt.sanitize_body("```\nHi there\n```"), "Hi there")
check("subject line dropped", xt.sanitize_body("Subject: Hello\nHi there"), "Hi there")
check("preamble dropped", xt.sanitize_body("Sure — here's the email:\nHi there"), "Hi there")

preview = ("Draft d1 ready — REPLY in the same thread — NOT sent yet.\n"
           "To: a@b.com\nSubject: Re: x\nThreads to: <id>\n"
           "----\nHi there\nThanks\n----\nShow this to the user.")
check("preview envelope -> body only", xt.sanitize_body(preview), "Hi there\nThanks")

# ---- prepare_outgoing -----------------------------------------------------
body, err = xt.prepare_outgoing("Hi\n\nBest,\nMahoraga", "— Alice")
check("signature appended", body, "Hi\n\n— Alice")
check("clean -> no error", err, None)

body2, err2 = xt.prepare_outgoing(
    "The draft **d2** was sent. I can run `email_read(uid=166)`.", "")
check("chatter refused", body2, None)
contains("refusal names chatter", "agent chatter", err2 or "")

body3, err3 = xt.prepare_outgoing("   ", "")
check("empty refused", body3, None)
contains("refusal names empty", "empty", err3 or "")

body4, _ = xt.prepare_outgoing("Hi\n\n— Alice", "— Alice")
assert body4 is not None
check("signature added once", body4.count("— Alice"), 1)

# ---- strip_self_signoff ---------------------------------------------------
check("strips '— Mahoraga'",
      xt.strip_self_signoff("Hi\n\nThanks!\n\n— Mahoraga"), "Hi\n\nThanks!")
check("keeps real content",
      xt.strip_self_signoff("Mahoraga means wheel in Sanskrit"),
      "Mahoraga means wheel in Sanskrit")

print()
if fails:
    print(f"{len(fails)} FAILED: {fails}")
    sys.exit(1)
print("all email-text checks passed")
