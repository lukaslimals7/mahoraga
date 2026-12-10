"""Compact tool schemas — the local-model prefill fix."""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from mahoraga.tools.registry import Registry

fails = []


def check(label, got, want):
    ok = got == want
    print(("PASS" if ok else "FAIL"), "-", label,
          "" if ok else f"(got {got!r}, want {want!r})")
    if not ok:
        fails.append(label)


long_desc = ("This is a long description that explains the tool in great detail. "
             "It keeps going with more sentences that a small model does not need. "
             "And more text after that for good measure. " * 2)
long_param = "A very long parameter description that also goes on and on. " * 6

reg = Registry()
reg.register("demo", long_desc, {
    "type": "object",
    "properties": {
        "path": {"type": "string", "description": long_param},
        "n": {"type": "integer", "description": "count", "default": 3},
    },
    "required": ["path"],
}, lambda path, n=1: "ok")

full = json.dumps(reg.schemas())
compact = json.dumps(reg.schemas(compact=True))
check("compact is much smaller", len(compact) < len(full) // 2, True)
check("name kept", reg.schemas(compact=True)[0]["function"]["name"], "demo")
check("required kept",
      reg.schemas(compact=True)[0]["function"]["parameters"]["required"], ["path"])
check("tool description truncated",
      len(reg.schemas(compact=True)[0]["function"]["description"]) <= 141, True)
check("param description truncated",
      len(reg.schemas(compact=True)[0]["function"]["parameters"]
          ["properties"]["path"]["description"]) <= 41, True)
check("default dropped in compact",
      "default" in reg.schemas(compact=True)[0]["function"]["parameters"]
      ["properties"]["n"], False)
check("default kept in full",
      reg.schemas()[0]["function"]["parameters"]["properties"]["n"].get("default"), 3)
check("full schema still long",
      len(reg.schemas()[0]["function"]["description"]) > 200, True)
check("compact did not mutate the originals",
      len(reg.schemas()[0]["function"]["parameters"]["properties"]["path"]
          ["description"]) > 200, True)

print()
if fails:
    print(f"{len(fails)} FAILED: {fails}")
    sys.exit(1)
print("all compact-tool checks passed")
