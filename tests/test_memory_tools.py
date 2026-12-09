"""Memory tools: remember (dedupe), scope=user, forget, and the refresh callback.

Offline — a temp MemoryStore. Run: python3 tests/test_memory_tools.py
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from mahoraga.plugins import register_all
from mahoraga.memory.store import MemoryStore
from mahoraga.tools.registry import Registry

fails = []


def check(label, got, want):
    ok = got == want
    print(("PASS" if ok else "FAIL"), "-", label,
          "" if ok else f"(got {got!r}, want {want!r})")
    if not ok:
        fails.append(label)


def contains(label, needle, haystack):
    ok = needle in haystack
    print(("PASS" if ok else "FAIL"), "-", label, "" if ok else f"({needle!r} missing)")
    if not ok:
        fails.append(label)


tmp = tempfile.mkdtemp()
store = MemoryStore(tmp)
calls = {"n": 0}
reg = Registry()
register_all(reg, data_dir=tmp, memory=store,
             on_memory_change=lambda: calls.__setitem__("n", calls["n"] + 1))

# ---- remember adds a fact + fires the refresh callback ----
r = reg.execute("remember", {"fact": "User's test email is gyaanix9@example.com"})
contains("remember says remembered", "remembered", r)
contains("fact is in memory.md", "gyaanix9@example.com", store.read("memory.md"))
check("callback fired once", calls["n"], 1)

# ---- a re-statement (different case/spacing) does not duplicate ----
r2 = reg.execute("remember", {"fact": "  user's TEST email is gyaanix9@example.com "})
contains("duplicate says already known", "already known", r2)
check("still one remembered line", len(store.lines("memory.md")), 1)

# ---- scope=user writes the user profile ----
reg.execute("remember", {"fact": "Lukas prefers Vim keybindings", "scope": "user"})
contains("scope=user goes to user.md", "Vim keybindings", store.read("user.md"))
check("scope=user left memory.md alone", len(store.lines("memory.md")), 1)

# ---- forget removes matching lines from either file ----
rf = reg.execute("forget", {"fact": "test email"})
contains("forget reports removal", "forgot 1", rf)
check("fact removed from memory.md", "gyaanix9" in store.read("memory.md"), False)
check("callback keeps firing", calls["n"] >= 4, True)

# ---- forget with no match is honest ----
check("forget miss message",
      "nothing matched" in reg.execute("forget", {"fact": "not-there"}), True)

print()
if fails:
    print(f"{len(fails)} FAILED: {fails}")
    sys.exit(1)
print("all memory-tool checks passed")
