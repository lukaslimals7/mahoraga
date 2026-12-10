"""Mahoraga TUI — three regions, stdlib ANSI only, Pi-clean:

    ┌─────────────────────────────┐
    │   the wheel — spins,        │  rows 1..wheel_h (plain glyphs, exact
    │   always, that's the brand  │  width, never wraps, never scrolls)
    ├─────────────────────────────┤
    │   persistent text pane:     │  conversation, thinking, answers, tools
    │   streams live, never lost  │  — wrapped by VISUAL width, ANSI-safe
    ├─────────────────────────────┤
    │ ❯ your prompt               │  bottom row
    └─────────────────────────────┘

Terminal hardening: autowrap is disabled inside the alt screen, so a too-long
line can only clip at the right edge — it can never wrap, scroll, or shift the
layout. Every painted row ends in \\033[K (clear to end of line).
"""
from __future__ import annotations
import sys, os, threading, time, json, re, shutil, queue

from ..core.runtime import Mahoraga
from ..llm import catalog
from ..llm.provider import Cancelled
from ..core.wheel import _make_frame, HIDE_CURSOR, SHOW_CURSOR, RESET
from ..policy import approval
from .lineedit import LineEditor, complete, set_raw, restore
from .picker import Picker, window_slice
from .approve import ApprovalDialog
from .markdown import render as md_render

BOLD = "\033[1m"; DIM = "\033[2m"; CYAN = "\033[36m"; GOLD = "\033[33m"
GREEN = "\033[32m"; RED = "\033[31m"; R0 = "\033[0m"

# block renderer palette (OpenCode-style banded output)
INK = "\033[38;2;236;234;229m"      # reading text
ITAL = "\033[3m"                     # thinking
GRTXT = "\033[38;2;198;222;198m"     # pale green text on tool cards
BG_USER = "\033[48;2;38;52;72m"      # slate-blue user band
BG_TOOL = "\033[48;2;33;48;37m"      # deep-green tool card


def _md(s: str, width: int = 100, tables: bool = True) -> str:
    """Markdown -> clean terminal text (tables become aligned columns).
    `tables=False` for raw program output, where `|` may be real data."""
    return md_render(s, width, tables)

# A visible cursor is not necessarily a blinking one: terminals remember the
# last DECSCUSR they were given, and several profiles ship a steady block. Ask
# for a blinking bar at the prompt, and hand the default back on exit.
CURSOR_BLINK = "\033[?12h\033[5 q"
CURSOR_DEFAULT = "\033[?12l\033[0 q"

ALT_ON = "\033[?1049h"
ALT_OFF = "\033[?1049l"
NOWRAP = "\033[?7l"      # never autowrap: layout can't be shifted by long lines
WRAP_ON = "\033[?7h"
BRACKETED_PASTE_ON = "\033[?2004h"
BRACKETED_PASTE_OFF = "\033[?2004l"

_ANSI = re.compile(r"\x1b\[[0-9;]*m")

_ANSI_FULL = re.compile(
    r"\x1b\[[0-9;?]*[ -/]*[@-~]"            # CSI: colours, cursor moves, clears
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"   # OSC: window titles, hyperlinks
    r"|\x1b[@-Z\\-_]"                       # two-character escapes
)


def _clean(text: str) -> str:
    """Strip escapes and control characters from text we did not author.

    Command output (ls --color, apt, nmap) carries cursor-addressed escapes.
    Printed verbatim into an absolutely-addressed pane they repaint other rows —
    that is the scrambled screen. Nothing we render may carry an escape we did
    not put there ourselves.
    """
    if not text:
        return ""
    t = _ANSI_FULL.sub("", text.replace("\r\n", "\n").replace("\r", "\n"))
    return "".join(ch for ch in t if ch in "\n\t" or ord(ch) >= 0x20)


# ---- commands: ONE table, used by completion, /help and the drift test -----
# Completing from a hand-maintained list is how /cd, /pwd, /mouse, /reasoning
# and /wheel ended up invisible to Tab. Add a command here and it is complete
# everywhere; tests/test_commands.py fails if a dispatch branch has no entry.
COMMAND_SPEC: list[tuple[str, str, str]] = [
    ("/help", "", "this"),
    ("/quit", "", "exit"),
    ("/new", "", "fresh context (memory keeps history)"),
    ("/stop", "", "stop the reply in flight + drop the queue"),
    ("/provider", "[name|add|rm]", "scroll & pick a provider · switch · add · rm"),
    ("/key", "[provider] <key>", "paste a key → config entry + .env + a proven model"),
    ("/model", "[n|name|refresh]", "scroll & pick a model · number · refresh"),
    ("/tools", "on|off", "list tools / enable or disable them"),
    ("/reasoning", "on|off", "show or hide the model's thinking"),
    ("/wheel", "sticky|auto|full|<rows>", "banner size"),
    ("/allow", "[regex|rm <n>]", "list / whitelist / remove a rule"),
    ("/cd", "<path>", "change the shell working dir (persists)"),
    ("/pwd", "", "where the shell runs"),
    ("/mouse", "on|off", "wheel-scroll the pane (off = native copy/paste)"),
    ("/memory", "[show|view|dedupe|budget|edit|export|import]", "recent turns · show/view · dedupe · budget · edit · export/import"),
    ("/backup", "export [path] [secrets] | import <zip> [secrets]", "back up / restore memory + config (sensitive)"),
    ("/clear", "", "wipe stored memory"),
    ("/skills", "[show|import|rm]", "list / show / import / remove skills"),
    ("/skill", "<name>", "load a skill into this session"),
]
# Fixed candidate words per command — data, so it can be tested and cannot drift
# silently the way the old inline branch chain did.
STATIC_ARG_POOL: dict[str, list[str]] = {
    "/key": catalog.names(),          # the catalog is data — Tab can offer it
    "/reasoning": ["on", "off"],
    "/mouse": ["on", "off"],
    "/tools": ["on", "off"],
    "/wheel": ["sticky", "auto", "full"],
    "/allow": ["rm"],
    "/memory": ["show", "view", "dedupe", "budget", "edit", "export", "import", "off"],
    "/backup": ["export", "import", "secrets"],
    "/skills": ["show", "import", "rm"],
}
COMMAND_ALIASES = {"/exit": "/quit", "/q": "/quit"}
COMMAND_NAMES = [name for name, _, _ in COMMAND_SPEC] + list(COMMAND_ALIASES)


def complete_line(buf: str, cur: int, names: list[str], arg_pool) -> tuple | None:
    """Tab completion for one prompt line.

    Before the first space: command names. After it: whatever `arg_pool(cmd)`
    returns. Pure, so tests drive it without a terminal.
    """
    try:
        head = buf[:cur]
        if not head.startswith("/"):
            return None
        if " " not in head:
            return complete(buf, cur, names, 0)
        cmd, _, rest = head.partition(" ")
        if cmd == "/allow" and rest.startswith("rm "):
            return complete(buf, cur, arg_pool("/allow rm"), len("/allow rm "))
        pool = arg_pool(cmd)
        if not pool:
            return None
        return complete(buf, cur, pool, len(cmd) + 1)
    except Exception:
        return None      # Tab doing nothing beats Tab killing the prompt


def parse_key_arg(arg: str) -> tuple[str | None, str]:
    """`/key` argument → (provider or None, secret). Never raises, never eats a
    key: a pasted key has no spaces, so a second word can only be a provider.

    Bare `/key` used to crash the whole TUI here (empty split → index error),
    so this is a pure function with a test rather than inline prompt code.
    """
    bits = (arg or "").split()
    if not bits:
        return None, ""
    if len(bits) == 1:
        return None, bits[0]
    return bits[0], bits[1]


def error_hint(err) -> str:
    """What to DO about a failed call, in one line. Empty when there's nothing
    useful to add.

    HTTP codes from these platforms are actively misleading: NVIDIA answers 404
    "Function … Not found for account" for a model the account isn't granted,
    and 410 for a model it retired — neither means the URL or the key is wrong,
    so the raw message alone leaves the user stuck. Pure function: tested.
    """
    code = getattr(err, "code", None)
    text = str(err or "").lower()
    if code in (401, 403):
        return ("that key was rejected — /key <provider> <key> to replace it, "
                "or /provider to switch")
    if code == 410 or "end of life" in text or "no longer available" in text:
        return ("the service retired this model — /model refresh picks one that "
                "still answers")
    if code == 404 and ("not found for account" in text or "function" in text):
        return ("the account isn't granted this model — /model refresh scans for "
                "the ones that do answer")
    if code == 404:
        return ("404 — wrong base_url, wrong path, or that model doesn't exist "
                "here · /provider to check the endpoint")
    if code in (429, 402):
        return "rate limit or no credit on this key — /provider to switch, or wait"
    if code is None:
        return ("the endpoint didn't answer — /provider to switch, or check it's "
                "running (local servers: /model refresh)")
    return ""


def vis_len(s: str) -> int:
    """Display columns: SGR escapes and control chars occupy none."""
    return sum(0 if ord(c) < 0x20 else 1 for c in _ANSI.sub("", s))


