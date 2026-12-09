"""Persistent memory files — Mahoraga's always-on layer.

Two plain Markdown files under ~/.mahoraga/:

    memory.md   cross-session facts the agent should always know
    user.md     the user's identity, preferences, style

Both are injected into the system prompt on every turn, so they survive
restarts without the model having to call a tool. They are plain text:
editable by hand, diffable, and movable between machines with export/import
(one JSON bundle, or a directory of the two files).

This is deliberately NOT the SQLite history (that is the conversation log).
Memory is the narrow, high-signal layer that is present in every session.
"""
from __future__ import annotations
import json, pathlib

DATA_DIR = pathlib.Path.home() / ".mahoraga"
FILES = ("memory.md", "user.md")
DEFAULT_BUDGET = 2000          # chars per file that reach the model


class MemoryStore:
    def __init__(self, data_dir=None):
        self.dir = pathlib.Path(data_dir).expanduser() if data_dir else DATA_DIR
        self.dir.mkdir(parents=True, exist_ok=True)

    # ---- raw file access ----

    def path(self, name: str) -> pathlib.Path:
        if name not in FILES:
            raise ValueError(f"unknown memory file: {name} (have: {', '.join(FILES)})")
        return self.dir / name

    def read(self, name: str = "memory.md") -> str:
        try:
            return self.path(name).read_text()
        except OSError:
            return ""

    def write(self, name: str, text: str) -> None:
        self.path(name).write_text(text)

    def append(self, name: str, line: str) -> bool:
        """Add one fact, de-duplicating. Returns True if it was new."""
        return self.add(name, line)

    @staticmethod
    def _norm(line: str) -> str:
        return " ".join((line or "").split()).casefold()

    def lines(self, name: str = "memory.md") -> list[str]:
        """The non-blank lines currently stored (comments/blank dropped)."""
        return [l for l in self.read(name).splitlines() if l.strip()]

    def dedupe(self, name: str = "memory.md") -> int:
        """Drop exact duplicate lines (case/whitespace-insensitive), keep order.

        Returns how many duplicate lines were removed.
        """
        raw = self.read(name).splitlines()
        seen: set[str] = set()
        kept: list[str] = []
        for line in raw:
            if not line.strip():
                continue
            key = self._norm(line)
            if key in seen:
                continue
            seen.add(key)
            kept.append(line)
        removed = len([l for l in raw if l.strip()]) - len(kept)
        if removed:
            self.write(name, ("\n".join(kept) + "\n") if kept else "")
        return removed

    def add(self, name: str, line: str) -> bool:
        """Append a fact unless an equivalent line already exists.

        De-duplicates the file first, so repeats collapse to one line. Returns
        True if the fact was newly added, False if it was already present.
        """
        line = " ".join((line or "").split()).strip()
        if not line:
            raise ValueError("empty memory line")
        self.dedupe(name)
        if self._norm(line) in {self._norm(l) for l in self.lines(name)}:
            return False
        body = self.read(name).rstrip("\n")
        self.write(name, (body + "\n" + line if body else line) + "\n")
        return True

    def remove(self, name: str, needle: str) -> int:
        """Remove every line containing `needle` (case-insensitive). Returns count."""
        needle = (needle or "").strip().lower()
        if not needle:
            return 0
        kept, removed = [], 0
        for line in self.read(name).splitlines():
            if not line.strip():
                continue
            if needle in line.lower():
                removed += 1
                continue
            kept.append(line)
        if removed:
            self.write(name, ("\n".join(kept) + "\n") if kept else "")
        return removed

    # ---- prompt injection ----

    def inject(self, budget: int | None = DEFAULT_BUDGET) -> str:
        """The block appended to the system prompt. Capped per file so a
        long memory can never crowd out the conversation.

        ``budget`` of ``None`` or ``<= 0`` means **no cap** (inject the whole
        file). A positive value truncates with a marker.
        """
        out = []
        for name, title in (("memory.md", "PERSISTENT MEMORY"),
                            ("user.md", "USER PROFILE")):
            body = self.read(name).strip()
            if not body:
                continue
            if budget and budget > 0 and len(body) > budget:
                body = (body[:budget]
                        + f"\n… [truncated — {len(body)} chars total, "
                          f"edit {self.dir / name}; raise memory_budget or set 0 "
                          f"for no cap]")
            out.append(f"## {title}\n{body}")
        return "\n\n".join(out)

    # ---- import / export ----

    def export(self, dest) -> str:
        """Write both files to `dest` — a JSON bundle, or a directory.

        A path with no suffix (or an existing directory) is treated as a
        directory; anything else is written as one JSON bundle.
        """
        dest = pathlib.Path(dest).expanduser()
        if dest.is_dir() or not dest.suffix:
            dest.mkdir(parents=True, exist_ok=True)
            for name in FILES:
                (dest / name).write_text(self.read(name))
            return str(dest)
        bundle = {"version": 1, "memory": self.read("memory.md"),
                  "user": self.read("user.md")}
        dest.write_text(json.dumps(bundle, indent=2, ensure_ascii=False))
        return str(dest)

    def import_(self, src, overwrite: bool = True) -> dict:
        """Read a bundle, a directory of the two files, or a single .md."""
        src = pathlib.Path(src).expanduser()
        if not src.exists():
            raise FileNotFoundError(src)
        written = []
        if src.is_dir():
            for name in FILES:
                f = src / name
                if f.is_file():
                    self.write(name, f.read_text())
                    written.append(name)
            return {"written": written, "source": str(src)}
        if src.suffix == ".md":
            self.write("memory.md", src.read_text())
            return {"written": ["memory.md"], "source": str(src)}
        data = json.loads(src.read_text())
        if not isinstance(data, dict):
            raise ValueError("memory bundle must be a JSON object")
        for key, name in (("memory", "memory.md"), ("user", "user.md")):
            val = data.get(key)
            if val is None:
                continue
            if overwrite or not self.read(name).strip():
                self.write(name, val)
                written.append(name)
        return {"written": written, "source": str(src)}
