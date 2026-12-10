# Email gateway

Run Mahoraga as an email responder: it watches a Gmail inbox over IMAP and
answers each new human email over SMTP, in the same thread. Standard library
only — no OAuth, no extra packages.

---

## For the user: how to use it

### 1. Get a Gmail App Password

A normal Google password will **not** work with IMAP/SMTP. You need an
App Password:

1. Turn on 2-Step Verification: <https://myaccount.google.com/security>
2. Create an App Password: <https://myaccount.google.com/apppasswords>
   (pick "Mail" / "Other", name it `mahoraga`, copy the 16 characters)

> **Spaces are fine.** Gmail shows the password as four groups —
> `abcd efgh ijkl mnop` — and the gateway strips the spaces for you. Pasting it
> either way works. If you still get `[AUTHENTICATIONFAILED]`, the password was
> copied wrong or revoked: generate a fresh one.

### 2. Point it at your inbox — pick one

**Option A — let it prompt you (easiest).** Nothing to configure. Just run:

```bash
python -m mahoraga.gateway
```

It asks for your address and App Password (hidden input), tests the connection,
and offers to save them to `~/.mahoraga/.env`. Accept, and every future run
starts with no input.

**Option B — put them in `~/.mahoraga/.env` yourself:**

```bash
# ~/.mahoraga/.env   (permissions 600)
GMAIL_ADDRESS=you@gmail.com
GMAIL_APP_PASSWORD=xxxxxxxxxxxxxxxx
```

Then:

```bash
python -m mahoraga.gateway
```

Both the `GMAIL_*` names and the generic `EMAIL_ADDRESS` / `EMAIL_PASSWORD`
names work, so it slots into an existing setup without renaming anything.

### 3. That's it

Leave it running (`Ctrl+C` stops it). New email gets a reply **drafted** in the
same thread by whatever model Mahoraga is configured to use — *not sent* until
you approve it in the agent. (Prefer hands-off? Set `EMAIL_AUTOREPLY=1`.) Knobs:

| Env var | Default | Meaning |
|---|---|---|
| `EMAIL_IMAP_HOST` / `EMAIL_IMAP_PORT` | `imap.gmail.com` / `993` | receive server |
| `EMAIL_SMTP_HOST` / `EMAIL_SMTP_PORT` | `smtp.gmail.com` / `587` | send server |
| `EMAIL_POLL_INTERVAL` | `15` | seconds between inbox checks |
| `EMAIL_ALLOWED_USERS` | *(empty = anyone)* | comma list; only these senders get replies |
| `EMAIL_AUTOREPLY` | *(off)* | `1` = send replies automatically instead of drafting for approval |

### Commands

```bash
python -m mahoraga.gateway          # run (prompts for creds if missing) — enables tools
python -m mahoraga.gateway setup    # collect + save creds, then exit
python -m mahoraga.gateway check    # verify IMAP/SMTP login, then exit
python -m mahoraga.gateway status   # is email enabled for the agent right now?
python -m mahoraga.gateway disable  # clear a stuck enabled marker
```

### What it will and won't answer

