# Regressions ledger

Every bug that was found and fixed, with the test that stops it coming back.
Before changing the TUI, read this list — most of these were *one line* away from
reappearing, and each one looked like "the terminal is broken".

**Standing rule:** a change is not done until the existing tests still pass. Add a
test for anything new; if a fix has no test, it will regress.

**Adding a fix — three steps, in this order:**

1. **Pin the current behaviour first.** If the thing you're about to touch has no
   test, write one that passes *today*. Then change the code and watch it still pass.
2. **Fix, then add a row here** with the symptom in the user's words ("the output
   gets scrambled"), the real cause, and the guard.
3. **`./run-tests.sh`** — one command, one exit code. `tests/test_ledger.py` fails if
   a row names a test that doesn't exist.

**Good practices — read this before you run anything.** These are rules, not
suggestions; they exist because breaking them has already bitten us.

- **Clean up temp files after every test run.** `./run-tests.sh` already does it:
  it runs the suite inside a throwaway `TMPDIR` and deletes it on exit. If you run
  a test by hand, point `TMPDIR` at a scratch dir and `rm -rf` it when done. Never
  leave `maho-*`/`tmp*` dirs, `.env` files, configs, or memory data behind in
  `/tmp` — a leftover `.env` or config is a compromise vector.
- **Never put real credentials in temp scripts, ad-hoc files, or logs.** Read them
  from `.env` at runtime. If a secret lands in a file by accident, delete the file
  *and* rotate the credential.
- **Rotating beats deleting.** If a key was ever printed, pasted, or logged,
  deleting the copy does not un-leak it — revoke it at the provider and issue a new
  one. A backup (`/backup`, `python -m mahoraga.migrate`) can also contain keys:
  treat the zip as secret, mode 600, encrypted.
- **Don't leave the agent's own state exposed either.** `~/.hermes/.env`,
  `~/.mahoraga/.env`, and the session DB are legitimate holders; keep their
  permissions tight and rotate anything you suspect.