def one_line(text: str) -> str:
    """A painted row is ONE physical line — flatten anything that would move
    the cursor.

    A raw \\n or \\r inside a row's text makes the terminal walk down and keep
    writing, so the tail of the row lands on the rows below the pane: the
    separator, the input row and the status bar. Nothing repaints the input
    row except the prompt, so the spill stays on screen — pane output visibly
    leaking into the prompt line.
    """
    return text.replace("\r", " ").replace("\n", " ")


def wrap_ansi(line: str, width: int) -> list[str]:
    """Wrap on spaces by VISUAL width; escape codes don't count toward length."""
    out, cur = [], ""
    for word in line.split(" "):
        cand = f"{cur} {word}" if cur else word
        if vis_len(cand) > width and cur:
            out.append(cur)
            cur = word
        else:
            cur = cand
    out.append(cur)
    return out or [""]


# Aspect ratio of the art. The shape comes from w/h (rx = w*0.285, ry = h*0.245)
# and terminal cells are ~2:1 tall, so the original 112x19 (5.9:1) rendered as a
# flattened pancake. 4.0 keeps a visible rim and still fills the top band.
_WHEEL_ASPECT = 4.0


def _wheel_height(rows: int, compact: bool) -> int:
    """Height of the wheel region (title line + art rows).

    Compact terminals get the 2-line spinner. Otherwise the wheel takes about a
    third of the height in stable 2-row steps — so it grows with the window
    instead of being pinned at 21 — clamped to a floor of 9 (the art itself
    needs 8 rows) and a ceiling of 28 so the transcript keeps most of the screen.
    """
    if compact:
        return 2
    # 21 is the size the banner was designed at — never shrink below it (that's
    # what made it look squashed); grow gently on tall terminals, cap at 28.
    return max(21, min(28, int(rows * 0.45)))


def _at(row: int, col: int = 1) -> str:
    return f"\033[{row};{col}H"


