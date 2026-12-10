# Mahoraga — the adaptive agent

A minimal, local, extensible AI agent in **pure Python**. Zero dependencies.

```
You type → the model thinks → it calls a tool → policy checks it → the result goes
back → it thinks again → until it has an answer.
```

That's the whole design. The core loop is ~50 lines; everything else is the parts that make that loop pleasant and safe to leave running on your machine.

---

## Why this one

- **No dependencies.** Standard library only. No pip, no venv, no framework drift. Python 3.10+ and a real terminal.
- **Local-first.** Any OpenAI-compatible endpoint — llama.cpp, Ollama, vLLM, LM Studio, or a cloud API if you insist.
- **The policy is readable.** Three tiers, one file, ~200 lines. You can audit the thing that decides whether `rm -rf` runs, instead of trusting a framework's abstraction.

---

## Features

### Interaction
- **Full-screen TUI** with three live regions: a turning dharma-wheel spinner, a scrollable transcript, a prompt, and a status bar.
- **Streaming output** — thinking and answer both stream token by token, and you can tell them apart (dim italic vs plain).
- **Tool cards** — every call renders as a block: the command, its output, and how long it took. Long output is truncated with a marker; `Ctrl+O` expands it.
- **Queue messages while it works** — the prompt never locks. Type while the model is replying and your message is queued (`↳ queued #1`), runs next, in order. The status bar shows `+N queued`.
- **Live status bar · dynamic context** — token rate, elapsed time, and `ctx:<used>/<max>`, where `<max>` is the **active model's** real context window, not one global number. It's detected from the endpoint (OpenRouter `context_length`, llama.cpp `/props`, Ollama `/api/show`) and re-checked on every provider/model switch; pin it per model in config when a provider doesn't expose it.
- **Markdown that respects a terminal** — headings cleaned, tables rendered as real box-drawing tables instead of raw pipes.
- **Scrollback** — `PgUp`/`PgDn` through history. The view holds its place when new text arrives and
  survives a resize; reaching the bottom re-enables live follow.
- **Stop a reply** — `Ctrl+C` mid-stream ends generation and keeps whatever arrived. `/stop` does the
  same and clears the queue.
- **Reasoning on/off** — `/reasoning off` hides the thinking block and asks the backend to skip it;
  the setting persists in `config.json`.
- **The wheel yields to the transcript** — on the first reply the banner collapses from 22 rows to
  4 and *stays* small, because after that the transcript is what you're reading. It comes back when
  you restart. Prefer the old behaviour, or a specific size? `/wheel auto`, `/wheel full`,
  `/wheel 8`.
- **Copy/paste friendly** — `/mouse off` restores native terminal selection; `/mouse on` gives the wheel-scroll behaviour back.
- **Persistent history + tab completion** — arrow through 500 previous prompts; `Tab` completes commands, provider names, model numbers and allowlist indices.
- **Resize-safe** — every region recomputes on `SIGWINCH` instead of smearing.

### The agent loop
- Multi-turn tool calling until the model produces a final answer.
- **Budget caps** on turns, tokens and wall-clock time, so a confused model can't loop forever.
- **Streaming SSE parsing** with tool-call reassembly (fragments stitched back into valid arguments).
- **Ctrl+C** clears the line without killing the session; an interrupted turn keeps whatever already streamed.

### Policy & safety
- **Three tiers:** `SAFE` (runs), `ASK` (prompt), `BLOCK` (refused, not whitelistable).
- **Per-command classification** for shell — `rm -r`, `sudo`, `chmod -R`, `killall`, `systemctl`, `shred`, writes to `/etc/` ask; `mkfs`, `dd if=`, `shutdown`, fork bombs are refused outright.
- **Allowlist file** (`~/.mahoraga/allow`, regex per line) consulted *before* the ASK tier, so blessed commands never nag again. Editable live.
- **Interactive permission card** — when a tool call is sharp, a card opens over the pane: `↑`/`↓` + `enter`, or `y` (allow this for this session) / `a` (whitelist forever) / `n` (deny), or `1`/`2`/`3`.
- **Append-only audit log** (`~/.mahoraga/audit.jsonl`) — every call, allowed or denied, with args and outcome.
- **`--yolo`** skips ASK prompts. It does **not** skip BLOCK: disk-destruction commands are still refused.

