"""Tool registry: register, describe, execute. One tool = name + description + params + fn."""
from __future__ import annotations
import copy, json, inspect, typing


def _short(text: str, limit: int) -> str:
    """Collapse whitespace and cut to the first sentence (or ``limit`` chars)."""
    text = " ".join((text or "").split())
    if len(text) <= limit:
        return text
    for sep in (". ", " — ", "; "):
        i = text.find(sep, 0, limit)
        if i >= 20:
            return text[:i + 1].rstrip()
    cut = text[:limit].rsplit(" ", 1)[0]
    return cut.rstrip(" ,;:") + "…"


def _compact_params(params, limit: int = 40):
    """Deep-copy a parameter schema: drop defaults/titles, shorten descriptions.

    The model does not need ``default`` (the tool applies it) or ``title``; both
    cost tokens on every request. This roughly halves the parameter payload.
    """
    if not isinstance(params, dict):
        return params
    out = copy.deepcopy(params)

    def walk(node):
        if isinstance(node, dict):
            node.pop("default", None)
            node.pop("title", None)
            if isinstance(node.get("description"), str):
                node["description"] = _short(node["description"], limit)
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(out)
    return out

class Tool:
    def __init__(self, name: str, description: str, parameters: dict, fn):
        self.name = name
        self.description = description
        self.parameters = parameters
        self.fn = fn

    def schema(self) -> dict:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }

class Registry:
    def __init__(self):
        self.tools: dict[str, Tool] = {}

    def register(self, name: str, description: str, parameters: dict, fn):
        self.tools[name] = Tool(name, description, parameters, fn)

    def schemas(self, compact: bool = False) -> list[dict]:
        """Tool schemas. ``compact`` trims descriptions for small local models —
        the full set is ~13k chars (~4.5k tokens), which dominates first-token
        prefill on a 1B model."""
        if not compact:
            return [t.schema() for t in self.tools.values()]
        return [{
            "type": "function",
            "function": {
                "name": t.name,
                "description": _short(t.description, 140),
                "parameters": _compact_params(t.parameters, 40),
            },
        } for t in self.tools.values()]

    def execute(self, name: str, arguments: dict) -> str:
        tool = self.tools.get(name)
        if not tool:
            return json.dumps({"error": f"unknown tool: {name}"})
        try:
            result = tool.fn(**arguments)
            return str(result) if not isinstance(result, str) else result
        except Exception as e:
            return json.dumps({"error": f"{type(e).__name__}: {e}"})