class Screen:
    """Wheel on top, persistent pane in the middle, input on the bottom row."""

    def __init__(self):
        size = shutil.get_terminal_size((110, 38))
        self.cols, self.rows = size.columns, size.lines
        self.compact = self.rows < 30
        # bottom block: rule (rows-2) + input (rows-1) + status bar (rows)
        self.status_row = self.rows
        self.input_row = self.rows - 1
        self.sep_row = self.rows - 2
        self.busy = False               # True while the model works
        self._ever_busy = False         # has a turn run yet? (sticky collapse)
        # "sticky" = shrink at the first reply and stay small until restart,
        # "auto"   = shrink while streaming, grow back when idle,
        # "full"   = always the big banner, or an int = that many rows.
        self.wheel_setting = "sticky"
        self.wheel_h = 2 if self.compact else _wheel_height(self.rows, self.compact)
        self.pane_top = self.wheel_h + 1
        self.pane_h = max(3, self.sep_row - 1 - self.wheel_h)
        self.entries: list[dict] = []    # blocks: user/think/answer/note/tool
        self._stream_idx: dict[str, int] = {}
        self.expand_tools = False        # Ctrl+O toggles full tool output
        self._pending_tools: list[int] = []
        self._dirty = threading.Event()
        self._wheel_stop = threading.Event()
        self._lock = threading.RLock()      # guards entries vs the render thread
        self.queued = 0                     # messages waiting behind the current turn
        self._frame = 0
        self._saved_tty = None
        self.mouse = False              # /mouse on enables wheel + tracking
        self.scroll_off = 0             # rows scrolled back from the tail; 0 = follow
        self._last_total = None         # row count at the previous paint (anchoring)
        self.status = "ready"
        self.status_left_extra = ""     # cwd (branch), set by cli()
        self.status_right_extra = ""    # (provider) model, set by cli()
        self.modal = False              # a picker owns the pane: don't repaint it
        self.resize_pending = threading.Event()
        self._input_snapshot = ("", "", 0)   # prompt, buf, cur for repaints
        self.approval_q = queue.Queue()  # tool calls waiting on the human
        # metrics
        self._turn_start = 0.0
        self._tok_received = 0
        self._last_tok_per_sec = 0.0
        self._last_usage: dict = {}
        self._context_tokens = 0
        self._max_context = 8192
        self._model_live = False
        # pasted text preview
        self._paste_preview: str | None = None
        self._paste_lines = 0

    # ---- lifecycle ----

    def enter(self):
        # alt screen + no autowrap + tty raw for the app's whole life.
        # Mouse reporting is OPT-IN (self.mouse, /mouse on): tracking steals
        # the terminal's own text selection, so it stays off by default and
        # copy/paste works natively. PgUp/PgDn scroll without it.
        # Enable bracketed paste so multi-line pastes arrive as one event.
        sys.stdout.write(ALT_ON + NOWRAP + HIDE_CURSOR + "\033[?1007l" + BRACKETED_PASTE_ON)
        if self.mouse:
            sys.stdout.write("\033[?1000h\033[?1006h")
        sys.stdout.flush()
        if sys.stdin.isatty():
            self._saved_tty = set_raw(sys.stdin.fileno())
        threading.Thread(target=self._loop, daemon=True).start()

    def set_mouse(self, on: bool):
        self.mouse = on
        sys.stdout.write("\033[?1000h\033[?1006h" if on
                         else "\033[?1006l\033[?1000l")
        sys.stdout.flush()
        self._dirty.set()

    def leave(self):
        self._settle_approvals()        # a worker must never hang on the way out
        self._wheel_stop.set()
        if self._saved_tty is not None:
            restore(sys.stdin.fileno(), self._saved_tty)
        sys.stdout.write("\033[?1006l\033[?1000l"
                         + R0 + CURSOR_DEFAULT + SHOW_CURSOR
                         + WRAP_ON + ALT_OFF + RESET + BRACKETED_PASTE_OFF)
        sys.stdout.flush()

    # ---- painting ----

    def _paint_wheel(self):
        out = ["\033[s"]          # save cursor: painting must never steal it
        if self.compact or self.wheel_h < 8:
            glyphs = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
            g = glyphs[self._frame % len(glyphs)]
            out.append(_at(1) + f" {GOLD}{g} MAHORAGA{R0}\033[K")
            if self.wheel_h >= 2:
                label = one_line(self.status) + ("  ·  ctrl+c stops" if self.busy else "")
                out.append(_at(2) + f" {DIM}{label}{R0}\033[K")
            for r in range(3, self.wheel_h + 1):
                out.append(_at(r) + "\033[2K")
            out.append("\033[u")   # hand the cursor back to the prompt row
        else:
            # The art's shape comes from the w/h ratio (rx = w*0.285, ry = h*0.245),
            # so shrinking height alone squashes the wheel. Keep the designed
            # proportion — 112 cols x 19 rows — and scale both axes together.
            art_h = max(8, self.wheel_h - 2)          # -1 title, -1 region line
            art_w = max(28, min(self.cols - 1, int(art_h * _WHEEL_ASPECT)))
            pad = max(0, (self.cols - 1 - art_w) // 2)
            frame = _make_frame(self._frame, art_w, art_h, color=False)
            lines = frame.split("\n")[: self.wheel_h - 1]
            for i, line in enumerate(lines):
                out.append(_at(1 + i) + (" " * pad) + line[: self.cols - 1] + "\033[K")
            for i in range(len(lines), self.wheel_h - 1):
                out.append(_at(1 + i) + "\033[K")
            out.append("\033[u")      # restore cursor to wherever the user is typing
        sys.stdout.write("".join(out))
        sys.stdout.flush()

    def _wrap_plain(self, text: str, width: int, style: str = "") -> list[str]:
        """Wrap clean text and re-apply the style to every visual row."""
        out = []
        for para in text.split("\n"):
            if not para:
                continue
            for w in wrap_ansi(para, width):
                out.append(style + w if style else w)
        return out

    def _wrapped(self) -> list[tuple[str, str]]:
        with self._lock:
            return self._wrapped_locked()

    def _wrapped_locked(self) -> list[tuple[str, str]]:
        """Render blocks to rows of (bg, styled_text): user = slate band,
        tools = green cards ($ cmd · output · Took Ns), thinking = dim italic,
        answers = plain ink."""
        W = self.cols - 2
        rows: list[tuple[str, str]] = []
        for e in self.entries:
            k = e.get("kind", "note")
            txt = _clean(e.get("text", ""))
            if k == "note":
                color = e.get("color", "")
                rows += [("", (color + w) if color else w)
                         for w in self._wrap_plain(txt, W)]
            elif k == "user":
                rows.append(("", ""))
                rows += [(BG_USER, w) for w in
                         self._wrap_plain(txt, self.cols - 4, INK)]
                rows.append(("", ""))
            elif k == "think":
                rows += [("", w) for w in
                         self._wrap_plain(_md(txt, W), W, DIM + ITAL)]
                rows.append(("", ""))
            elif k == "answer":
                rows += [("", w) for w in
                         self._wrap_plain(_md(txt, W), W, INK)]
                rows.append(("", ""))
            elif k == "tool":
                rows.append(("", ""))
                meta = f" {DIM}({_clean(str(e['meta']))})" if e.get("meta") else ""
                # The command may be a heredoc — several physical lines, and a
                # single line can also run past the pane. Both become their own
                # rows: one row carrying raw \n's makes the terminal cursor
                # walk down past the pane and spill the rest of the command
                # onto the separator, the input row and the status bar.
                head = _md(_clean(str(e["head"])), tables=False)
                hl: list[str] = []
                for para in head.split("\n"):
                    hl += self._wrap_plain(para, self.cols - 4) or [""]
                for i, line in enumerate(hl):
                    pre = "$ " if i == 0 else "  "
                    post = meta if i == len(hl) - 1 else ""
                    rows.append((BG_TOOL, f"{GRTXT}{pre}{line}{post}"))
                rows.append((BG_TOOL, ""))
                if e.get("out") is None:
                    body = [f"{DIM}running…"]
                else:
                    out_lines = _md(_clean(str(e["out"])), self.cols - 4,
                                    tables=False).rstrip().splitlines() or ["(no output)"]
                    if len(out_lines) > 14 and not self.expand_tools:
                        out_lines = [f"{DIM}… ({len(out_lines) - 14} earlier "
                                     f"lines, ctrl+o to expand)"] + out_lines[-14:]
                    body = [GRTXT + l for l in out_lines]
                    if e.get("dur") is not None:
                        body.append(f"{DIM}Took {e['dur']:.1f}s")
                for b in body:
                    rows += [(BG_TOOL, w) for w in
                             self._wrap_plain(b, self.cols - 4)]
                rows.append((BG_TOOL, ""))
        return rows

    def _paint_pane(self):
        all_lines = self._wrapped()
        total = len(all_lines)
        max_off = max(0, total - self.pane_h)
        # While the reader is scrolled up, new rows land at the bottom. Grow the
        # offset by the same amount so the view holds still on the lines being
        # read — an absolute index drifts while streaming and jumps on resize.
        if (self.scroll_off > 0 and self._last_total is not None
                and total > self._last_total):
            self.scroll_off = min(max_off, self.scroll_off + (total - self._last_total))
        self._last_total = total
        self.scroll_off = max(0, min(self.scroll_off, max_off))
        start = max(0, total - self.pane_h - self.scroll_off)
        lines = all_lines[start:start + self.pane_h]
        out = ["\033[s"]
        for i in range(self.pane_h):
            row = self.pane_top + i
            # Erase the WHOLE line (2K) before drawing: a band from the previous
            # frame otherwise survives behind a now-plain row, which reads as
            # overlapping blocks after a scroll or a resize.
            cell = [_at(row) + R0 + "\033[2K"]
            if i < len(lines):
                bg, text = lines[i]
                text = one_line(text)
                if bg:   # band rows: fill the full width with the background
                    pad = " " * max(0, self.cols - 1 - vis_len(text))
                    cell.append(bg + text + pad + R0 + "\033[K")
                else:
                    cell.append(f"{text}{R0}\033[K")
            out.append("".join(cell))

        # Paste preview overlay (shown at the bottom of the pane, above separator)
        if self._paste_preview is not None:
            self._paint_paste_preview(out)

        out.append("\033[u")
        sys.stdout.write("".join(out))
        sys.stdout.flush()

    def _paint_paste_preview(self, out: list):
        """Render the paste preview at the bottom of the pane."""
        preview_lines = self._paste_preview.split("\n")
        # Show up to pane_h - 2 lines of preview (leave room for hint)
        max_preview = max(1, self.pane_h - 2)
        show_lines = preview_lines[:max_preview]
        hint = f" {DIM}Pasted {self._paste_lines} line{'s' if self._paste_lines != 1 else ''} — Enter to insert, Esc to cancel{R0}"
        start_row = self.pane_top + self.pane_h - len(show_lines) - 1
        for i, line in enumerate(show_lines):
            row = start_row + i
            line_num = f"{i + 1:3d}∙ "
            text = line_num + line
            text = one_line(text)
            if len(text) > self.cols - 1:
                text = text[:self.cols - 1]
            out.append(_at(row) + f"{DIM}{text}{R0}\033[K")
        # Hint row
        hint_row = start_row + len(show_lines)
        out.append(_at(hint_row) + hint + "\033[K")

    def _paint_bottom(self):
        """Rule + status bar (the interactive footer): cwd (branch) left,
        (provider) model • state right. Metrics: context, tok/s, time, live."""
        out = ["\033[s"]
        out.append(_at(self.sep_row) + f"{DIM}{'─' * (self.cols - 1)}{R0}\033[K")
        if self.busy:
            glyphs = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
            g = glyphs[self._frame % len(glyphs)]
            extra = f" · +{self.queued} queued" if self.queued else ""
            state = f"{GOLD}{g} {self.status}{extra} · /stop clears{R0}"
            plain = f"{self.status}{extra} · /stop clears"
        elif self.scroll_off > 0:
            state = f"{GOLD}scrolled up · PgDn to follow{R0}"
            plain = "scrolled up · PgDn to follow"
        else:
            state = f"{DIM}{self.status}{R0}"
            plain = self.status

        # left side: cwd + context size / max context
        left_parts = []
        if self.status_left_extra:
            left_parts.append(f" {DIM}{one_line(self.status_left_extra)}{R0}")
        if self._context_tokens or self._max_context:
            ctx_str = f"{self._context_tokens:,}" if self._context_tokens else "0"
            max_str = f"{self._max_context:,}" if self._max_context else "?"
            left_parts.append(f" {DIM}ctx:{ctx_str}/{max_str}{R0}")
        left = "".join(left_parts)

        # right side: metrics + (provider) model • state
        right_parts = []
        import time as _time
        if self._model_live and self._turn_start:
            elapsed = _time.time() - self._turn_start
            # tokens/sec
            if self._last_tok_per_sec > 0:
                right_parts.append(f"{DIM}{self._last_tok_per_sec:.1f} tok/s{R0}")
            # elapsed time
            right_parts.append(f"{DIM}{elapsed:.1f}s{R0}")
            # live indicator
            right_parts.append(f"{GREEN}● live{R0}")
        elif self.status_right_extra:
            # model loaded but idle
            right_parts.append(f"{DIM}● ready{R0}")
        # provider/model
        if self.status_right_extra:
            right_parts.append(f"{GOLD}{one_line(self.status_right_extra)}{R0}")

        right_plain_parts = []
        if self._model_live and self._turn_start:
            elapsed = _time.time() - self._turn_start
            if self._last_tok_per_sec > 0:
                right_plain_parts.append(f"{self._last_tok_per_sec:.1f} tok/s")
            right_plain_parts.append(f"{elapsed:.1f}s")
            right_plain_parts.append("live")
        elif self.status_right_extra:
            right_plain_parts.append("ready")
        if self.status_right_extra:
            right_plain_parts.append(self.status_right_extra)
        right_plain = " • ".join(right_plain_parts) if right_plain_parts else plain
        if self.status_right_extra and not self._model_live:
            # fallback when not live: just provider/model + state
            right_plain = f"{self.status_right_extra} • {plain}"

        right = " ".join(right_parts) if right_parts else state

        x = self.cols - 1 - vis_len(right_plain)
        out.append(_at(self.status_row) + left + "\033[K")
        out.append(_at(self.status_row, max(2, x)) + right + "\033[K")
        out.append("\033[u")
        sys.stdout.write("".join(out))
        sys.stdout.flush()

    def _wheel_rows(self) -> int:
        """How many rows the banner takes.

        sticky — collapses on the first reply and stays collapsed for the rest of
                 the session (it comes back when Mahoraga is restarted)
        auto   — collapses only while a reply is streaming
        full   — always the full banner
        int    — exactly that many rows (2..28)
        """
        if self.compact:
            return 2
        full = _wheel_height(self.rows, self.compact)
        setting = self.wheel_setting
        if isinstance(setting, int):
            return max(2, min(28, setting))
        if setting == "full":
            return full
        if setting == "auto":
            return 4 if self.busy else full
        # sticky (default): once the first reply starts, stay small
        return 4 if (self.busy or self._ever_busy) else full

    def set_wheel(self, setting) -> str:
        """Change the banner size now, without waiting for a turn."""
        self.wheel_setting = setting
        self.resize_pending.set()
        self._dirty.set()
        return self.wheel_label()

    def wheel_label(self) -> str:
        s = self.wheel_setting
        if isinstance(s, int):
            return f"{s} rows"
        return {"sticky": "sticky (stays small after the first reply)",
                "auto": "auto (grows back when the reply ends)",
                "full": "full banner"}.get(s, str(s))

    def set_busy(self, busy: bool) -> None:
        """Busy changes the layout (the wheel shrinks). The relayout itself is
        handed to the render thread — only it paints stdout."""
        if busy == self.busy:
            return
        self.busy = busy
        if busy:
            self._ever_busy = True
        self.resize_pending.set()
        self._dirty.set()

    def relayout(self):
        """Terminal resized: recompute every region and repaint from scratch.
        Without this, regions keep their old row numbers and text lands in
        the wrong places."""
        size = shutil.get_terminal_size((110, 38))
        self.cols, self.rows = size.columns, size.lines
        self.compact = self.rows < 30
        self.status_row = self.rows
        self.input_row = self.rows - 1
        self.sep_row = self.rows - 2
        self.wheel_h = self._wheel_rows()
        self.pane_top = self.wheel_h + 1
        self.pane_h = max(3, self.sep_row - 1 - self.wheel_h)
        max_off = max(0, len(self._wrapped()) - self.pane_h)
        self.scroll_off = min(self.scroll_off, max_off)   # keep the reader's place
        self._last_total = None
        sys.stdout.write("\033[2J")        # wipe, then repaint absolutely
        self._dirty.set()
        self._paint_wheel()
        if not self.modal:                  # never wipe a picker mid-choice
            self._paint_pane()
        self._paint_bottom()
        self._redraw_input(*self._input_snapshot)

    def _loop(self):
        """Owns the top region always; repaints the pane when dirty."""
        while not self._wheel_stop.is_set():
            if self.resize_pending.is_set():
                self.resize_pending.clear()
                self.relayout()
            self._frame += 1                 # the wheel never stops turning
            self._paint_wheel()
            if self._dirty.is_set():
                self._dirty.clear()
                if not self.modal:          # a picker owns the pane right now
                    self._paint_pane()
            self._paint_bottom()
            time.sleep(0.08)

    # ---- buffer API (main thread) ----

    def say(self, text: str, color: str = ""):
        """Plain note rows (help text, errors, /command output)."""
        with self._lock:
            self.entries.append({"kind": "note", "text": text, "color": color})
        self._dirty.set()

    def user_msg(self, text: str):
        with self._lock:
            self.entries.append({"kind": "user", "text": text})
        self._dirty.set()

    def tool_call(self, head: str, meta: str = "") -> int:
        with self._lock:
            # The model's next sentence belongs AFTER this card. Without this
            # reset the old stream index is reused and the answer is appended to
            # the block above the command — the "output on top of commands" bug.
            self._stream_idx = {}
            self.entries.append({"kind": "tool", "head": head, "meta": meta,
                                 "out": None, "dur": None})
            idx = len(self.entries) - 1
            self._pending_tools.append(idx)
        self._dirty.set()
        return idx

    def tool_result(self, out: str, dur: float):
        with self._lock:
            if self._pending_tools:
                self.entries[self._pending_tools.pop(0)].update(out=out, dur=dur)
        self._dirty.set()

    def toggle_tools(self):
        self.expand_tools = not self.expand_tools
        self._dirty.set()

    def stream_piece(self, text: str, color: str, key: str):
        """Append to the block tagged `key` (think/answer, created on first
        piece)."""
        with self._lock:
            idx = self._stream_idx.get(key)
            if idx is None or idx >= len(self.entries):
                kind = key if key in ("think", "answer") else "note"
                self.entries.append({"kind": kind, "text": "", "color": color})
                idx = len(self.entries) - 1
                self._stream_idx[key] = idx
            self.entries[idx]["text"] += text
        self._dirty.set()

    def finish_stream(self):
        self._stream_idx = {}
        self._dirty.set()

    def _show_paste_preview(self, text: str) -> bool:
        """Show pasted text as a preview in the pane with line numbers.
        Returns True to consume the paste (preview shown), False to insert normally."""
        self._paste_preview = text
        self._paste_lines = text.count("\n") + (1 if text and not text.endswith("\n") else 0)
        self._dirty.set()
        return True  # consumed - preview shown, will insert on Enter via on_enter

    def _clear_paste_preview(self):
        self._paste_preview = None
        self._paste_lines = 0
        self._dirty.set()

    def _insert_paste_preview(self, buf: str, cur: int) -> tuple[str, int]:
        """Insert the pending paste preview at cursor position."""
        if self._paste_preview is None:
            return buf, cur
        paste_text = self._paste_preview
        self._clear_paste_preview()
        new_buf = buf[:cur] + paste_text + buf[cur:]
        new_cur = cur + len(paste_text)
        return new_buf, new_cur

    def _redraw_input(self, prompt: str, buf: str, cur: int):
        """Paint the input row with the live buffer; horizontal scroll when
        the line is longer than the row (nowrap clips, it never wraps)."""
        self._input_snapshot = (prompt, buf, cur)
        avail = self.cols - vis_len(prompt) - 1
        start = max(0, cur - avail)
        shown = buf[start: start + max(1, avail)]
        sys.stdout.write(_at(self.input_row) + prompt + shown + "\033[K"
                         + _at(self.input_row, vis_len(prompt) + (cur - start) + 1))
        sys.stdout.flush()

    def input_line(self, prompt: str, history: list | None = None,
                   completer=None, on_options=None, on_expand=None,
                   on_interrupt=None, on_approval=None, poll=0.25) -> str:
        """Bottom-row prompt with line editing: arrows, history (UP/DOWN),
        tab completion. The wheel keeps spinning above it.

        `poll` (seconds) wakes the loop when idle so `on_approval` can open the
        permission card; None restores the old block-forever behaviour.
        """
        def on_paste(text: str) -> bool:
            # show paste preview in the pane, wait for Enter/Esc
            return self._show_paste_preview(text)

        def on_enter(buf: str, cur: int) -> bool:
            # if there's a pending paste preview, insert it and consume Enter
            if self._paste_preview is not None:
                new_buf, new_cur = self._insert_paste_preview(buf, cur)
                # update the line editor's state directly
                editor.state.buf = new_buf
                editor.state.cur = new_cur
                self._redraw_input(prompt, new_buf, new_cur)
                return True  # consumed Enter, don't submit yet
            return False  # normal submit

        def on_escape() -> bool:
            # cancel paste preview if active
            if self._paste_preview is not None:
                self._clear_paste_preview()
                return True  # consumed
            return False  # ignore

        editor = LineEditor(self._redraw_input, history=history,
                            completer=completer, on_options=on_options,
                            on_scroll=self.scroll_by,
                            on_follow=self.scroll_follow,
                            on_expand=on_expand,
                            on_interrupt=on_interrupt,
                            on_approval=on_approval,
                            on_paste=on_paste, on_enter=on_enter,
                            on_escape=on_escape, poll=poll)
        sys.stdout.write(SHOW_CURSOR + CURSOR_BLINK)
        sys.stdout.flush()
        try:
            line = editor.read(prompt)
        finally:
            sys.stdout.write(HIDE_CURSOR)
            sys.stdout.flush()
        # repaint every region at absolute positions — layout self-heals
        self._paint_wheel()
        self._paint_pane()
        return line

    def scroll_by(self, step: int):
        """Pane scrollback: +step = newer, -step = older. Reaching the tail
        (offset 0) re-enables live follow."""
        total = len(self._wrapped())
        max_off = max(0, total - self.pane_h)
        self.scroll_off = max(0, min(self.scroll_off - step, max_off))
        self._last_total = total
        self._dirty.set()

    def scroll_follow(self):
        self.scroll_off = 0
        self._dirty.set()

    def kick(self):
        self._dirty.set()

    # ---- tool-call approval (the interactive permission card) ----

    def request_approval(self, tool_name: str, args: dict) -> str:
        """Worker thread: ask the human and block until they answer.

        Returns "session", "always" or "deny". The input thread picks the
        request up in approval_tick() and opens the card.
        """
        done = threading.Event()
        req = {"tool": tool_name, "args": args, "done": done, "result": "deny"}
        self.approval_q.put(req)
        done.wait()
        return req["result"]

    def approval_tick(self) -> bool:
        """Input thread: if a tool call is waiting, open the card and wait.

        Called from the line editor's poll, so the same thread that owns stdin
        reads the answer — no second reader, no race with the prompt.
        """
        try:
            req = self.approval_q.get_nowait()
        except queue.Empty:
            return False
        try:
            choice = ApprovalDialog(self, req["tool"], req["args"]).run()
        except BaseException:
            # The tty keeps ISIG on, so ^C can arrive as SIGINT mid-paint and
            # unwind the card. Whatever happens, the worker is blocked on this
            # request and must always be answered.
            choice = "deny"
        req["result"] = choice or "deny"
        req["done"].set()
        return True

    def _settle_approvals(self, choice: str = "deny"):
        """Answer everything still waiting (shutdown) so no worker hangs."""
        while True:
            try:
                req = self.approval_q.get_nowait()
            except queue.Empty:
                return
            req["result"] = choice
            req["done"].set()

    def pick(self, title: str, items: list[dict], footer: str = "",
             refresh=None):
        """Open the modal list over the pane and block until Enter/Esc.

        Returns the chosen value, or None when cancelled or when there is
        nothing to choose (a non-tty run keeps the old printed list). The pane
        is repainted on the way out, because the picker painted over it.
        """
        if not items or not sys.stdin.isatty():
            return None
        picker = Picker(self, title, items, footer=footer, refresh=refresh)
        self.modal = True
        try:
            return picker.run()
        finally:
            self.modal = False
            self._last_total = None         # re-anchor the pane at the tail
            self._dirty.set()
            self._paint_pane()


class Turns:
    """Runs agent turns off the input thread, so the prompt stays live while the
    model works. Messages typed in the meantime are queued and run in order.

    `submit` returns the message's position in line (1 = starts immediately),
    counted explicitly rather than from qsize(), which races with the worker.
    """

    def __init__(self, run, on_change=None):
        self._run = run
        self._on_change = on_change or (lambda n: None)
        self._q = queue.Queue()
        self._thread = None
        self._lock = threading.Lock()
        self._queued = 0                 # submitted but not yet started

    def busy(self) -> bool:
        t = self._thread
        return t is not None and t.is_alive()

    def pending(self) -> int:
        with self._lock:
            return self._queued

    def submit(self, text: str) -> int:
        with self._lock:
            self._queued += 1
            pos = self._queued
            self._q.put(text)
            start = not self.busy()
            if start:
                self._thread = threading.Thread(target=self._worker, daemon=True)
                self._thread.start()
        self._on_change(self.pending())
        return pos

    def clear(self) -> int:
        n = 0
        while True:
            try:
                self._q.get_nowait()
                n += 1
            except queue.Empty:
                break
        with self._lock:
            self._queued = max(0, self._queued - n)
        self._on_change(self.pending())
        return n

    def _worker(self):
        while True:
            try:
                text = self._q.get_nowait()
            except queue.Empty:
                self._on_change(self.pending())
                return
            with self._lock:
                self._queued = max(0, self._queued - 1)
            self._on_change(self.pending())
            try:
                self._run(text)
            except Exception:                 # never kill the worker loop
                # print() here would corrupt the absolutely-addressed screen;
                # run_turn already reports the failure into the pane
                pass


def cli():
    agent = Mahoraga(yolo="--yolo" in sys.argv)
    screen = Screen()
    screen.mouse = bool(agent.cfg.get("mouse", False))   # /mouse pref persists
    screen.enter()
    try:
        import signal
        if hasattr(signal, "SIGWINCH"):
            signal.signal(signal.SIGWINCH,
                          lambda *_: screen.resize_pending.set())
    except (ValueError, OSError):
        pass

    screen.say(f"{GOLD}{BOLD}MAHORAGA{R0} — the adaptive agent · local · minimal · extensible")
    screen.say(f"{DIM}/help for commands · /quit to exit{R0}")
    screen.say("")

    # dangerous-command prompts land on the bottom row; status says so
    approval.before_prompt = lambda: setattr(screen, "status", "waiting for you…")
    def _post_prompt():
        screen.status = "working…"
        screen.kick()
    approval.after_prompt = _post_prompt
    # The card needs the input thread's key loop, which only exists on a tty;
    # a pipe falls back to approval's plain stdin prompt.
    if sys.stdin.isatty():
        approval.ui_ask = screen.request_approval

    # Prefill the local model's system+tools prefix in the background so the
    # first real turn does not pay a 10–30s prefill (llama.cpp caches the KV).
    def _warm_local():
        try:
            if agent.cfg.get("warmup", False) and agent._compact_tools_for(agent.provider):
                agent.warmup()
        except Exception:
            pass

    def _warm_async():
        threading.Thread(target=_warm_local, daemon=True).start()

    _warm_async()

    # ---- input history (persisted) + tab completion ----
    import pathlib
    hist_path = pathlib.Path.home() / ".mahoraga" / "history"
    try:
        history = [l for l in hist_path.read_text().splitlines() if l.strip()][-500:]
    except OSError:
        history = []

    model_cache = {"t": 0.0, "list": []}

    def arg_pool(cmd: str) -> list[str]:
        """Candidate words for a command's first argument. Never touches the
        network — completion runs on the input thread and must not freeze it."""
        static = STATIC_ARG_POOL.get(cmd)
        if static:
            return list(static)
        if cmd == "/provider":
            return ["add", "rm"] + agent.provider_names()
        if cmd == "/model":
            if time.time() - model_cache["t"] > 30:
                model_cache["list"] = agent.model_names_cached()
                model_cache["t"] = time.time()
            return model_cache["list"]
        if cmd == "/allow rm":
            from ..policy import permissions as _perm
            return [str(i) for i in range(1, len(_perm.list_allow()) + 1)]
        if cmd == "/skill":
            return agent.skills.names()
        return []

    def completer(buf, cur):
        """Tab completion. Wrapped so a bad command can never break the editor."""
        try:
            return complete_line(buf, cur, COMMAND_NAMES, arg_pool)
        except Exception:
            return None

    _shown = {"key": None}

    def on_options(matches):
        """Show the candidates in columns, once per distinct set."""
        key = tuple(matches)
        if _shown["key"] == key:
            return
        _shown["key"] = key
        cols = 6 if len(matches) > 8 else len(matches)
        width = max(len(m) for m in matches) + 2
        for i in range(0, len(matches), cols):
            row = "".join(f"{m:<{width}}" for m in matches[i:i + cols]).rstrip()
            screen.say(f"  {DIM}{row}{R0}")
        screen.kick()

    # ---- status bar contents: cwd (branch) + (provider) model ----
    import subprocess as _sp, time as _t
    _branch_cache = {"t": 0.0, "cwd": "", "name": ""}

    def _git_branch(cwd):
        if _t.time() - _branch_cache["t"] > 3 or _branch_cache["cwd"] != cwd:
            _branch_cache.update(t=_t.time(), cwd=cwd)
            try:
                r = _sp.run(["git", "rev-parse", "--abbrev-ref", "HEAD"],
                            cwd=cwd, capture_output=True, text=True, timeout=1)
                _branch_cache["name"] = r.stdout.strip() if r.returncode == 0 else ""
            except Exception:
                _branch_cache["name"] = ""
        return _branch_cache["name"]

    def refresh_statusbar():
        from ..plugins import shell_cwd
        cwd = shell_cwd()
        short = cwd.replace(str(pathlib.Path.home()), "~", 1)
        branch = _git_branch(cwd)
        screen.status_left_extra = f"{short} ({branch})" if branch else short
        extra = "" if agent.cfg.get("reasoning", True) else " · no-think"
        screen.status_right_extra = f"({agent.active_name()}) {agent.current_model()}{extra}"
        # Surface reply drafts the gateway has prepared but NOT sent, so the user
        # sees them (and can approve) without having to ask.
        drafts_n = 0
        try:
            from ..gateway import email_drafts, email_state
            if email_state.is_enabled():
                drafts_n = email_drafts.count()
        except Exception:
            drafts_n = 0
        if drafts_n:
            label = "draft" if drafts_n == 1 else "drafts"
            screen.status_right_extra += f" · ✉ {drafts_n} {label} not sent"
        screen._max_context = agent.context_window

    def on_tool(name, args):
        if name in ("shell", "bash", "run_command"):
            head = str(args.get("command", ""))
            meta = f"timeout {args.get('timeout', 60)}s"
        else:
            head = f"{name} " + json.dumps(args, ensure_ascii=False)[:70]
            meta = ""
        screen.status = f"{name}…"
        screen.tool_call(head, meta)
        screen.kick()

    def on_result(name, args, result, dur):
        screen.tool_result(result, dur)
        screen.kick()

    def run_turn(text):
        import time as _time
        screen.user_msg(text)
        screen.status = "thinking…"
        screen.finish_stream()
        screen.set_busy(True)          # shrinks the wheel, gives the rows to the pane
        screen._turn_start = _time.time()
        screen._tok_received = 0
        screen._model_live = True
        screen._context_tokens = agent.ctx.estimate_tokens()
        screen.kick()

        def on_thinking():
            # every model iteration is a fresh block: the second round's
            # reasoning must not append to the first round's reasoning
            screen.finish_stream()

        def on_delta(piece):
            screen.status = "speaking…"
            screen.stream_piece(piece, "", "answer")
            screen._tok_received += len(piece) // 3  # rough token estimate
            elapsed = _time.time() - screen._turn_start
            if elapsed > 0:
                screen._last_tok_per_sec = screen._tok_received / elapsed

        def on_reason(piece):
            screen.status = "thinking…"
            screen.stream_piece(piece, "", "think")

        def on_usage(usage):
            screen._last_usage = usage
            screen._context_tokens = agent.ctx.estimate_tokens()

        try:
            answer = agent.send(text, on_thinking=on_thinking,
                                on_delta=on_delta, on_reason=on_reason,
                                on_tool=on_tool, on_result=on_result,
                                on_usage=on_usage)
        except (KeyboardInterrupt, Cancelled):
            screen.set_busy(False)
            screen._model_live = False
            screen.status = "stopped"
            screen.finish_stream()
            screen.say(f"{DIM}⏹ stopped — kept whatever streamed so far{R0}")
            screen.say("")
            screen.kick()
            return
        except Exception as e:
            screen.set_busy(False)
            screen._model_live = False
            screen.status = "ready"
            screen.finish_stream()
            screen.say(f"{RED}✗ {e}{R0}")
            hint = error_hint(e)
            if hint:
                screen.say(f"{DIM}→ {hint}{R0}")
            screen.say("")
            screen.kick()
            return
        screen.set_busy(False)
        screen._model_live = False
        screen.status = "ready"
        screen.finish_stream()
        screen._context_tokens = agent.ctx.estimate_tokens()
        if not answer:
            screen.say(f"{GREEN}(no text){R0}")
        screen.say("")
        screen.kick()

    # turns run on a worker thread so you can keep typing (and queue) while
    # the model is working
    turns = Turns(run_turn, on_change=lambda n: setattr(screen, "queued", n))

    # ---- pickers (the lists come from the key, so they scroll) ----

    def _model_items() -> list[dict]:
        cur = agent.current_model()
        return [{"label": m, "value": m, "mark": m == cur}
                for m in agent.available_models()]

    def _list_models():
        """`/model` with no argument: scroll and pick, instead of typing a number."""
        if turns.busy():
            screen.say(f"{DIM}a reply is in flight — ^C or /stop, then /model{R0}")
            return
        pcfg = agent.active_cfg()
        keyed = bool(pcfg.get("api_key_env"))
        items = _model_items()
        cur = agent.current_model()

        if not sys.stdin.isatty():                 # pipes and tests: print it
            screen.say(f"{BOLD}current:{R0} {cur}  {DIM}({agent.active_name()}){R0}")
            for i, it in enumerate(items[:30], 1):
                mark = f"{GOLD}●{R0}" if it["mark"] else " "
                screen.say(f" {mark} {DIM}{i:>2}{R0}  {it['label']}")
            return

        if not keyed and not getattr(agent.provider, "reachable", lambda: True)():
            screen.say(f"{RED}can't reach {pcfg.get('base_url', '')}{R0} — "
                       f"is the model server running?")
            return

        def _refresh(note):
            if not keyed:
                note("re-reading the local server…")
                return _model_items()
            res = agent.verify_models(
                on_progress=lambda d, n: note(f"verifying {d}/{n} — one real call each…"))
            note(f"{len(res['working'])} of {len(res['advertised'])} answered")
            return _model_items()

        footer = ("↑↓ move · enter use · type to filter · esc cancel"
                  + (" · v verify (slow)" if keyed else ""))
        picked = screen.pick(f"models · {agent.active_name()}", items,
                             footer=footer,
                             refresh=_refresh if keyed else None)
        if picked:
            screen.say(f"{DIM}model -> {agent.set_model(picked)}{R0}")
            refresh_statusbar()
            _warm_async()

    def _provider_items() -> list[dict]:
        cur = agent.active_name()
        rows = []
        for n in agent.provider_names():
            pcfg = agent.cfg["providers"][n]
            env = pcfg.get("api_key_env") or ""
            bits = [pcfg.get("model", "") or "(no model)"]
            bits.append("local" if not env
                        else ("key ✓" if os.environ.get(env) else "no key"))
            if pcfg.get("models"):
                bits.append(f"{len(pcfg['models'])} models")
            rows.append({"label": n, "meta": " · ".join(bits),
                         "value": n, "mark": n == cur})
        return rows

    def _pick_provider():
        """`/provider` with no argument: scroll and switch."""
        if turns.busy():
            screen.say(f"{DIM}a reply is in flight — ^C or /stop, then /provider{R0}")
            return
        cur = agent.active_name()
        items = _provider_items()
        if not sys.stdin.isatty():
            for it in items:
                screen.say(f" {'●' if it['mark'] else ' '} {BOLD}{it['label']}{R0} "
                           f"· {DIM}{it['meta']}{R0}")
            return
        picked = screen.pick(f"providers · {cur}", items,
                             footer="↑↓ move · enter switch · esc cancel")
        if not picked or picked == cur:
            return
        try:
            name = agent.switch_provider(picked)
        except ValueError as e:
            screen.say(f"{RED}{e}{R0}")
            return
        screen.say(f"{DIM}provider -> {name} ({agent.current_model()}){R0}")
        refresh_statusbar()
        _warm_async()
        if not agent.provider_key_ok():
            screen.say(f"{RED}⚠ {agent.active_cfg().get('api_key_env')} not set — "
                       f"/key {name} <key>{R0}")

    def handle_interrupt() -> bool:
        """Ctrl+C. Streaming → stop the reply and keep what arrived.
        Idle → let the editor clear the line (returns False)."""
        if turns.busy():
            agent.cancel()
            screen.status = "stopping…"
            screen.kick()
            return True
        return False

    while True:
        refresh_statusbar()
        try:
            line = screen.input_line(f"{GOLD}❯ {R0}", history=history,
                                     completer=completer,
                                     on_options=on_options,
                                     on_expand=screen.toggle_tools,
                                     on_interrupt=handle_interrupt,
                                     on_approval=screen.approval_tick,
                                     poll=0.25).strip()
        except KeyboardInterrupt:
            # The tty keeps ISIG on, so ^C arrives as SIGINT here rather than as
            # a byte the editor can decode. Route it through the same handler:
            # streaming → stop the reply; idle → cancel the line.
            if handle_interrupt():
                continue
            screen.say(f"{DIM}^C{R0}")
            screen.kick()
            continue
        except EOFError:
            screen.leave()
            print("bye.")
            break
        if not line:
            continue
        # a pasted key must never land in ~/.mahoraga/history in plaintext
        if not line.startswith("/key "):
            history.append(line)
        try:
            hist_path.write_text("\n".join(history[-500:]) + "\n")
        except OSError:
            pass

        if line.startswith("/"):
            cmd = line.split()[0]
            arg = line.split(maxsplit=1)[1].strip() if len(line.split(maxsplit=1)) > 1 else ""
            if cmd in ("/quit", "/exit", "/q"):
                screen.leave()
                print("bye.")
                break
            elif cmd == "/help":
                screen.say(f"{BOLD}commands{R0}")
                for name, hint, desc in COMMAND_SPEC:
                    left = f"{name} {hint}".strip()
                    screen.say(f"  {left:<30}{desc}")
                screen.say(f"  {DIM}aliases: /exit, /q{R0}")
                screen.say(f"{DIM}type while it works — messages queue · ^C stops the reply · "
                           f"Ctrl+O expands tool output · PgUp/PgDn scrolls · "
                           f"yolo: python -m mahoraga --yolo{R0}")
                screen.say(f"{DIM}/model and /provider open a list: ↑↓ move, enter pick, "
                           f"type to filter, esc cancel{R0}")
                screen.say(f"{DIM}memory is always on: memory.md + user.md are injected "
                           f"every turn · /memory show|edit|export|import{R0}")
                screen.say(f"{DIM}skills: /skills list · /skills import <path|url> · "
                           f"/skill <name> loads one{R0}")
            elif cmd == "/new":
                agent.new_session()
                screen.say(f"{DIM}context cleared{R0}")
            elif cmd == "/provider":
                sub, _, rest = arg.partition(" ")
                sub = sub.strip().lower()
                if sub == "add":
                    bits = rest.split()
                    if len(bits) < 2:
                        screen.say(f"{DIM}usage: /provider add <name> <base_url> [model] [ENV_VAR]{R0}")
                        screen.say(f"{DIM}then /key <name> <key> — it stores the secret and proves a model{R0}")
                    else:
                        try:
                            entry = agent.add_provider(
                                bits[0], bits[1],
                                bits[2] if len(bits) > 2 else "",
                                bits[3] if len(bits) > 3 else "")
                        except ValueError as e:
                            screen.say(f"{RED}{e}{R0}")
                        else:
                            screen.say(f"{GREEN}✓{R0} {BOLD}{bits[0].lower()}{R0} written to "
                                       f"{DIM}{agent.cfg_path}{R0}")
                            screen.say(f"  {entry['base_url']} · model "
                                       f"{entry.get('model') or '(unset)'} · "
                                       f"key {entry['api_key_env']}")
                            screen.say(f"{DIM}next: /key {bits[0].lower()} <key>{R0}")
                elif sub == "rm":
                    try:
                        now = agent.remove_provider(rest.strip())
                    except ValueError as e:
                        screen.say(f"{RED}{e}{R0}")
                    else:
                        screen.say(f"{DIM}removed · active is now {now} (the key stays in "
                                   f"{agent.env_path.name}){R0}")
                        refresh_statusbar()
                elif arg:
                    try:
                        name = agent.switch_provider(arg)
                        screen.say(f"{DIM}provider -> {name} ({agent.current_model()}){R0}")
                        refresh_statusbar()
                        _warm_async()
                        if not agent.provider_key_ok():
                            screen.say(f"{RED}⚠ {agent.active_cfg().get('api_key_env')} not set in env{R0}")
                    except ValueError as e:
                        screen.say(f"{RED}{e}{R0}")
                else:
                    _pick_provider()
            elif cmd == "/key":
                prov, secret = parse_key_arg(arg)
                if not secret:
                    screen.say(f"{BOLD}paste a key{R0} {DIM}— /key <key>   ·   /key <provider> <key>{R0}")
                    screen.say(f"{DIM}it writes the provider into {agent.cfg_path} and the secret "
                               f"into {agent.env_path}{R0}")
                    screen.say(f"{DIM}then proves which model the key can actually call{R0}")
                    screen.say(f"{DIM}known: {', '.join(catalog.names())}{R0}")
                else:
                    def _probe_status(done, total):
                        screen.status = f"probing models {done}/{total}…"
                        screen.kick()
                    screen.status = "checking key…"
                    screen.kick()
                    try:
                        rep = agent.connect(secret, prov, on_progress=_probe_status)
                    except ValueError as e:
                        screen.say(f"{RED}✗ {e}{R0}")
                    else:
                        if rep["activated"]:
                            screen.say(f"{GREEN}✓{R0} {BOLD}{rep['provider']}{R0} "
                                       f"{DIM}{rep['base_url']}{R0}")
                            screen.say(f"  {rep['env']} = {rep['key']}  {DIM}→ "
                                       f"{agent.env_path} (mode 600){R0}")
                            screen.say(f"  {DIM}listed {len(rep['advertised'])} · proven "
                                       f"{len(rep['working'])}{R0} · using "
                                       f"{BOLD}{rep['model']}{R0}")
                            others = [m for m in rep['working'][1:6]]
                            if others:
                                screen.say(f"  {DIM}also proven: {', '.join(others)}{R0}")
                            dead = rep.get("dead") or []
                            if dead:
                                screen.say(f"  {DIM}dropped {len(dead)} dead model(s) the "
                                           f"service won't serve{R0}")
                            refresh_statusbar()
                        else:
                            screen.say(f"{GOLD}~{R0} {BOLD}{rep['provider']}{R0} "
                                       f"{DIM}saved but not switched{R0}")
                            screen.say(f"  {rep['detail']}")
                            screen.say(f"  {DIM}key is in {agent.env_path} · fix the model with "
                                       f"/provider add, or /model refresh to re-scan{R0}")
                    screen.status = "ready"
                    screen.kick()
            elif cmd == "/model":
                if arg in ("refresh", "verify") and agent.active_cfg().get("api_key_env"):
                    name = agent.active_name()

                    def _scan_status(done, total):
                        screen.status = f"verifying {done}/{total} models…"
                        screen.kick()
                    screen.status = "verifying models…"
                    screen.kick()
                    try:
                        res = agent.verify_models(on_progress=_scan_status)
                    except Exception as e:
                        screen.say(f"{RED}✗ {e}{R0}")
                    else:
                        screen.say(f"{DIM}{name}: {len(res['working'])} of "
                                   f"{len(res['advertised'])} advertised models answered "
                                   f"a real call{R0}")
                        if res.get("dead"):
                            screen.say(f"{DIM}dropped {len(res['dead'])} dead · model "
                                       f"{res['model']}{R0}")
                        if not res["working"]:
                            screen.say(f"{RED}nothing answered — the key may be wrong, "
                                       f"or the account has no models{R0}")
                    screen.status = "ready"
                    screen.kick()
                    arg = ""
                elif arg in ("refresh", "list"):
                    arg = ""
                if arg:
                    picked = agent.resolve_model(arg)
                    if not picked:
                        screen.say(f"{RED}no model #{arg}{R0} — /model lists them")
                    else:
                        screen.say(f"{DIM}model -> {agent.set_model(picked)}{R0}")
                        refresh_statusbar()
                        _warm_async()
                else:
                    _list_models()
            elif cmd == "/tools":
                if arg in ("off", "on"):
                    agent.tools_enabled = arg == "on"
                    screen.say(f"{DIM}tools {'enabled' if agent.tools_enabled else 'disabled'}{R0}")
                else:
                    for name in sorted(agent.registry.tools):
                        screen.say(f"  {CYAN}•{R0} {name}")
                    screen.say(f"{DIM}tools are {'on' if agent.tools_enabled else 'off'} — /tools off|on{R0}")
            elif cmd == "/cd":
                from ..plugins import set_shell_cwd, shell_cwd
                try:
                    screen.say(f"{DIM}shell cwd -> {set_shell_cwd(arg) if arg else shell_cwd()}{R0}")
                except (NotADirectoryError, FileNotFoundError):
                    screen.say(f"{RED}not a directory: {arg}{R0}")
            elif cmd == "/mouse":
                on = arg != "off"
                screen.set_mouse(on)
                agent.cfg["mouse"] = on
                agent._save_config()
                screen.say(f"{DIM}mouse {'on — wheel scrolls the pane, Shift+drag selects' if on else 'off — native select/copy works, PgUp/PgDn scroll'}{R0}")
            elif cmd == "/wheel":
                w = arg.lower().strip()
                if not w:
                    screen.say(f"{DIM}banner: {screen.wheel_label()}{R0}")
                    screen.say(f"{DIM}/wheel sticky  shrink on the first reply, stay small "
                               f"(back on restart){R0}")
                    screen.say(f"{DIM}/wheel auto    shrink only while a reply streams{R0}")
                    screen.say(f"{DIM}/wheel full    always the big banner{R0}")
                    screen.say(f"{DIM}/wheel 6       exactly that many rows (2-28){R0}")
                elif w in ("sticky", "auto", "full"):
                    screen.say(f"{DIM}banner: {screen.set_wheel(w)}{R0}")
                elif w.isdigit() and 2 <= int(w) <= 28:
                    screen.say(f"{DIM}banner: {screen.set_wheel(int(w))}{R0}")
                else:
                    screen.say(f"{RED}usage: /wheel sticky|auto|full|<2-28>{R0}")
                screen.kick()
            elif cmd == "/stop":
                dropped = turns.clear()
                was_running = turns.busy()
                if was_running:
                    agent.cancel()
                    screen.status = "stopping…"
                bits = []
                if was_running:
                    bits.append("stopping the reply in flight")
                bits.append(f"cleared {dropped} queued message(s)" if dropped else "queue was empty")
                screen.say(f"{DIM}{' · '.join(bits)}{R0}")
                screen.kick()
            elif cmd == "/reasoning":
                want = arg.lower()
                if want not in ("on", "off"):
                    state = "on" if agent.cfg.get("reasoning", True) else "off"
                    screen.say(f"{DIM}reasoning is {state} — /reasoning on|off{R0}")
                else:
                    on = want == "on"
                    agent.set_reasoning(on)
                    screen.say(f"{DIM}reasoning {want} — "
                               f"{'thinking is shown and requested' if on else 'thinking hidden and the model is asked to skip it'}{R0}")
                refresh_statusbar()
                screen.kick()
            elif cmd == "/pwd":
                from ..plugins import shell_cwd
                screen.say(f"{DIM}shell cwd: {shell_cwd()}{R0}")
            elif cmd == "/allow":
                from ..policy import permissions as _perm
                if not arg:
                    rules = _perm.list_allow()
                    if not rules:
                        screen.say(f"{DIM}allowlist is empty — /allow <regex> blesses a "
                                   f"command\n  file: {_perm.allow_path()}{R0}")
                    else:
                        screen.say(f"{BOLD}allowlist{R0} {DIM}{_perm.allow_path()}{R0}")
                        for i, r in enumerate(rules, 1):
                            screen.say(f"  {GOLD}{i}{R0}  {r}")
                        screen.say(f"{DIM}remove one: /allow rm <n>{R0}")
                elif arg.startswith("rm "):
                    which = arg[3:].strip()
                    ok = _perm.remove_allow(which)
                    screen.say(f"{DIM}{'removed: ' + which if ok else 'not found: ' + which}{R0}")
                else:
                    ok = _perm.add_allow(arg)
                    screen.say(f"{DIM}{'whitelisted: ' + arg if ok else 'already whitelisted or invalid regex'}{R0}")
            elif cmd == "/memory":
                from ..memory import sqlite as mem
                sub, _, rest = arg.partition(" ")
                sub = sub.strip().lower()
                if sub == "show":
                    screen.say(f"{BOLD}memory{R0} {DIM}{agent.memory.dir}{R0}")
                    for name, title in (("memory.md", "PERSISTENT MEMORY"),
                                        ("user.md", "USER PROFILE")):
                        body = agent.memory.read(name).strip()
                        screen.say(f"{CYAN}{name}{R0} {DIM}{title} · {len(body)} chars{R0}")
                        lines = (body or "(empty)").splitlines()
                        for line in lines[:15]:
                            screen.say(f"  {line[:100]}")
                        if len(lines) > 15:
                            screen.say(f"  {DIM}… {len(lines) - 15} more lines{R0}")
                    screen.say(f"{DIM}/memory view · dedupe · budget · edit <file> · export <path> · import <path>{R0}")
                elif sub in ("view", "browse", "v"):
                    data = agent.memory_lines()
                    items = []
                    for name, title in (("memory.md", "PERSISTENT MEMORY"),
                                        ("user.md", "USER PROFILE")):
                        lines = data.get(name) or []
                        items.append({"label": f"— {title} · {name} ({len(lines)}) —",
                                      "meta": "", "value": None, "mark": False})
                        if lines:
                            for ln in lines:
                                items.append({"label": ln, "meta": name,
                                              "value": None, "mark": False})
                        else:
                            items.append({"label": "(empty)", "meta": name,
                                          "value": None, "mark": False})
                    if len(items) <= 2:
                        screen.say(f"{DIM}memory is empty — /memory edit memory.md{R0}")
                    else:
                        screen.pick("memory viewer", items,
                                    footer="↑↓ scroll · type to filter · esc close")
                elif sub == "dedupe":
                    rep = agent.memory_dedupe()
                    removed = rep.get("memory.md", 0) + rep.get("user.md", 0)
                    if removed:
                        screen.say(f"{GREEN}✓{R0} removed {removed} duplicate line(s) "
                                   f"{DIM}(memory.md: {rep.get('memory.md', 0)}, "
                                   f"user.md: {rep.get('user.md', 0)}){R0}")
                    else:
                        screen.say(f"{DIM}no duplicates to remove{R0}")
                elif sub == "budget":
                    val = rest.strip().lower()
                    cur = agent.memory_budget()
                    if not val:
                        shown = ("off (no cap)" if (cur is None or cur <= 0)
                                 else f"{cur} chars/file")
                        screen.say(f"{BOLD}memory budget{R0}: {shown}  "
                                   f"{DIM}/memory budget <n|off>{R0}")
                    elif val in ("off", "none", "unlimited", "0"):
                        agent.set_memory_budget(0)
                        screen.say(f"{GREEN}✓{R0} memory budget {BOLD}off{R0} — full memory injected")
                    elif val.isdigit():
                        agent.set_memory_budget(int(val))
                        screen.say(f"{GREEN}✓{R0} memory budget: {int(val)} chars/file")
                    else:
                        screen.say(f"{DIM}usage: /memory budget <n|off>{R0}")
                elif sub == "edit":
                    which = rest.strip() or "memory.md"
                    try:
                        path = agent.memory.path(which)
                    except ValueError as e:
                        screen.say(f"{RED}{e}{R0}")
                    else:
                        screen.leave()
                        try:
                            import subprocess as _sp
                            _sp.run([os.environ.get("EDITOR", "vi"), str(path)])
                        finally:
                            screen.enter()
                        agent.refresh_system()
                        screen.say(f"{DIM}edited {path}{R0}")
                elif sub == "export":
                    if not rest.strip():
                        screen.say(f"{DIM}usage: /memory export <path>{R0}")
                    else:
                        try:
                            p = agent.memory_export(rest.strip())
                        except OSError as e:
                            screen.say(f"{RED}✗ {e}{R0}")
                        else:
                            screen.say(f"{GREEN}✓{R0} exported to {DIM}{p}{R0}")
                elif sub == "import":
                    if not rest.strip():
                        screen.say(f"{DIM}usage: /memory import <path>{R0}")
                    else:
                        try:
                            rep = agent.memory_import(rest.strip())
                        except Exception as e:
                            screen.say(f"{RED}✗ {e}{R0}")
                        else:
                            wrote = ", ".join(rep["written"]) or "nothing"
                            screen.say(f"{GREEN}✓{R0} imported {wrote} {DIM}← {rep['source']}{R0}")
                else:
                    for role, content in mem.load_recent(10):
                        tag = f"{GOLD}you{R0}" if role == "user" else f"{CYAN}mahoraga{R0}"
                        screen.say(f"{tag}: {content[:90]}")
                    screen.say(f"{DIM}/memory show · view · dedupe · budget · edit · export · import{R0}")
            elif cmd == "/backup":
                from .. import migrate
                sub, _, rest = arg.partition(" ")
                sub = sub.strip().lower()
                toks = rest.split()
                include_secrets = any(t.lower() == "secrets" for t in toks)
                words = [t for t in toks if t.lower() != "secrets"]
                data_dir = str(agent.cfg_path.parent)
                if sub == "export":
                    dest = words[0] if words else None
                    try:
                        rep = migrate.export_bundle(dest, data_dir, include_secrets)
                    except Exception as e:
                        screen.say(f"{RED}✗ {e}{R0}")
                    else:
                        screen.say(f"{GOLD}⚠ {migrate.WARNING}{R0}")
                        screen.say(f"{GREEN}✓{R0} backup written to {DIM}{rep['path']}{R0}")
                        screen.say(f"{DIM}files: {', '.join(rep['files'])}{R0}")
                        if not include_secrets:
                            screen.say(f"{DIM}no .env included — re-add keys on the new "
                                       f"machine, or add 'secrets' to include them{R0}")
                elif sub == "import":
                    if not words:
                        screen.say(f"{DIM}usage: /backup import <path.zip> [secrets]{R0}")
                    else:
                        src = words[0]
                        items = [{"label": "Cancel", "value": "no", "mark": True},
                                 {"label": "Import and overwrite", "value": "yes", "mark": False}]
                        picked = screen.pick(
                            "confirm import — overwrites config/memory", items,
                            footer="↑↓ choose · enter · esc cancel")
                        if picked != "yes":
                            screen.say(f"{DIM}import cancelled{R0}")
                        else:
                            screen.say(f"{GOLD}⚠ {migrate.WARNING}{R0}")
                            try:
                                rep = migrate.import_bundle(src, data_dir, include_secrets)
                            except Exception as e:
                                screen.say(f"{RED}✗ {e}{R0}")
                            else:
                                agent.refresh_system()
                                screen.say(f"{GREEN}✓{R0} imported: "
                                           f"{', '.join(rep['written']) or 'nothing'}")
                                if rep["skipped_secrets"]:
                                    screen.say(f"{DIM}skipped .env — add 'secrets' to restore keys{R0}")
                                if rep["safety_dir"]:
                                    screen.say(f"{DIM}previous files saved to {rep['safety_dir']}{R0}")
                                screen.say(f"{DIM}restart Mahoraga to apply config/provider changes{R0}")
                else:
                    screen.say(f"{DIM}usage: /backup export [path] [secrets] · "
                               f"/backup import <path.zip> [secrets]{R0}")
            elif cmd == "/skills":
                sub, _, rest = arg.partition(" ")
                sub = sub.strip().lower()
                items = agent.skills_list()
                if sub == "show":
                    try:
                        text = agent.skills_show(rest.strip())
                    except ValueError as e:
                        screen.say(f"{RED}{e}{R0}")
                    else:
                        screen.say(f"{BOLD}skill{R0}")
                        for line in text.splitlines():
                            screen.say(line)
                elif sub == "import":
                    src = rest.strip()
                    if not src:
                        screen.say(f"{DIM}usage: /skills import <path-or-url>{R0}")
                    else:
                        try:
                            rep = agent.skills_install(src)
                        except Exception as e:
                            screen.say(f"{RED}✗ {e}{R0}")
                        else:
                            screen.say(f"{GREEN}✓{R0} installed {BOLD}{rep['name']}{R0} "
                                       f"{DIM}→ {rep['path']}{R0}")
                elif sub == "rm":
                    name = rest.strip()
                    ok = agent.skills_remove(name)
                    screen.say(f"{DIM}{'removed: ' + name if ok else 'no such skill: ' + name}"
                               f"{R0}")
                else:
                    if not items:
                        screen.say(f"{DIM}no skills — /skills import <path-or-url>{R0}")
                    else:
                        screen.say(f"{BOLD}skills{R0} {DIM}{len(items)} installed{R0}")
                        for s in items:
                            tag = f"{DIM}[bundled]{R0}" if s["bundled"] else ""
                            screen.say(f"  {CYAN}•{R0} {s['name']} "
                                       f"{DIM}{s['description'][:70]}{R0} {tag}")
                        screen.say(f"{DIM}/skill <name> loads one · /skills show <name> prints it{R0}")
            elif cmd == "/skill":
                name = arg.strip()
                if not name:
                    screen.say(f"{DIM}usage: /skill <name> — /skills lists them{R0}")
                else:
                    try:
                        agent.skill_load(name)
                    except ValueError as e:
                        screen.say(f"{RED}{e}{R0}")
                    else:
                        screen.say(f"{GREEN}✓{R0} loaded {BOLD}{name}{R0} "
                                   f"{DIM}into this session{R0}")
            elif cmd == "/clear":
                from ..memory import sqlite as mem
                mem.clear_messages()
                screen.say(f"{DIM}memory wiped{R0}")
            else:
                screen.say(f"{DIM}unknown command: {cmd}{R0}")
            screen.kick()
            continue

        if turns.busy():
            n = turns.submit(line)
            screen.say(f"{DIM}↳ queued #{n} — starts when the current reply finishes{R0}")
            screen.kick()
        else:
            turns.submit(line)


if __name__ == "__main__":
    cli()