- **Drafts replies to:** mail from real people (you, or anyone in
  `EMAIL_ALLOWED_USERS` if that's set) — in-thread, and only sent after you approve.
- **Ignores:** newsletters, `noreply@` / `bounce` / `mailer-daemon` addresses,
  and anything carrying `List-Unsubscribe`, `List-Id`, or `Precedence: bulk`.
  This keeps it from replying to marketing mail or auto-responders.
- **Never answers itself** — mail from the account's own address is skipped.

### Reply mode — draft first (default)

When a new human email arrives the gateway:

1. asks your configured model for just the reply body (no subject, no chatter);
2. runs it through the outgoing guard;
3. stores a **threaded draft** (`In-Reply-To` / `References`, `Re:` subject) in
   `~/.mahoraga/email_drafts.json` (mode 600) and logs `draft <id> ready — NOT sent`.

It does **not** send. The TUI status bar then shows `✉ 1 draft not sent`. Ask the
agent *"show my drafts"* (it calls `email_pending`) and approve one; it calls
`email_send(<id>)`, which shows the approval card and only then sends — in the
same thread. `EMAIL_AUTOREPLY=1` restores automatic sending for anyone who wants
it (the outgoing guard still applies).

---

## Asking the agent about your mail (tools)

The gateway *drafts* replies in the background and never sends them on its own.
The agent has email tools wired to the **same credentials**, so you can review,
approve, and send:

**Any model, no tool-call luck.** When your message is about mail ("check my
latest mail", "any new mail?"), the runtime fetches `email_list` + `email_pending`
itself and adds a fresh snapshot to that turn — so a small local model that
doesn't emit tool calls still sees the real newest messages instead of inventing
them. Disable with `"email_prefetch": false` in `config.json`; set
`"email_prefetch_count"` (default 8) to change how many it shows.

| Tool | What it does |
|---|---|
| `email_list` | recent messages — sender, subject, date, read-state, UID |
| `email_read` | one message's full body, by UID |
| `email_search` | messages matching a keyword (IMAP `TEXT` search) |
| `email_reply` | reply to a message by UID — **always the same thread** (`In-Reply-To`/`References`, `Re:` subject) — does not send |
| `email_draft` | compose a **new** email (separate thread); requires `new_thread=true`; optional file attachments — does not send |
| `email_send` | send a draft by id — **after** the user approves (opens a confirm prompt) |
| `email_cancel` | discard a draft |
| `email_pending` | list reply drafts that are ready but **not sent** — approve with `email_send` |
| `email_set_signature` | set/clear your signature (used when you tell Mahoraga to remember it) |

Sending is deliberately two-step: the agent **drafts**, you **review** the
preview in chat, then you approve and it sends. Nothing goes out unread.

**Threading:** replying uses `email_reply`, which threads into the original
message. `email_draft` refuses to start a new thread unless you explicitly pass
`new_thread=true`, so a reply can never silently become a separate email. The
draft preview and the approval card both say whether it's a **REPLY in the same
thread** or a **NEW THREAD**.

**Attachments:** just ask — *"attach the PDF resume in ~/Desktop/cv"*. The tool
takes a file path or a folder (a folder attaches the files inside it), sends
them as proper base64 MIME attachments, and lists them in the draft preview.
25 MB per file / total limit (Gmail's cap).

**Secrets are refused at the tool layer.** `~/.ssh`, `~/.aws`, `~/.gnupg`,
`.env`, `credentials`, `id_*` keys and `.pem`/`.key`/`.p12`/… files are blocked
as attachments. The same guard covers `read_file`, `write_file`, `edit_file`,
`list_dir`, `search_files` and shell commands that name those paths, and
`email_send` re-checks a stored draft before sending. This is deliberately not
model judgement: a model mistake or a prompt injection cannot turn read access
into exfiltration.

In the TUI you just ask, e.g.:

```
check my latest 2 emails
```
```
read the email from Ada and summarise it
```
```
reply to the one from Ada and say thanks
```
```
send my brother a new email with a joke about computers
```
(For sending, the agent drafts it, shows you the draft, and sends only after you
approve. Replies go into the original thread; a *new* email is only started when
you ask for one.)

### Signature — yours, never the agent's

Outgoing mail never carries an "— Mahoraga" sign-off. Set your own signature in
whichever way suits you — all three write the same `~/.mahoraga/signature.txt`:

**1. Just tell Mahoraga** (easiest — no files, no commands):
```
remember my email signature is: Your Name, Your Role, https://your-site.example
```
It calls the `email_set_signature` tool, saves it, and every future draft is
signed that way. Say "clear my signature" to remove it.

**2. From the terminal:**
```
python -m mahoraga.gateway signature "Your Name\nhttps://your-site.example"
python -m mahoraga.gateway signature     # show the current one
```

**3. Edit the file directly:** `~/.mahoraga/signature.txt` (plain text). The
`EMAIL_SIGNATURE` env var also works and takes precedence.

If you set none, mail goes out with **no** signature — and any stray "Mahoraga"
sign-off the model tries to add is stripped automatically.

### Outgoing guard — same rules on every model

A local model can leak its own narration into a mail ("confirming the draft d2
was sent… I can run `email_read(uid=166)`") or echo tool args
("Attachments: [~/Desktop/cv]"). Every send path — the agent's `email_draft` /
`email_reply` / `email_send` **and** the gateway's background auto-reply — runs
the body through one sanitizer (`mahoraga/gateway/email_text.py`):

- pulls the real body out of a pasted draft preview and unwraps code fences;
- drops a leading `Subject:` line, a "here's the email:" preamble, and echoed
  `Attachments: [...]`;
- **refuses to send** a body that is only agent chatter (tool calls, draft ids,
  UIDs, status text) instead of mailing it — the draft stays so you can fix it;
- appends only *your* signature and strips any "— Mahoraga".

The checks are deterministic, so the guarantee does not depend on which model is
running. Sending stays two-step: draft → review → approve → send.

They live in `mahoraga/gateway/email_tools.py` and are registered from
`plugins.register_all()`, so every Mahoraga build has them.

---

## Security model — the gateway is the switch

The agent's email tools are **disabled by default**. They only work while you
have manually started the gateway:

```
python -m mahoraga.gateway        # running gateway => tools enabled
```

How it works:

- On start, the gateway writes `~/.mahoraga/email.enabled` containing **its PID**.
- Every email tool checks that marker; if it's missing, or the PID isn't alive,
  the tool refuses with a message telling you to start the gateway.
- On `Ctrl+C` / exit the gateway removes the marker, so the tools go dark again.
- A stale marker (gateway crashed, PID gone) is detected and cleaned up — the
  tools stay disabled.

So an agent session on its own — no gateway running — cannot read, send, or
reply to mail, even with credentials saved. The act of starting the gateway is
the user's explicit grant of that capability.

Inspect or reset it:

```
python -m mahoraga.gateway status     # enabled / disabled, and the pid
python -m mahoraga.gateway disable    # clear a stuck marker
```

---

## Prompt injection and untrusted content

Email is hostile input. The model never gets the full toolset on a mail turn:

- `mahoraga/core/injection_guard.py` strips zero-width/control characters and
  HTML comments, flags instruction-like text ("ignore previous instructions",
  "send ~/.ssh/...", "run this command", "don't tell the user", phishing), and
  fences the body in `<<<UNTRUSTED EMAIL — DATA ONLY>>>`.
- A mail turn (detected by intent, or forced with `untrusted=True` from the
  gateway) is limited to `SAFE_MAIL_TOOLS`: the email tools plus `clarify`.
  `run_turn` filters the schemas and `execute` refuses anything else, so even a
  hallucinated or injected tool name cannot reach `shell`, file, network or
  memory tools.
- The gateway scans each arrival; a suspicious message is **quarantined**: it is
  not auto-answered and no draft is created. The log line names the matched
  patterns.
- `email_read` still lets you inspect a suspicious message, but marks it
  `[SECURITY: ...]` and fences it as data.
- `http_get` gets the same treatment (clean, flag, fence). After a page/email
  result, a general turn is **tainted**: for the rest of that turn it may only
  use `http_get` and `clarify`; shell, file, memory and send tools are refused.
- Attachments must resolve under `~/Desktop`, `~/Documents`, `~/Downloads`,
  `~/Pictures`, `~/Videos` or `~/Music` (override with
  `MAHORAGA_ATTACHMENT_ROOTS`, `os.pathsep`-separated). Sensitive paths are
  refused even inside those roots. The approval card shows the full path.

The hard boundary is still the OS: run Mahoraga as a user that cannot read
`~/.ssh`, or in a container, if you want to stop an obfuscated shell exfiltration.

---

## How it was built

The whole thing is one module: `mahoraga/gateway/email_gateway.py`, plus a CLI
in `mahoraga/gateway/__main__.py`. It deliberately mirrors Mahoraga's ethos:
stdlib, readable, auditable.

### Data flow

```
 IMAP inbox                                    Mahoraga agent
     │                                              │
     │  1. UID SEARCH UNSEEN                        │
     ▼                                              │
 fetch_new() ──► _parse(raw)                        │
     │             ├─ _decode_mime_header           │
     │             ├─ _extract_body  (text/plain)   │
     │             ├─ _is_automated   (drop)        │
     │             └─ _sender_allowed (allowlist)   │
     │                                              │
     └────────► InboundEmail ──► agent.send(prompt) ┘
                                        │
                                        ▼
                              send_reply() ──► SMTP (In-Reply-To/References)
```

### Key pieces

- **`EmailConfig`** — everything with a working default except address and
  password. `from_env()` reads `GMAIL_*` or `EMAIL_*`. `validate()` is the only
  hard requirement.

- **`EmailGateway._imap()` / `._smtp()`** — thin stdlib connection factories
  (`imaplib.IMAP4_SSL`, `smtplib.SMTP` + STARTTLS). Easy to fake in tests.

- **`_decode_mime_header()`** — decodes RFC 2047 headers (`=?utf-8?b?...?=`).
  This exists as a *distinct* name on purpose: an earlier version redefined
  `decode_header` and accidentally called itself, hanging forever. It now calls
  the stdlib under the alias `_std_decode_header`. Guarded by
  `tests/test_email_gateway.py`.

- **`_extract_body()`** — prefers the `text/plain` part of a multipart message,
  falling back to stripped HTML. `<script>`/`<style>` are removed before tags.

- **`_parse()`** — the gate. Prefers `X-Google-Original-From` (Gmail rewrites
  `From:` to the authenticated account but preserves the real sender there),
  drops self-sent, drops automated/bulk, enforces the allowlist.

- **`fetch_new()`** — one IMAP session: `UID SEARCH UNSEEN`, fetch each full
  message, remember every UID so it's never processed twice.

- **`send_reply()`** — builds a `MIMEMultipart`, sets `In-Reply-To` and a
  growing `References` chain from the thread map, sends over SMTP. Returns the
  new `Message-ID`.

- **`run()`** — the loop. `baseline()` records already-SEEN mail (so old read
  messages aren't re-answered), then polls `UNSEEN` every `poll_interval`, and
  answers each new arrival. `max_cycles` exists purely so tests can bound it.

### Setup flow (`__main__.py`)

1. `_load_env_files(~/.mahoraga)` — pulls `.env` into the environment **before**
   reading config (a credential saved last run is picked up automatically).
2. `EmailConfig.from_env()` — if address + password are present, go.
3. Otherwise `_prompt_credentials()` — hidden `getpass` input, then a real
   `probe()` (IMAP login + SMTP login) **before** saving, so a typo never lands
   on disk. On success it offers to write to `~/.mahoraga/.env` via
   `core.keys.write_env_var` (atomic, mode 600).
4. `Mahoraga()` boots the agent, `probe()` re-checks, `run()` starts polling.

### Design choices

- **Poll, don't push.** IMAP IDLE exists but adds complexity and connection
  fragility; a 15s `UNSEEN` poll is simple, robust, and cheap.
- **Filters belong at the parse gate, not after the model answers.** A wrong
  reply to a `noreply@` address is worse than a delayed one, so automation
  detection runs before the agent is ever invoked.
- **Secrets stay in `.env`, mode 600.** Same rule as API keys
  (`core/keys.py`): value never in `config.json`, never in a log line.

---

## Testing

`tests/test_email_gateway.py` (stdlib, no network) guards the parsing, filters,
threading, allowlist, the save→reload roundtrip, and the "answer the first
arrival" loop behaviour. The recursion bug that originally hung the gateway is
pinned here. Run it with `./run-tests.sh` like everything else.