| # | Symptom | Cause | Fix | Guarded by |
|---|---|---|---|---|
| 1 | Wheel looked "pressed and compressed" | Art is parametric (`rx = w*0.285`, `ry = h*0.245`), so shape follows the w/h ratio; height was shrunk while width stayed fixed | Scale both axes from `_WHEEL_ASPECT`, and never render below the 21-row design height | `test_stream_order.py` (wheel modes) |
| 2 | Answer appeared **above** the command card it followed | `_stream_idx` was reset only at turn boundaries; after a tool call the next sentence appended to the previous answer block | `tool_call()` and `on_thinking()` clear `_stream_idx` | `test_stream_order.py` |
| 3 | Text painted over other rows — "scrambled output" | Command output was rendered raw; CSI/OSC escapes from `ls --color`, apt, nmap move the cursor inside an absolutely-addressed pane | `_clean()` strips every escape and control char before wrapping | `test_stream_order.py` (escape leak assertions) |
| 4 | View drifted while streaming, jumped on resize | `scroll_top` was an absolute row index into a list that grows and rewraps | `scroll_off` = rows back from the tail, incremented by the rows that arrive | `test_scroll.py` |
| 5 | Old band visible behind a plain row | Rows cleared to end-of-line (`EL`) instead of whole-line (`2K`) | every pane row starts with `CSI 2K` | `test_render.py` |
| 6 | `SQLite objects created in a thread can only be used in that same thread` | One module-global connection; turns moved to a worker thread | thread-local connections + WAL | manual (needs a threaded run) |
| 7 | Queue position reported wrong | `submit()` used `qsize()`, which the worker decrements instantly | explicit counter, and a test pinning "1 = next in line" | `test_queue.py` |
| 8 | `Ctrl+C` did nothing while a reply streamed | The tty keeps `ISIG` on, so `^C` arrives as **SIGINT**, not a `0x03` byte; the editor's INTERRUPT branch never runs | the `except KeyboardInterrupt` around `input_line()` routes to the same handler | `test_cancel.py` + pty run |
| 9 | Cancelling surfaced as an error | `resp.close()` from another thread makes the reader raise `AttributeError`, not `OSError` | catch `Exception`, then convert to `Cancelled` only if the flag is set | `test_cancel.py` |
| 10 | Wheel sprang back after every reply | `busy` was the only condition, so height returned to full the moment the turn ended | `_ever_busy` latch + `/wheel sticky|auto|full|<rows>` | `test_stream_order.py` |
| 11 | `/cd`, `/pwd`, `/mouse`, `/reasoning`, `/wheel` invisible to Tab | `COMMANDS` was a second, hand-maintained list that drifted from the dispatcher | one `COMMAND_SPEC` table feeds completion, `/help`, and a drift test | `test_commands.py` |
| 12 | Tab froze the prompt on `/model ` | completion called `available_models()`, which does a server round-trip on the input thread | `model_names_cached()` — config + current only; discovery stays on `/model refresh` | `test_commands.py` |
| 13 | A worker error printed over the UI | `print()` in `Turns._worker` writes into an absolutely-addressed screen | report into the pane; the worker only re-raises to `run_turn` | code review |
| 15 | Cursor parked **under the banner**, not on the prompt row | the slim wheel branch saved the cursor (`\033[s`) but never restored it, so each 80 ms repaint left it at row 4 and the later paints restored *to that* | restore at the end of the slim branch too | `test_cursor_position.py` |
| 14 | Cursor sat still (no blink) | Only shown/hidden (`?25h`/`?25l`); terminals keep whatever DECSCUSR they were last given | `CURSOR_BLINK` (`?12h`, `5 q`) at the prompt, `CURSOR_DEFAULT` on exit | `test_cursor.py` |
| 16 | Provider showed in `/provider`, the key was accepted, `/v1/models` listed 84 ids — and **every request answered 404** (`Function … not found for account`) | Nothing ever proved a model answered. `/models` lists models the account is *not granted* (404) and retired ones stay listed (410), so a hand-written `model:` looked fine and was dead | `/key <paste>` writes the provider block, stores the secret in `.env`, and **proves a model with a real one-token completion** before activating; `/model refresh` re-scans and keeps only ids that answered; a failing turn now prints what the code actually means | `test_keycmd.py` + `test_key_tui.py` |
| 17 | `/key <oc_sk_…>` answered "can't tell which service that key is for" | the catalog had no OpenCode entry, so a Zen/Go key had no provider to land in | added `opencode` to the catalog — exact `oc_sk_`, weak `sk-`, free-tier model presets, listing never trusted | `test_keycmd.py` |
| 18 | A Cloudflare-fronted provider (OpenCode) listed **0 models**, then every call failed | urllib's default User-Agent is on Cloudflare's block list — 403 `error code: 1010` — and the client sent no User-Agent of its own | send `User-Agent: mahoraga/1.0` on every request | `test_baseurl.py` |
| 19 | A table's content was trimmed — a "Summary" column read `Routes incoming requests to b…` and the rest of the answer never showed | `_render_table` capped every column at 30 chars and ellipsized anything longer; a table wider than the pane had its columns crushed to 6 chars and could still overflow it | cells wrap inside their column instead of being cut; the 30-char cap and the `max(20, width)` floor are gone, and the shrink loop fits the table to the pane | `test_markdown.py` |
| 20 | The permission prompt was dead — nothing echoed, arrows leaked as `^[[A`, and the pane repainted behind it | `print` + `input()` ran on the **worker** thread, but the tty is cbreak+noecho (so `input()` echoes nothing and hands back raw bytes) and the render thread owns the screen; it also offered only y/n, never "this session" vs "whitelist" | an interactive card (`agent/approve.py`) painted on the **input** thread: ↑↓ + enter, or `y`/`a`/`n`, or `1`/`2`/`3` — allow for this session, whitelist forever, or deny; the line editor polls for pending approvals and the worker blocks on an event; `--yolo` still skips it | `test_approval.py` + `test_approval_tui.py` |
|| 24 | Pane output leaked onto the prompt line — the model's heredoc turned up in the input box, and the screen looked scrambled while typing | A tool command is one string, and a heredoc is **several lines**. The card's head was stored as a single pane row, so `_paint_pane` wrote raw `\n`s: the terminal cursor walked down past the pane and kept writing, spilling the command's remaining lines onto the separator, the **input row** and the status bar. Nothing repaints the input row but the prompt, so the spill stayed put and overwrote what you were typing | the head is split into one row per physical line (and wrapped like the body); `one_line()` flattens any `\n`/`\r` defensively in the pane, the wheel label and the status bar; `vis_len` no longer counts control chars | `test_render.py` ||
|| 25 | **Pasting a multi-line curl block splits it into multiple submits and processes it automatically before hitting Enter** | Terminal never had bracketed paste mode enabled (`\x1b[?2004h`), and the decoder treated every raw `\r`/`\n` as ENTER — no way to distinguish typed newlines from pasted ones | Enable bracketed paste on enter (`BRACKETED_PASTE_ON`); decode `ESC [ 200 ~ ... ESC [ 201 ~` as a single `TEXT` action in `decode_key`; disable on leave (`BRACKETED_PASTE_OFF`) | `test_input.py` (bracketed paste + empty + incomplete) ||
|| 26 | **No live metrics in status bar** — context size, token rate, elapsed time, and whether the model is streaming were invisible | The status bar only showed cwd, provider/model, and a static state string; no telemetry was captured during a turn | Added `_turn_start`, `_tok_received`, `_last_tok_per_sec`, `_last_usage`, `_context_tokens`, `_model_live` to Screen; `on_delta` increments token count and computes tok/s; `on_usage` captures provider usage; `_paint_bottom` renders all four metrics with color | manual (visual check of status bar during a streaming reply) ||
|| 27 | **No context window display** — current/max context tokens not shown; model's configured context (e.g. llama.cpp `-c 131110`) was invisible | `Context` only tracked current estimate; `context_window` config existed but wasn't exposed to UI | Added `agent.context_window` property; `Screen._max_context` updated via `refresh_statusbar`; status bar shows `ctx:current/max` always | manual (visual check of status bar) ||
|| 28 | **No paste preview** — multi-line pastes went straight into the buffer with no confirmation, no line numbers, no way to cancel | Bracketed paste delivered content as one TEXT action; line editor inserted it directly | `decode_key` returns bracketed paste as single TEXT; `LineEditor.on_paste` callback shows preview in pane with line numbers (`1∙`, `2∙`…); `on_enter` inserts on Enter, `on_escape` cancels on Esc | `test_input.py` (bracketed paste) + manual (paste → preview → Enter/Esc) ||
| 22 | "Memory is session-only — I have to ask it to remember, and then the facts sit in a blob I can't read, edit, or move to another machine" | there was no always-on layer: `remember`/`recall` wrote a JSON list into a SQLite kv cell the model had to query, and nothing reached the prompt unless it asked | `memory.md` + `user.md` under `~/.mahoraga/` are injected into the system prompt every turn (per-file budget, truncated with a marker), plain text and hand-editable, with `/memory export\|import` moving both as one JSON bundle or a directory | `test_memory_store.py` |
| 23 | `/skills import ~/to-install` reported success but `/skill gamma` said "no skill" — the folder name, not the skill's own name, became the id | `install()` used the source folder/file name as the skill id instead of the `name:` frontmatter | the frontmatter `name` wins; a folder is copied then renamed to match it, and a single file is stored under its declared name | `test_skills.py` |
| 24 | A user skill could not shadow a bundled one — the bundled copy silently won | discovery read the user dir first and the bundled dir second, so the later (bundled) entry overwrote the user's | bundled is read first, user second, so the user's copy always wins; `remove()` only ever touches the user dir | `test_skills.py` |
| 29 | Email gateway hard-hung on the very first message — no reply, no error, just a frozen poll loop | `decode_header` was redefined at module scope and **called itself** (the local def shadowed the stdlib import), an infinite recursion on every header | the helper is `_decode_mime_header` and calls the stdlib under an alias (`_std_decode_header`), with defensive tuple unpacking | `test_email_gateway.py` |
| 30 | A listed sender with a bare-name entry (`boss`) never matched `boss@work.com`, so mail from an allowed human was dropped silently | `_sender_allowed` compared a bare allowed name only against the sender's full address | a bare name on *either* side matches the other's local part | `test_email_gateway.py` |
| 31 | Gateway swallowed the very first unread email as "backlog" and never answered it | `run()` drained `fetch_new()` before the poll loop, marking new mail seen before it could be answered | `run()` starts with `baseline()` (SEEN only), then polls UNSEEN — the first arrival is answered | `test_email_gateway.py` (mocked cycle) |
| 32 | Setup rejected a correct Gmail app password with `[AUTHENTICATIONFAILED] Invalid credentials` | Gmail *displays* app passwords as four groups (`abcd efgh ijkl mnop`); the spaces were sent verbatim to IMAP/SMTP, which reject them | `EmailConfig.login_password()` strips spaces from a 16-char Gmail value before every login; the setup prompt now retries 3× with guidance | `test_email_gateway.py` (space normalization) |
| 33 | Asked to "check the mails", the agent ran local system commands instead of reading the Gmail inbox | the gateway auto-replies in the background but the agent had no email tool, so it fell back to `shell`/`mail` | registered `email_list` / `email_read` / `email_search` / `email_send` (IMAP+SMTP, same creds as the gateway); descriptions steer the model off `shell` for email | `test_email_tools.py` |
| 34 | Agent could read mail but not send or reply | only read tools existed; no threaded reply | added `email_send` and `email_reply` (sets `In-Reply-To`/`References` so it lands in the same thread) | `test_email_tools.py` (reply threading) |
| 35 | Email tools worked whenever creds existed — even with no gateway running — so an agent could touch the mailbox with no explicit user opt-in | tools read creds directly; no capability gate | `email_state` gate: the agent's email tools refuse unless a gateway process is running (marker holds its PID; stale PIDs are cleaned up). `python -m mahoraga.gateway` enables on start, disables on exit; `status`/`disable` subcommands | `test_email_state.py` + `test_email_tools.py` (gate) |
| 36 | Test email went out signed "— Mahoraga", and it sent immediately with no review | tools sent in one shot and the model signed off as the agent | split into `email_draft` (compose, no send) → review → `email_send(draft_id)` behind the approval prompt; `_strip_self_signoff()` removes a stray "Mahoraga" line, and the user's own signature (`~/.mahoraga/signature.txt` / `EMAIL_SIGNATURE`, settable by chat via `email_set_signature`, CLI, or editing the file) is appended instead | `test_email_tools.py` (draft/approve/send + signature set/clear + strip) |
| 37 | TUI context display showed one global number (`context_window` from config) for every model — cloud and local alike | `context_window` returned a single config value with no per-model source | `context_window` now resolves per model: explicit `providers.<p>.context_windows[model]` → provider `context_window` → endpoint detection (OpenRouter `context_length`, llama.cpp `/props`, Ollama `/api/show`, cached per model) → global fallback; refreshed on provider/model switch so the status bar tracks the active model | `test_context_window.py` |
| 38 | Agent was asked to attach a PDF but the sent mail carried only text — no attachment | `email_draft`/`email_send` built a `MIMEText` and had no attachment parameter, so the file had nowhere to go | `email_draft(attachments=[...])` accepts file or directory paths (a directory expands to the files inside it, dotfiles skipped), enforces 25 MB per-file/total limits; `email_send` builds `multipart/mixed` with base64 `MIMEBase` parts; the draft preview lists attachments so you confirm before sending | `test_email_tools.py` (attachment roundtrip + dir expansion + missing/oversize errors) |
| 39 | "Reply" to a received email arrived as a **separate** message, not in the original thread | the model composed a fresh `email_draft(to, subject, body)`, which had no threading link, so `In-Reply-To`/`References` were empty | added a dedicated `email_reply(uid)` that always threads (fetches the original, sets `In-Reply-To`/`References` + `Re:` subject); `email_draft` now **refuses an implicit new thread** (requires `new_thread=true`), and the draft preview + approval card label REPLY vs NEW THREAD | `test_email_tools.py` (email_reply threading + implicit-new-thread refused) |
| 40 | Memory grew with duplicate lines, `user.md` was never used, facts didn't apply until a restart, and `memory.md` (2125 chars) was silently truncated at the 2000-char prompt cap | `remember` blindly appended to `memory.md` only and nothing re-read the memory files after a write | `MemoryStore` now de-duplicates (`add`/`dedupe`/`remove`); `remember` takes `scope` (memory/user) and `forget` removes facts; `register_all` gets an `on_memory_change` callback so a write refreshes the live system prompt immediately; a `MEMORY_DISCIPLINE` line tells the model to save/apply/update facts without re-asking. Deduped the existing file (21→19 lines, 1793 chars, under budget) | `test_memory_store.py` + `test_memory_tools.py` (dedupe, scope, forget, refresh callback) |
| 41 | Memory budget was a hard cap with no way to inspect or tidy memory from the TUI | injection always truncated at a fixed budget; only `show/edit/export/import` existed, no dedupe command or viewer | `memory_budget` accepts `0`/`None` = no cap (store `inject` honours it), settable in `config.json` or via `/memory budget <n\|off>`; added `/memory dedupe` and a scrollable `/memory view` modal; runtime gained `memory_dedupe`/`memory_budget`/`set_memory_budget`/`memory_lines` | `test_memory_store.py` (budget truncate vs no-cap) + `test_commands.py` (table stays consistent) |
| 42 | Moving to a new machine meant hand-copying memory and config, with no warning that a backup can carry secrets | only `/memory export/import` (memory files, no config, no secrets model) | added `mahoraga/migrate.py` — `python -m mahoraga.migrate export\|import` writes one zip with `config.json` + `memory.md` + `user.md` + `signature.txt`, `.env` only with `--with-secrets`; zip-slip guarded, mode 600, safety copy of overwritten files on import, and a loud sensitive-data warning; TUI `/backup` with a confirm modal | `test_migrate.py` |
| 43 | Every test run leaked temp dirs (`maho-*`, `tmp*`) into `TMPDIR` plus `/tmp/mahoraga-smoke` and the log — leftover configs/keys are a compromise vector | `run-tests.sh` set no `TMPDIR` and never cleaned; `test_loop.py` hard-coded `/tmp/mahoraga-smoke` | `run-tests.sh` now runs the suite inside a throwaway `TMPDIR` and `rm -rf`s it (and the smoke dir) on exit; `test_loop.py` uses `tempfile.mkdtemp()` + `atexit` cleanup | verified: suite green, 0 residue in scratch or `/tmp` after a run |
| 44 | With a local model, the reply that got sent was the agent's own status text ("confirming the draft **d2** was sent… I can run `email_read(uid=166)`"), and echoed tool args like "Attachments: [~/Desktop/cv]" leaked into the mail — a human received agent chatter | `email_draft` sent `body` verbatim and only stripped a trailing "Mahoraga" sign-off; nothing rejected agent chatter or stripped argument echoes | `_agent_chatter()` refuses a body that looks like a tool call, draft id, status/preview text; `_strip_arg_echo()` removes `Attachments: [...]`; tool `body` descriptions now say "the email text only, no status/tool names/draft ids". `email_reply` inherits both | `test_email_tools.py` (chatter body refused, tool call refused, clean body drafts, arg echo stripped) |
| 45 | Guardrails only covered the manual `email_draft` path: the gateway's background auto-reply still mailed raw model output, and `email_send` trusted a stored body — so a small model could still leak chatter into a real send | body rules lived inline in `email_tools`; `email_gateway.send_reply()` sent `agent.send()` output verbatim; `email_send` never re-checked the stored draft; gateway prompt did not ask for body-only | moved every rule into `mahoraga/gateway/email_text.py` (`agent_chatter`, `sanitize_body`, `prepare_outgoing`); `email_draft`/`email_reply` sanitize+refuse, `email_send` re-validates before SMTP, and `email_gateway.send_reply` sanitizes/refuses (gateway prompt now asks for the body only). Pasted preview envelopes and code fences are unwrapped rather than sent | `test_email_text.py` + `test_email_tools.py` (send re-validates) + `test_email_gateway.py` (gateway refuses chatter) |
| 46 | A new mail was auto-answered by the gateway with no draft and no approval — a reply could go out unseen, and there was no visible "draft ready / not sent" state | `email_gateway._answer()` called `send_reply()` immediately; drafts lived only in the tool process's memory; nothing surfaced pending replies | gateway is now **draft-first**: `_answer` saves a threaded draft to `mahoraga/gateway/email_drafts.py` (`~/.mahoraga/email_drafts.json`, mode 600) and never sends; `EMAIL_AUTOREPLY=1` opts back into auto-send; new `email_pending` tool lists drafts (NOT sent), `email_send` sends them after approval, and the TUI status bar shows `✉ N draft not sent` | `test_email_gateway.py` (arrival drafts, no send, threaded) + `test_email_tools.py` (pending → send, cancel removes) |
| 47 | Local models often couldn't show new/latest mail — they failed to emit an `email_list` tool call, while a small cloud model did it fine | `run_turn` only executes native `tool_calls`; when the model ignored the tool instructions nothing fetched the inbox, so the answer was remembered or invented | runtime now pre-fetches: `mahoraga/core/mail_intent.py` detects a mail request (and short follow-ups), `_email_snapshot()` calls `email_list` + `email_pending` and injects a fresh snapshot through `run_turn(extra_system=...)` for that turn only; `EMAIL_DISCIPLINE` tells the model to use it; `email_prefetch` / `email_prefetch_count` config | `test_mail_intent.py` + `test_email_prefetch.py` |