### Tools (24 built in)
- Shell: `shell`, `bash`, `run_command` (persistent session — `cd` sticks), `process_manage` (background jobs)
- Files: `read_file`, `write_file`, `edit_file`, `list_dir`, `search_files`
- Web: `http_get`, `web_search`, `web_extract`
- Email: `email_list`, `email_read`, `email_search`, `email_reply`, `email_draft`, `email_send`, `email_cancel`, `email_set_signature` (IMAP/SMTP, same creds as the gateway)
- Memory: `remember`, `forget`, `recall`, `memory_read`, `session_search`
- Skills: `list_skills`, `load_skill`
- Notes: `get_notes`, `set_notes`
- Utility: `todo_list`, `clarify`, `estimate_tokens`

### Providers & models
- Any `/v1/chat/completions` endpoint: llama.cpp server, Ollama, vLLM, LM Studio, OpenRouter, OpenAI, DeepSeek.
- **llama.cpp router discovery** — walks `/v1/models`, `/models`, `?reload=1`, and every payload shape, so a multi-model router shows its whole menu.
- **`/model` and `/provider` are scrolling pickers** — the lists come from your key, so they can be long: arrows/wheel move, enter picks, typing filters, `v` re-verifies every model with a real call. Numbers still work.
- **`/provider`** to switch endpoints mid-session; keys come from env vars named in the config, never from argv.
- **`/key <paste>`** — paste an API key and it writes the provider block into `config.json`, the secret into `.env` (mode 600), then **proves which model the key can really call** with a one-token completion before switching. No hand-editing JSON, and no 404s from a model the account was never granted.

### Memory
- **Always-on memory files** — `~/.mahoraga/memory.md` (cross-session facts) and
  `~/.mahoraga/user.md` (who you are, how you work) are injected into the system
  prompt on **every** turn. Plain text, editable by hand, diffable.
- **A per-file budget** (default 2,000 chars) keeps a long memory from crowding out
  the conversation; the block is truncated with a marker rather than dropped.
  Set `memory_budget` in `config.json` (or `/memory budget <n|off>`) — a positive
  value caps it, `0`/`off` injects the whole file (no cap), so you tune how much
  context your local or cloud model spends.
- **Import / export** — `/memory export <path>` writes one JSON bundle (or a
  directory of the two files); `/memory import <path>` reads it back. Move your
  memory between machines, or keep it in git.
- **Model-facing tools** — `remember` saves a durable fact (de-duplicated;
  `scope="user"` for identity/preferences, `memory` for project/context),
  `forget` removes one, `recall` searches both files, `memory_read` returns them
  whole.
- **It adapts immediately** — a memory change refreshes the live system prompt, so
  a fact you just told it applies **this** session, not next restart. A
  memory-discipline line in the prompt tells the model to save durable facts, apply
  them without re-asking, and `forget` the old one when corrected.
- **Inspect and tidy** — `/memory view` opens a scrollable, filterable viewer of
  both files; `/memory dedupe` collapses duplicate lines; `/memory show` prints
  them with per-file counts.
- **Conversation history** — every turn also lands in SQLite (`~/.mahoraga/memory.db`),
  last 30 replayed on launch. `/memory` shows recent turns, `/clear` wipes them.
  History is the log; the files are what the model *knows*.

### Backup & migration
- **One file moves your whole setup** — `python -m mahoraga.migrate export ~/mahoraga-backup.zip`
  bundles `config.json`, `memory.md`, `user.md`, and `signature.txt`. On the new
  machine: `python -m mahoraga.migrate import ~/mahoraga-backup.zip` restores them
  (and saves a safety copy of anything it overwrites).
- **In the TUI:** `/backup export [path] [secrets]` · `/backup import <zip> [secrets]`.
- **Secrets are opt-in.** Add `--with-secrets` (CLI) or the word `secrets` in the
  TUI to include `.env` (API keys, app passwords). Without it, you re-add keys on
  the new machine.
