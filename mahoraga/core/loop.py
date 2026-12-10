"""The agent loop — the beating heart, ~50 lines.

While the model returns tool calls: approve → execute → feed results back.
When it returns plain text: that's the answer, turn ends. Budget guards both.
"""
from __future__ import annotations
import json
from ..tools.registry import Registry
from ..tools.executor import execute, TAINT_TOOLS, SAFE_AFTER_TAINT
from ..llm.provider import LLMProvider, ChatResponse
from ..core.context import Context
from ..core.budget import Budget

def run_turn(user_text: str, ctx: Context, provider: LLMProvider,
             registry: Registry, budget: Budget,
             yolo: bool = False, on_thinking=None, on_tool=None,
             on_delta=None, on_reason=None, tools_on: bool = True,
             on_result=None, reasoning: bool = True,
             on_usage=None, extra_user: str = "",
             compact_tools: bool = False,
             tool_allowlist: set[str] | None = None) -> str:
    """One user turn → final assistant answer (may involve many tool calls).

    ``extra_user`` is prefixed to the user message for this turn (used to inject a
    fresh inbox snapshot). Keeping it in the user turn — not the system prompt —
    leaves the system+tools prefix stable so llama.cpp can reuse its KV cache.
    """
    ctx.add_user((extra_user + "\n\nUser message: " + user_text) if extra_user else user_text)
    tools = registry.schemas(compact=compact_tools) if tools_on else None
    if tools is not None and tool_allowlist is not None:
        tools = [t for t in tools if t["function"]["name"] in tool_allowlist]
    allowlist = tool_allowlist

    while True:
        reason = budget.exhausted()
        if reason:
            return f"[mahoraga stopped: {reason}]"
        budget.charge_turn()

        if on_thinking:
            on_thinking()

        resp = provider.chat(ctx.build_payload(), tools=tools,
                             stream=bool(on_delta), on_delta=on_delta,
                             on_reason=on_reason, reasoning=reasoning)
        budget.charge_tokens(resp.usage.get("total_tokens", 0))  # type: ignore[attr-defined]
        if on_usage:
            on_usage(resp.usage)  # type: ignore[attr-defined]

        if not resp.tool_calls:  # type: ignore[attr-defined]
            ctx.add_assistant(resp.content)  # type: ignore[attr-defined]
            return resp.content  # type: ignore[attr-defined]

        # record the assistant's tool_call message exactly as OpenAI wants it
        ctx.add_assistant_tool_calls([
            {"id": tc["id"], "type": "function",
             "function": {"name": tc["name"],
                          "arguments": json.dumps(tc["arguments"])}}
            for tc in resp.tool_calls  # type: ignore[attr-defined]
        ])

        for tc in resp.tool_calls:  # type: ignore[attr-defined]
            if on_tool:
                on_tool(tc["name"], tc["arguments"])
            import time as _time
            _t0 = _time.time()
            result = execute(registry, tc["name"], tc["arguments"], yolo=yolo,
                             allowlist=allowlist)
            if on_result:
                on_result(tc["name"], tc["arguments"], result,
                          _time.time() - _t0)
            ctx.add_tool_result(tc["id"], result)
            if tc["name"] in TAINT_TOOLS and tool_allowlist is None:
                allowlist = SAFE_AFTER_TAINT
                if tools is not None:
                    tools = [t for t in tools
                             if t["function"]["name"] in allowlist]
