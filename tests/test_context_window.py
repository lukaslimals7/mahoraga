"""Per-model context window: detection parsers + resolution/caching.

Offline — no network. A temp config pins explicit overrides; detection is
stubbed on the provider instance.

Run: python3 tests/test_context_window.py
"""
import json
import os
import pathlib
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from mahoraga.core.runtime import Mahoraga
from mahoraga.llm import openai_compat as oc

fails = []


def check(label, got, want):
    ok = got == want
    print(("PASS" if ok else "FAIL"), "-", label,
          "" if ok else f"(got {got!r}, want {want!r})")
    if not ok:
        fails.append(label)


# ---- 1. detection parsers -------------------------------------------------
openrouter = {"data": [
    {"id": "xiaomi/mimo-v2.6-pro", "context_length": 262144},
    {"id": "xiaomi/mimo-v2.6-flash", "context_length": 131072,
     "top_provider": {"context_length": 65536}},
]}
check("openrouter context", oc._find_context(openrouter, "xiaomi/mimo-v2.6-pro"), 262144)
check("openrouter top_provider fallback",
      oc._find_context(openrouter, "xiaomi/mimo-v2.6-flash"), 131072)
check("no match -> None", oc._find_context(openrouter, "nope/model"), None)
# NVIDIA-style /models with no context info
check("no context field -> None",
      oc._find_context({"data": [{"id": "meta/llama"}]}, "meta/llama"), None)

check("llama.cpp n_ctx", oc._ctx_from_props({"n_ctx": 32768}), 32768)
check("llama.cpp default_generation_settings",
      oc._ctx_from_props({"default_generation_settings": {"n_ctx": 4096}}), 4096)
check("props no n_ctx -> None", oc._ctx_from_props({"x": 1}), None)

ollama = {"model_info": {"llama.context_length": 8192, "general.x": 1}}
check("ollama context_length", oc._ctx_from_ollama(ollama), 8192)
check("ollama no info -> None", oc._ctx_from_ollama({"model_info": {}}), None)


# ---- 2. resolution: per-model > per-provider > detected > global ----------
tmp = pathlib.Path(tempfile.mkdtemp())
cfg = {
    "active": "cloud",
    "temperature": 0.7,
    "max_tokens": 4096,
    "context_window": 8192,
    "system": "x",
    "providers": {
        "cloud": {"base_url": "http://127.0.0.1:9/v1", "model": "m1",
                  "api_key_env": "",
                  "context_windows": {"m1": 200000, "m2": 32768}},
        "prov": {"base_url": "http://127.0.0.1:9/v1", "model": "x",
                 "api_key_env": "", "context_window": 65536},
        "bare": {"base_url": "http://127.0.0.1:9/v1", "model": "y",
                 "api_key_env": ""},
    },
}
(tmp / "config.json").write_text(json.dumps(cfg))

agent = Mahoraga(config_path=str(tmp / "config.json"))

# per-model override
check("active m1 -> per-model override", agent.context_window, 200000)
check("ctx.max_tokens tracks it", agent.ctx.max_tokens, 200000)

# model switch picks that model's override
agent.set_model("m2")
check("switch to m2 -> its override", agent.context_window, 32768)

# per-provider default
agent.switch_provider("prov")
check("per-provider context_window", agent.context_window, 65536)

# detection path: bare provider has no config value -> use detected (cached)
agent.switch_provider("bare")           # detection runs against 127.0.0.1:9, fails fast -> None
check("bare falls back to global", agent.context_window, 8192)

calls = {"n": 0}


def fake_ctx(model=""):
    calls["n"] += 1
    return 131072


agent.provider.context_length = fake_ctx  # type: ignore[assignment]
agent._ctx_detect.clear()
agent.refresh_context_window()
check("detected value wins over global", agent.context_window, 131072)
agent.refresh_context_window()          # second call must hit cache
check("detection cached (one network call)", calls["n"], 1)


print()
if fails:
    print(f"{len(fails)} FAILED: {fails}")
    sys.exit(1)
print("all context-window checks passed")