- **Handle it securely.** A bundle can contain sensitive data. It is written mode
  600 — keep it private and encrypted, at your own risk. Both commands print that
  warning before doing anything.

### Skills
- **Plain Markdown skills** — a skill is a folder with a `SKILL.md` (frontmatter
  `name` + `description`, then the instructions). No code, no dependencies.
- **Two sources** — `~/.mahoraga/skills/` (yours) and the bundled `mahoraga/skills/`.
  A user skill with the same name overrides the bundled one.
- **On-demand loading** — the list is injected into the prompt; the model calls
  `load_skill` when a description matches. `/skill <name>` drops one straight into
  the session.
- **Import your own** — `/skills import <path|url>` takes a folder, a single
  `SKILL.md`, or a URL. `/skills`, `/skills show <name>`, `/skills rm <name>`.
- A template lives at `examples/skills/skill-template/`.

### Extensibility
- Register a tool from a plain function — the JSON schema is derived from the signature.
- Three ways in: inline, inside `plugins/__init__.py`, or your own module layered on top.

### Email gateway
- **Answer your inbox as Mahoraga** — run one command, hand it a Gmail address and
  an App Password, and every new human email gets a reply **drafted in-thread** —
  never auto-sent. You approve it; the status bar shows `✉ N draft not sent`.
- **Two-line setup** — put `GMAIL_ADDRESS` + `GMAIL_APP_PASSWORD` in
  `~/.mahoraga/.env`, or just run `python -m mahoraga.gateway` and it prompts
  (hidden input), verifies the connection, and offers to save.
- **Stdlib only** — `imaplib` + `smtplib` + `email`. No OAuth dance, no extra deps.
- **Refuses to spam** — newsletters, `noreply@`, bounce notices and bulk mail
  (`List-Unsubscribe`, `Precedence: bulk`) are ignored; only real humans get replies.
- **Correct threading** — replies carry `In-Reply-To` / `References`, so they land
  in the same thread in Gmail, not as new messages.
- **Ask the agent to check / reply / send mail** — `email_list`, `email_read`,
  `email_search`, `email_pending`, `email_reply`, `email_draft`, `email_send` tools use the same
  credentials. Sending is **draft-first**: the agent composes, you review, you
  approve, it sends. Replies always thread into the original message (it refuses
  to start a new thread unless you explicitly ask for a new email), and it can
  attach files (a file or a folder). Your own signature is appended
  (`python -m mahoraga.gateway signature`); a stray "— Mahoraga" sign-off is
  stripped. Gated by a security switch: the tools only work while you've started
  the gateway.
