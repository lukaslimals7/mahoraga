"""Email enable/disable gate: PID marker, staleness, and status.

No network. Uses a temp MAHORAGA_HOME.

Run: python3 tests/test_email_state.py
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from mahoraga.gateway import email_state as es

fails = []


def check(label, got, want):
    ok = got == want
    print(("PASS" if ok else "FAIL"), "-", label,
          "" if ok else f"(got {got!r}, want {want!r})")
    if not ok:
        fails.append(label)


_prev_home = os.environ.get("MAHORAGA_HOME")
os.environ["MAHORAGA_HOME"] = tempfile.mkdtemp()
es.disable()

check("disabled by default", es.is_enabled(), False)
check("status disabled has no pid", es.status().get("enabled"), False)

# enabling with this (live) process marks it enabled
es.enable(os.getpid())
check("enabled after enable", es.is_enabled(), True)
check("status reports enabled", es.status().get("enabled"), True)
check("status carries pid", es.status().get("pid"), os.getpid())

# disabling clears it
es.disable()
check("disabled after disable", es.is_enabled(), False)
es.disable()  # idempotent
check("double disable is safe", es.is_enabled(), False)

# a dead PID is treated as disabled AND the stale marker is cleaned up
es.enable(2_000_000_000)  # no such pid
st = es.status()
check("dead pid -> disabled", st.get("enabled"), False)
check("stale pid reported", st.get("stale_pid"), 2_000_000_000)
check("stale marker removed", es.state_path().exists(), False)


# restore
if _prev_home is None:
    os.environ.pop("MAHORAGA_HOME", None)
else:
    os.environ["MAHORAGA_HOME"] = _prev_home


print()
if fails:
    print(f"{len(fails)} FAILED: {fails}")
    sys.exit(1)
print("all email state checks passed")
