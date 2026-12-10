"""Model-independent inbox pre-fetch: snapshot injected for mail questions.

Offline: fake provider, stubbed email tools, temp DB + config.

Run: python3 tests/test_email_prefetch.py
"""
import json
import os
import pathlib
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

tmp = pathlib.Path(tempfile.mkdtemp())
os.environ["MAHORAGA_HOME"] = str(tmp)

from mahoraga.memory import sqlite as memdb
memdb.DB_PATH = tmp / "memory.db"          # never write the user's real history

from mahoraga.core.runtime import Mahoraga
from mahoraga.llm.provider import ChatResponse
from mahoraga.gateway import email_state, email_tools

fails = []


def check(label, got, want):
    ok = got == want
    print(("PASS" if ok else "FAIL"), "-", label,
          "" if ok else f"(got {got!r}, want {want!r})")
    if not ok:
        fails.append(label)


class FakeProvider:
    def __init__(self):
        self.model = "fake"
        self.payloads = []
        self.tools = []

    def chat(self, messages, tools=None, stream=False, on_delta=None,
             on_reason=None, reasoning=True):
        self.payloads.append(messages)
        self.tools.append(tools)
        return ChatResponse(content="done", tool_calls=[], usage={})

    def cancel(self):
        pass


cfg = {
    "active": "local",
    "temperature": 0.7,
    "max_tokens": 256,
    "context_window": 4096,
    "system": "test system",
    "providers": {"local": {"base_url": "http://127.0.0.1:9/v1", "model": "m",
                            "api_key_env": ""}},
}
(tmp / "config.json").write_text(json.dumps(cfg))
agent = Mahoraga(config_path=str(tmp / "config.json"))
fake = FakeProvider()
agent.provider = fake  # type: ignore[assignment]

email_state.is_enabled = lambda: True
email_tools.email_list = lambda count=10, unread_only=False, folder="INBOX": (
    "INBOX: 2 message(s), 1 unread. Showing latest 2 (newest first):\n"
    "● UID 42 | boss@work.com | Latest thing | now")
email_tools.email_pending = lambda: "no drafts pending — nothing to approve"
agent.refresh_system()                     # picks up EMAIL discipline

# ---- a mail question gets a fresh snapshot, regardless of the model --------
agent.send("check my latest mail")
payload = fake.payloads[-1]
sysmsg = payload[0]["content"]
usermsg = payload[-1]["content"]
check("prefetch injected into the user turn", "FRESH EMAIL SNAPSHOT" in usermsg, True)
check("snapshot has the latest UID", "UID 42" in usermsg, True)
check("snapshot includes pending drafts", "no drafts pending" in usermsg, True)
check("email discipline in system prompt", "EMAIL:" in sysmsg, True)
check("system prefix stays clean (cache-friendly)",
      "FRESH EMAIL SNAPSHOT" in sysmsg, False)

# ---- mail turns get only the safe toolset (prompt-injection boundary) -----
tool_names = [t["function"]["name"] for t in (fake.tools[-1] or [])]
check("mail turn exposes email_list", "email_list" in tool_names, True)
check("mail turn hides shell", "shell" not in tool_names, True)
check("mail turn hides read_file", "read_file" not in tool_names, True)

# ---- an unrelated message never fetches mail -------------------------------
agent.send("write me a poem about rain")
sysmsg2 = fake.payloads[-1][-1]["content"]
check("no snapshot for unrelated", "FRESH EMAIL SNAPSHOT" in sysmsg2, False)
tool_names2 = [t["function"]["name"] for t in (fake.tools[-1] or [])]
check("non-mail turn keeps shell", "shell" in tool_names2, True)

# ---- a short follow-up after a mail turn fetches again --------------------
agent.send("check my mail")
agent.send("reply to it")
sysmsg3 = fake.payloads[-1][-1]["content"]
check("follow-up prefetches", "FRESH EMAIL SNAPSHOT" in sysmsg3, True)

# ---- the system prefix is stable across mail turns (KV cache reuse) --------
agent.send("check my mail")
first_sys = fake.payloads[-1][0]["content"]
agent.send("check my mail")
second_sys = fake.payloads[-1][0]["content"]
check("system prefix identical across mail turns", first_sys == second_sys, True)

# ---- config switch turns it off --------------------------------------------
agent.cfg["email_prefetch"] = False
agent.send("check my mail")
sysmsg4 = fake.payloads[-1][-1]["content"]
check("prefetch can be disabled", "FRESH EMAIL SNAPSHOT" in sysmsg4, False)
agent.cfg["email_prefetch"] = True

# ---- an untrusted turn (the gateway) uses the same safe toolset -----------
agent.send("please handle this message", untrusted=True)
untrusted = [t["function"]["name"] for t in (fake.tools[-1] or [])]
check("untrusted turn hides shell", "shell" not in untrusted, True)
check("untrusted turn exposes email_send", "email_send" in untrusted, True)

# ---- disabled email -> no snapshot ----------------------------------------
email_state.is_enabled = lambda: False
agent.send("check my mail")
sysmsg5 = fake.payloads[-1][-1]["content"]
check("no snapshot when email disabled", "FRESH EMAIL SNAPSHOT" in sysmsg5, False)

print()
if fails:
    print(f"{len(fails)} FAILED: {fails}")
    sys.exit(1)
print("all email-prefetch checks passed")