- **Clean mail on any model** — every send path (agent draft/reply/send *and* the
  gateway's auto-reply) runs the body through one sanitizer: it unwraps pasted
  draft previews/code fences, drops echoed `Attachments: [...]` and `Subject:`
  lines, and **refuses to send** a body that is only agent chatter (tool names,
  draft ids, UIDs). Deterministic, so a 1B local model gets the same guarantee as
  a frontier one.
- **Latest mail on any model** — a mail question makes the runtime fetch the inbox
  itself and inject a fresh snapshot, so a small local model that ignores tool
  calls still sees the newest messages instead of guessing.
- **Secret-safe by construction** — `~/.ssh`, `~/.aws`, `.env` and key files are
  refused as attachments; the same guard covers file reads and shell commands.
  Attachments must live under `~/Desktop`, `~/Documents`, `~/Downloads`,
  `~/Pictures`, `~/Videos` or `~/Music` (override `MAHORAGA_ATTACHMENT_ROOTS`),
  and the approval card shows the full path, not just the basename.
- **Fetched content is untrusted data** — mail and `http_get` output are
  cleaned, fenced and flagged; mail turns run with `SAFE_MAIL_TOOLS`; after a
  page/email result a general turn loses shell/file/memory tools for the rest
  of that turn. A prompt injection cannot reach the shell, files, network or
  memory.
- Full guide → [docs/EMAIL_GATEWAY.md](docs/EMAIL_GATEWAY.md).

---

## Quick start

```bash
cp examples/config.example.json ~/.mahoraga/config.json
# point base_url at your model server, then:
python3 -m mahoraga
```

**Full setup, model wiring, config reference and troubleshooting → [INSTALL.md](INSTALL.md).**

---

## Commands

| Command | What it does |
|---|---|
| `/help` | everything below, in the app |
| `/model` | scrolling list of models — ↑↓ move, enter picks, type to filter, `v` re-verifies; `/model <n>` still works |
| `/provider` | scrolling list of providers (key state, model, model count) — enter switches; `add <name> <base_url> [model] [ENV_VAR]`, `rm <name>` |
| `/key` | `/key <api-key>` or `/key <provider> <api-key>` — writes the provider + stores the secret + proves a model |
| `/tools` | list tools; `/tools off\|on` disable them for a turn |
| `/allow` | list allowlist rules; `/allow <regex>` add; `/allow rm <n>` remove |
| `/stop` | stop the reply in flight and drop the queue |
| `/reasoning on\|off` | show/hide the model's thinking (persisted) |
| `/wheel` | banner size: `sticky` (default) · `auto` · `full` · a row count (2–28) |
| `/new` | fresh context, history kept |
| `/memory` | recent turns · `show` · `view` (scrollable viewer) · `dedupe` · `budget <n\|off>` · `edit [file]` · `export <path>` · `import <path>` |
| `/backup` | `export [path] [secrets]` · `import <zip> [secrets]` — move memory + config to another machine (sensitive) |
| `/clear` | wipe stored conversation history |
| `/skills` | list skills · `show <name>` · `import <path\|url>` · `rm <name>` |
| `/skill` | load a skill into this session |
| `/cd`, `/pwd` | move the persistent shell's working directory |
| `/mouse on\|off` | wheel-scroll mode vs native selection |
| `/quit` | exit |

**Keys:** `Enter` send · `↑`/`↓` history · `Tab` complete · `PgUp`/`PgDn` scroll ·
`Ctrl+O` expand tool output · `Ctrl+C` stop the reply (or clear an idle line) · `Ctrl+D` quit.
On the permission card: `↑`/`↓` move · `enter` confirm · `y`/`a`/`n` or `1`/`2`/`3` answer · `esc` deny.

---

## Policy in detail

| Tier | Examples | Behaviour |
|---|---|---|
| `SAFE` | `read_file`, `list_dir`, `search_files`, `http_get` | runs, audited |
| `ASK` | `rm -r`, `sudo`, `systemctl`, `killall`, `chmod -R`, writes to `/etc/` | opens the permission card — this session · whitelist · deny |
| `BLOCK` | `mkfs`, `dd if=`, `> /dev/sdX`, `shutdown`, `reboot`, fork bombs | refused; cannot be whitelisted |

Whitelisting, three ways:

```bash
/allow pkill -f firefox      # in the TUI — regex, one per line
/allow rm 2                  # remove rule 2
# or pick "Allow this to whitelist" on the card, or edit ~/.mahoraga/allow
# directly (applies live)
```

---

## Adding a tool

```python
def my_tool(query: str, limit: int = 10) -> str:
    """Search something custom."""
    return f"found {limit} results for {query}"

from mahoraga.tools.registry import Registry
from mahoraga.tools.schema import auto_schema

reg = Registry()
desc, schema = auto_schema(my_tool)
reg.register("my_tool", desc, schema, my_tool)
```

Or drop it inside `register_all()` in `mahoraga/plugins/__init__.py`, or in your own module and call it after `register_all(reg)`.

---

## Testing & hygiene

```bash
./run-tests.sh          # every test, one exit code
./run-tests.sh -q       # failures + summary only
./run-tests.sh memory   # only matching files
```

The suite is plain Python (no pytest) and runs each test inside a throwaway
`TMPDIR` that it deletes on exit — a run never leaves configs, `.env` files or
memory data behind in `/tmp`. If you run a test by hand, do the same: point
`TMPDIR` at a scratch dir and remove it when done.

House rules — clean temp files after every run, never put real credentials in temp
scripts or logs, and rotate (don't just delete) a leaked key — are spelled out at
the top of [docs/REGRESSIONS.md](docs/REGRESSIONS.md).

## Architecture

```
mahoraga/
├── core/
│   ├── loop.py          ← the agent loop (50 lines)
│   ├── runtime.py       ← provider + tools + memory wired together
│   ├── context.py       ← history, token estimation, truncation
│   ├── budget.py        ← turn/token/time caps
│   └── wheel.py         ← the spinner
├── llm/
│   ├── provider.py      ← interface
│   ├── openai_compat.py ← any /v1 endpoint + router discovery
│   ├── ollama.py        ← thin adapter
│   └── llama.py         ← thin adapter
├── tools/
│   ├── registry.py      ← register / describe / execute
│   ├── schema.py        ← JSON schema from signatures
│   └── executor.py      ← classify → approve → run → audit → cap
├── plugins/__init__.py  ← 20 built-in tools
├── policy/
│   ├── permissions.py   ← SAFE / ASK / BLOCK + allowlist
│   ├── approval.py      ← the human-in-the-loop prompt
│   └── audit.py         ← append-only JSONL
├── memory/
│   ├── sqlite.py         ← WAL, thread-local connections (history)
│   └── store.py          ← memory.md + user.md, prompt injection, import/export
├── skills/
│   └── manager.py        ← SKILL.md discovery, frontmatter, install/remove
├── gateway/
│   ├── email_gateway.py  ← IMAP poll + SMTP reply (stdlib only)
│   ├── email_tools.py    ← agent tools: email_list/read/search/send/reply
│   ├── email_state.py    ← security gate (enabled only while gateway runs)
│   └── __main__.py       ← `python -m mahoraga.gateway` (setup + run + status)
├── migrate.py            ← backup / restore memory + config (one zip)
└── agent/
    ├── cli.py           ← the TUI (ANSI, stdlib only)
    ├── lineedit.py      ← raw-mode line editor
    └── __main__.py      ← entry point
```

---

## Config

`~/.mahoraga/config.json`:

```json
{
  "active": "local",
  "providers": {
    "local": { "base_url": "http://127.0.0.1:8080/v1", "model": "qwen3-4b", "api_key_env": "" },
    "cloud": { "base_url": "https://api.deepseek.com", "model": "deepseek-chat",
               "api_key_env": "DEEPSEEK_API_KEY", "models": ["deepseek-chat", "deepseek-reasoner"] }
  },
  "temperature": 0.7,
  "max_tokens": 4096,
  "context_window": 8192
}
```

Files it keeps:

| Path | Contents |
|---|---|
| `~/.mahoraga/config.json` | providers, models, limits |
| `~/.mahoraga/memory.md` | always-on facts, injected every turn |
| `~/.mahoraga/user.md` | user profile, injected every turn |
| `~/.mahoraga/skills/` | your skills (`<name>/SKILL.md`) |
| `~/.mahoraga/memory.db` | conversation history (SQLite, WAL) |
| `~/.mahoraga/audit.jsonl` | every tool call and its outcome |
| `~/.mahoraga/allow` | regex whitelist |
| `~/.mahoraga/history` | prompt history for arrow-up |

---

## What it deliberately isn't

Honest limits, so you know what you're adopting:

- **No MCP client (yet).** Tools are Python functions registered in-process.
- **No image/vision input.** Text in, text out.
- **No multi-agent orchestration.** One loop, one session — the swarm experiments are separate projects.
- **No remote sandbox.** Tools run as you, on your machine. The policy layer is the guardrail, not a container.
- **Cancelling is best-effort at the socket.** `Ctrl+C` closes the stream and the worker stops within a
  chunk or two; a request the server has already buffered may still cost a few tokens.
- **POSIX-first.** Built and tested on Linux; Windows is untested.

---

## License

MIT — fork it, break it, make it yours.
