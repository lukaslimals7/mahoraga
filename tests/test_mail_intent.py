"""Email-intent detection — decides when the runtime pre-fetches the inbox."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from mahoraga.core.mail_intent import is_followup, wants_mail

fails = []


def check(label, got, want):
    ok = got == want
    print(("PASS" if ok else "FAIL"), "-", label,
          "" if ok else f"(got {got!r}, want {want!r})")
    if not ok:
        fails.append(label)


for t in ("check my mail", "show my latest email", "any new mail?",
          "what's in my inbox", "read the latest message",
          "reply to the latest mail", "draft a reply to Bob's email"):
    check(f"wants_mail: {t!r}", wants_mail(t), True)

for t in ("send a new email to bob", "compose an email", "write an email to carol",
          "hello there", "what is the weather", "explain imap"):
    check(f"not mail: {t!r}", wants_mail(t), False)

check("followup: reply to it", is_followup("reply to it"), True)
check("followup: yes, send it", is_followup("yes, send it"), True)
check("not followup: long", is_followup("x" * 81), False)
check("not followup: unrelated", is_followup("tell me a joke"), False)

print()
if fails:
    print(f"{len(fails)} FAILED: {fails}")
    sys.exit(1)
print("all mail-intent checks passed")