| 48 | First local turn took 30–60s while the Web UI felt instant | the first prompt carried ~13.5k chars of tool schemas + system + up to 30 history messages; llama.cpp had to prefill it before the first token | compact schemas for local (`Registry.schemas(compact=True)`), 8-message local history, and an opt-in background `warmup()` that prefills the exact prefix with a 1-token request (TUI start + provider/model switch). Measured: warm-up 9.9s, then 0.5s turns with 3,346 cached tokens | `test_compact_tools.py` + `test_provider_routing.py` |
| 49 | The model put `~/.ssh/id_rsa` in an email attachment on its own (no injection; the path didn't exist, so nothing leaked) — a model mistake could exfiltrate a key because read and send share one loop | attachment resolver accepted any path; `read_file`/`shell` had no secret-path guard | added `mahoraga/core/secret_paths.py` (`is_sensitive_path`, `command_reason`): blocks `~/.ssh`, `~/.aws`, `.env`, key names/suffixes, hidden components and `/etc` etc., checks resolved symlinks; wired into email attachments + `email_send` re-check, `read_file`/`write_file`/`edit_file`/`list_dir`/`search_files`, and `shell`; test harness uses `/tmp` so fixtures aren't under the blocked `~/.hermes` scratch | `test_secret_paths.py` + `test_email_tools.py` (sensitive attachment refused) |

## Modal windows (pickers)

`/model` and `/provider` paint a list into the pane. Two rules keep it from
corrupting the screen, and both already had a bug behind them elsewhere:

1. **The render thread must not paint under a modal.** It repaints the pane
   every 80 ms whenever something marks it dirty (a tool result, a status
   change). `Screen.modal` makes `_loop` and `relayout` skip the pane while a
   picker owns it; the pane is repainted once on the way out.
2. **Paint absolutely, save/restore the cursor, and start every row with
   `CSI 2K`.** Clearing to end-of-line leaves the previous frame's band behind
   a plain row (row 5 in the table above — same failure, same fix).

The window maths (`window_slice`) is pure and tested in `test_picker.py`; the
key handling is only provable in a terminal, so `test_key_tui.py` drives the
real app with arrow keys.

The permission card (`agent/approve.py`) is a third modal and follows the same
two rules — but it is opened by the *input* thread from the line editor's poll,
because the tool call that wants permission is blocking a worker thread. The
worker never reads stdin itself: it hands the request to the queue and waits.

## Testing a TUI change

Unit tests cannot see most of these. Reproduce with a pty:

```python
pid, master = pty.fork()          # pty.fork, NOT setsid: ^C needs a controlling tty
# child: os.execvpe(python, ["-m", "mahoraga"], env)
```

Then assert on the captured bytes: no stray `\x1b[` in rendered text, the expected
order of blocks, the wheel height in the paint log, the stream stopping early.
`pty.fork()` matters — with `os.setsid()` the child has no controlling terminal,
so `^C` is swallowed by the line discipline and no signal is delivered.

## Running everything

```bash
for t in tests/test_*.py; do printf '%-30s ' "$t"; python3 "$t" >/tmp/o 2>&1 \
  && echo PASS || { echo FAIL; tail -5 /tmp/o; }; done
```

19 files, all stdlib, no pytest.
