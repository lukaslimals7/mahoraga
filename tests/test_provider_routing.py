"""Per-provider max_tokens (local clamp) + cloud-for-email routing.

Offline: temp config, no calls to the endpoints.

Run: python3 tests/test_provider_routing.py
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
memdb.DB_PATH = tmp / "memory.db"

from mahoraga.core.runtime import Mahoraga

fails = []


def check(label, got, want):
    ok = got == want
    print(("PASS" if ok else "FAIL"), "-", label,
          "" if ok else f"(got {got!r}, want {want!r})")
    if not ok:
        fails.append(label)


def build(cfg, name="config.json"):
    p = tmp / name
    p.write_text(json.dumps(cfg))
    return Mahoraga(config_path=str(p))


base = {
    "active": "local",
    "max_tokens": 65536,
    "context_window": 8192,
    "system": "x",
    "email_provider": "cloud",
    "providers": {
        "local": {"base_url": "http://127.0.0.1:9/v1", "model": "m",
                  "api_key_env": "", "context_window": 8192},
        "cloud": {"base_url": "https://example.com/v1", "model": "c",
                  "api_key_env": "", "context_window": 32768},
    },
}
a = build(base, "a.json")

check("local max_tokens clamped to 2048", a.provider.max_tokens, 2048)
check("cloud keeps global max_tokens",
      a._make_provider("cloud", base["providers"]["cloud"]).max_tokens, 65536)
check("mail turn routes to cloud", a._turn_provider_for("check my mail")[1], "cloud")
check("chat turn stays local", a._turn_provider_for("write a poem")[1], "local")
check("_mail_turn detects mail", a._mail_turn("any new mail?"), True)
check("_mail_turn ignores chat", a._mail_turn("tell me a joke"), False)

explicit = json.loads(json.dumps(base))
explicit["providers"]["local"]["max_tokens"] = 512
b = build(explicit, "b.json")
check("explicit per-provider max_tokens wins", b.provider.max_tokens, 512)

# no email_provider -> even a mail turn stays on the active provider
no_route = json.loads(json.dumps(base))
no_route.pop("email_provider", None)
c = build(no_route, "c.json")
check("no email_provider -> mail stays local",
      c._turn_provider_for("check my mail")[1], "local")

print()
if fails:
    print(f"{len(fails)} FAILED: {fails}")
    sys.exit(1)
print("all provider-routing checks passed")
