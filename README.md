<div align="center">

# Remote Terminal Telegram

**Control local `tmux` sessions and AI coding CLIs from Telegram Forum Topics — with clean, processed output instead of raw TUI spam.**

[![CI](https://github.com/hsanmz/remote-terminal-telegram/actions/workflows/ci.yml/badge.svg)](https://github.com/hsanmz/remote-terminal-telegram/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)
[![python-telegram-bot 21.10](https://img.shields.io/badge/PTB-21.10%20%28Bot%20API%208.2%29-26A5E4.svg)](https://python-telegram-bot.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

[Quick Start](#-quick-start-2-minutes) · [Architecture](#-architecture) · [Commands](#-commands) · [Configuration](#-configuration) · [Security](#-security-model) · [Limitations](#-telegram-bot-api-limitations)

</div>

---

## Why This Exists

Forwarding raw `tmux capture-pane` text directly into Telegram breaks down quickly when running interactive AI CLIs (**Antigravity CLI / Agy**, **OpenAI Codex CLI**, **OpenCode CLI**): you get ASCII logos, spinners, box-drawing borders, repeated redraws, and truncated countdown modals.

**Remote Terminal Telegram** maps each Telegram Forum Topic 1:1 to an isolated `tmux` session (`tgorch_<topic_id>`) and runs every capture through a **4-layer output pipeline** so your Telegram chat receives concise, structured bubble messages — preserving real errors, code indentation, test results, and changed files.

> **Why no Django / FastAPI?**
> This bot is an async local orchestrator backed by `python-telegram-bot` (v21.10), `asyncio`, and atomic JSON state. Avoiding a web framework keeps onboarding to **under 2 minutes** with zero database migrations, servers, or reverse proxies. FastAPI can be layered on later if you want a web dashboard or webhook mode.

---

## Contents

- [Features](#-features)
- [Architecture](#-architecture)
- [Quick Start (2 Minutes)](#-quick-start-2-minutes)
- [Configuration](#-configuration)
- [Commands](#-commands)
- [Output Formats](#-output-formats)
- [Topic Lifecycle Sync](#-topic-lifecycle-sync)
- [Security Model](#-security-model)
- [Telegram Bot API Limitations](#-telegram-bot-api-limitations)
- [Project Structure](#-project-structure)
- [Development & Deployment](#-development--deployment)
- [Troubleshooting](#-troubleshooting)
- [Roadmap](#-roadmap)
- [License](#-license)

---

## ✨ Features

- **Strict 1:1 Isolation** — One Telegram Forum Topic = one owned `tmux` session (`tgorch_<topic_id>`), with per-topic locks, buffers, and watchers.
- **4-Layer Output Pipeline** — Suppresses spinners, TUI redraws, startup logos, thought indicators, box borders, and `Auto mode: ... auto-approved` banners while preserving actual errors, code blocks, test/build results, and verified file edits.
- **Native CLI Integration** — Real `/resume` and `/models` pickers backed by local CLI data (pagination, filter, cancel, restart confirmation) plus live `tmux` `pane_current_path` tracking so resumed sessions stay in the right directory.
- **Auto `/` Menu & `/cli` Shortcuts** — Automatically registers bot commands per chat via `set_my_commands`, strips `@botname` mentions on forwarded commands, and exposes verified native slash commands for **Agy** and **Codex**.
- **Direct Quota & Modal Handling** — Fetches full Agy quota via `agy usage --json` without opening a blocking modal in `tmux`; extracts interactive CLI modal panels cleanly and prevents countdown timer loops.
- **Native Topic Lifecycle Sync** — Handles `forum_topic_closed`, `forum_topic_reopened`, and `forum_topic_edited`, plus `/orphans` auditing with one-tap cleanup buttons and General-room deletion notifications.
- **Safe Local CI/CD Deploy** — `scripts/deploy.sh` runs `compileall` + `pytest`, backs up `state.json`, restarts *only* `tg-orchestrator` (preserving all active `tgorch_*` sessions), verifies startup health, and rolls back `state.json` on failure.

---

## 🏗 Architecture

```mermaid
flowchart LR
    TG["Telegram Supergroup\n(Forum Topics)"] <-->|Polling / Bot API 8.2| BOT["OrchestratorBot\n(concurrent_updates=True)"]

    subgraph Sessions["Isolated Owned tmux Sessions"]
        S1["tgorch_101 (AGY)"]
        S2["tgorch_102 (CODEX)"]
        S3["tgorch_103 (SHELL)"]
    end

    BOT -->|send-keys / respawn-pane| Sessions

    subgraph Pipeline["4-Layer Output Pipeline (per topic)"]
        L1["1. terminal_observer.py\nRead-only capture & hash"]
        L2["2. cli_output_parser.py\nCLI-aware JSON/TUI parser"]
        L3["3. output_processor.py\nBuffer, dedupe, modal lock, backoff"]
        L4["4. output_formatter.py\nClean Telegram bubble text"]
        L1 --> L2 --> L3 --> L4
    end

    Sessions -->|capture-pane -p| L1
    L4 -->|Plain text / split <= 3500 chars| TG
    BOT <-->|Atomic JSON writes| STATE[("state.json")]
```

| Layer | Module | Responsibility |
| --- | --- | --- |
| Observation | `terminal_observer.py` | Captures pane text, `pane_current_command`, and `pane_current_path`; tracks consecutive identical snapshot hashes. Never sends directly to Telegram. |
| Parsing | `cli_output_parser.py` | Dedicated adapters for `AGY` (official JSON/`stream-json` + TUI), `CODEX`, `OPENCODE`, and `SHELL`. Validates working directories and extracts verified evidence only. |
| Processing | `output_processor.py` | Per-topic turn accumulation, SHA-256 deduplication, modal panel lock (ignores ticking timers), delivery retry backoff, and restart seeding. |
| Formatting | `output_formatter.py` | Emits crisp, plain-text Telegram bubbles with balanced code fences — no decorative borders, no fabricated summaries. |

---

## 🚀 Quick Start (2 Minutes)

### Prerequisites

- Linux / WSL2 with **Python 3.11+** and **tmux** (`sudo apt install tmux`)
- A bot token from [@BotFather](https://t.me/BotFather)
- A private Telegram **supergroup with Topics enabled**:
  1. Create a group → convert to supergroup → enable **Topics**.
  2. Add your bot as **Admin** with **Manage Topics** and **Pin Messages**.
  3. Find your numeric `ALLOWED_USER_ID` and group `ALLOWED_CHAT_ID` (typically `-100...`).
- Optional AI CLIs installed in `PATH` (or custom paths): `agy`, `codex`, `opencode`.

### Option A — Interactive Setup Wizard (Recommended)

```bash
git clone https://github.com/hsanmz/remote-terminal-telegram.git
cd remote-terminal-telegram
./scripts/setup.sh
```

The wizard checks `python3`/`tmux`, creates `.venv`, installs the package (`pip install -e ".[dev]"`), auto-detects installed CLIs, prompts for your personal values, and writes `.env` with `chmod 600`.

### Option B — Manual Setup

```bash
git clone https://github.com/hsanmz/remote-terminal-telegram.git
cd remote-terminal-telegram
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
# Edit .env with your BOT_TOKEN, ALLOWED_USER_ID, ALLOWED_CHAT_ID
```

### Run the Bot

```bash
# Foreground
.venv/bin/tg-orchestrator

# Background in tmux (with compile check, tests, backup, and health check)
./scripts/deploy.sh
```

Open your Telegram supergroup and run `/tab_new` in **General** to spawn your first isolated topic session.

---

## ⚙ Configuration

All configuration lives in `.env` (never committed). See [`.env.example`](.env.example).

| Variable | Required | Default | Description |
| --- | :---: | --- | --- |
| `BOT_TOKEN` | ✅ | — | Telegram Bot API token from `@BotFather` |
| `ALLOWED_USER_ID` | ✅ | — | Numeric Telegram user ID authorized to operate the bot |
| `ALLOWED_CHAT_ID` | ✅ | — | Numeric supergroup chat ID (usually `-100...`) |
| `ALLOWED_PROJECT_ROOTS` | — | `$HOME` | Allowed root director(ies) for `/tab_new`, separated by `:` or `;` |
| `AGY_BIN` | — | `agy` | Binary name or absolute path for Antigravity CLI |
| `CODEX_BIN` | — | `codex` | Binary name or absolute path for OpenAI Codex CLI |
| `OPENCODE_BIN` | — | `opencode` | Binary name or absolute path for OpenCode CLI |
| `STATE_FILE` | — | `state.json` | Path to persistent runtime state JSON |
| `TMUX_PREFIX` | — | `tgorch` | Ownership prefix for managed `tmux` sessions |
| `OUTPUT_MAX_CHARS` | — | `3500` | Max characters per Telegram message chunk (< 4096) |
| `CAPTURE_LINES` | — | `200` | Scrollback lines captured per internal observation |
| `HEARTBEAT_INTERVAL_SECONDS` | — | `30` | Edit the `⏳` running status with elapsed time & clock (`0` disables) |
| `STALL_WARNING_SECONDS` | — | `300` | Alert once if a running CLI shows zero progress for N seconds (`0` disables) |
| `HEALTHCHECK_URL` | — | `""` | Optional dead-man's switch URL (e.g. Healthchecks.io / Uptime Kuma) |
| `HEALTHCHECK_INTERVAL_SECONDS` | — | `60` | Ping interval in seconds (minimum `15`) |

---

## 💬 Commands

The bot registers its popup `/` menu automatically on startup (`set_my_commands` scoped to `ALLOWED_CHAT_ID`).

### Workspace & Lifecycle

| Command | Scope | Description |
| --- | --- | --- |
| `/tab_new [folder]` | General / any | Create a new Forum Topic and owned `tmux` session |
| `/tab_close` | Inside topic | Stop watcher, kill owned session, delete topic, notify General |
| `/orphans` | General / any | Audit `state.json` vs `tgorch_*` sessions with one-tap cleanup buttons |
| `/orphans kill <session>` | General / any | Explicitly kill an untracked owned `tgorch_*` session |
| `/orphans close <topic_id>` | General / any | Explicitly remove state & owned session for a closed/deleted topic |
| `/status` | General / topic | Active tab summary (General) or compact session details (inside topic) |
| `/help` | Any | Compact grouped command summary |

### AI CLIs, Pickers & Keys

| Command | Scope | Description |
| --- | --- | --- |
| `/agy` · `/codex` · `/opencode` · `/shell` | Inside topic | Switch active CLI mode in the current session |
| `/cli [command]` | Inside topic | Open verified native slash-command buttons or forward `/cli /<cmd>` |
| `/cd <folder>` | Inside topic (SHELL) | Change working directory and keep `state.json` in sync |
| `/git` | Inside topic | Concise read-only `git status -sb` & `git diff --stat` summary |
| `/resume [filter]` | Inside topic | Resume a real saved conversation (uses live `pane_current_path`) |
| `/models [filter]` | Inside topic | Pick a real supported model (in-place for OpenCode; confirmation before Agy/Codex restart) |
| `/esc` · `/ctrl_c` · `/enter` · `/up` · `/down` · `/tab` | Inside topic | Send single `tmux` key events with immediate short confirmation |

Any plain text message or unknown `/command` inside a registered topic is forwarded directly to its `tmux` session (trailing `@botname` mentions are stripped automatically). In **Agy** mode, `/usage` and `/quota` query `agy usage --json` directly instead of opening a scrollable TUI modal.

### Native CLI `/cli` Support

| CLI | Verified Quick Buttons | Data Source |
| --- | --- | --- |
| **AGY** | `/clear`, `/context`, `/usage`, `/diff`, `/artifact`, `/tasks`, `/model`, `/resume`, `/effort`, `/permissions`, `/agents`, `/skills`, `/rewind`, `/fork`, `/credits`, `/goal`, `/help` | Live `Antigravity CLI` `/help → commands` |
| **CODEX** | `/status`, `/resume`, `/usage`, `/model`, `/permissions`, `/presets` | Live `Codex CLI` `/` popup |
| **OPENCODE** | *(manual forwarding via `/cli /<cmd>`)* | Not retrievable via headless probe; nothing fabricated |

---

## 📨 Output Formats

Examples of processed Telegram bubble messages (actual output shapes from `output_formatter.py` and `bot.py`):

```text
✅ AGY · perbaiki parser dan jalankan test

Parser AGY sudah diperbarui untuk menerima ukuran dua token.

📄 File: cli_providers.py
🧪 Test: 65 passed in 31.02s
```

```text
❌ AGY gagal · buat folder test

Direktori kerja default /C:/example-project tidak ditemukan di sistem Linux ini.
Mohon konfirmasi path lengkap yang valid.
```

```text
✋ OPENCODE butuh input
Permission required to run rm -rf build/

Balas langsung · /esc · /enter · /ctrl_c
```

```text
📊 Kuota AGY

Weekly Limit — 94%
Reset: 2026-12-31 17:00

Five Hour Limit — 77%
Reset: 2026-12-29 22:00
```

```text
📋 AGY · /context

Models & Quota
Weekly Limit Remaining 93.69%
Refreshes in 1d 19h 4m

Tutup panel: /esc
```

---

## 🔄 Topic Lifecycle Sync

```mermaid
stateDiagram-v2
    [*] --> Active : /tab_new
    Active --> ClosedPaused : forum_topic_closed\n(tmux preserved, watcher stopped)
    ClosedPaused --> Active : forum_topic_reopened\n(watcher resumed if tmux alive)
    Active --> MissingSuspected : "Message thread not found"\n(tmux preserved, passive flag)
    MissingSuspected --> Active : New message arrives in topic
    Active --> [*] : /tab_close or /orphans close
    ClosedPaused --> [*] : /orphans close
    MissingSuspected --> [*] : /orphans close
```

- **Reversible close**: closing a topic natively in Telegram pauses monitoring and invalidates stale inline buttons while **preserving the `tmux` session**.
- **Automatic cleanup & approval controls**: the transient `⏳` status bubble is deleted automatically once a final report (`✅` / `❌` / `⏹️` / `🔌`) is delivered. When a CLI requests approval, the notification attaches contextual `✅ Allow` / `❌ Deny` / `Esc` buttons (handling both TUI menus and `[y/n]` prompts).
- **Loading vs stuck vs offline detection**:
  - While running, the bot edits a single status bubble (`⏳ AGY lagi jalan · 2 langkah · 1m 20s · 00:15`) every `HEARTBEAT_INTERVAL_SECONDS`.
  - If a running CLI shows **no terminal change** for `STALL_WARNING_SECONDS` (default 5 min), it sends one automatic warning: `⚠️ AGY belum ada progres 5m`.
  - If the host/laptop sleeps or loses internet, configure `HEALTHCHECK_URL` (e.g. free [Healthchecks.io](https://healthchecks.io/) or Uptime Kuma) so an external server alerts your Telegram when pings stop.
- **Safe startup recovery**: `post_shutdown()` never overwrites `state.json` if `state.load()` did not complete (preventing accidental wipes on startup timeouts). Already-delivered completion fingerprints are seeded into memory on restart so finished reports are never re-sent.

---

## 🛡 Security Model

| Control | Implementation |
| --- | --- |
| Authorization | Every command, lifecycle event, and inline callback validates both `ALLOWED_USER_ID` and `ALLOWED_CHAT_ID`. |
| Session Ownership | Every `tmux` operation (`create`, `kill`, `respawn`, `send`, `capture`, `pane_command`, `pane_path`) enforces the `tgorch_` prefix; topic cleanup additionally checks exact 1:1 `tgorch_<topic_id>` binding. |
| Callback Protection | Per-topic random `ui_nonce` + `message_thread_id` verification + per-topic async lock (prevents double-click races & cross-topic replay). |
| Command Allowlist | `/cli` inline buttons validate selected commands against `CLI_SLASH_COMMANDS[mode]`. |
| Secret Redaction | `TokenRedactingFilter` scrubs exact `BOT_TOKEN` and `bot<id>:<secret>` patterns from logs. |
| Repo Hygiene | `.env`, `state.json`, `backups/`, and `*.log` are gitignored; `scripts/setup.sh` sets `.env` mode `0600`. |

---

## ⚠ Telegram Bot API Limitations

Verified against **python-telegram-bot 21.10** (**Bot API 8.2**):

- **No `forum_topic_deleted` event & no `getForumTopics` method**: the HTTP Bot API only exposes `forum_topic_created`, `forum_topic_edited`, `forum_topic_closed`, and `forum_topic_reopened` (`forumTopicDeleted` exists only in MTProto/TDLib). When Telegram reports `"Message thread not found"`, this bot passively flags the topic instead of auto-killing `tmux`. Use `/orphans` for explicit cleanup.
- **No per-topic `/` menu**: `set_my_commands` is scoped per chat, not per `message_thread_id`.
- **Quota availability**: only **Agy** exposes verified quota data via `agy usage --json`. **Codex** and **OpenCode** have no supported quota API and are honestly displayed as `Unavailable`.
- **TUI heuristics**: interactive CLI completion and modal parsing depend on observed TUI output patterns and may need updates if upstream CLIs change their terminal UI layout.

---

## 📁 Project Structure

```text
remote-terminal-telegram/
├── .github/workflows/ci.yml      # GitHub Actions (Python 3.11 & 3.12)
├── .env.example                  # Documented environment template
├── LICENSE                       # MIT
├── pyproject.toml                # Package metadata, dependencies, pytest & ruff config
├── scripts/
│   ├── setup.sh                  # Interactive setup wizard
│   ├── deploy.sh                 # Safe local deploy with backup & rollback
│   └── tg-orchestrator.service.example  # systemd template for 24/7 VPS
├── src/tg_orchestrator/
│   ├── __init__.py
│   ├── __main__.py               # Enables `python -m tg_orchestrator`
│   ├── bot.py                    # Application wiring, commands, lifecycle, polling
│   ├── config.py                 # Env loading & allowed root validation
│   ├── terminal_observer.py      # Layer 1: read-only tmux observation
│   ├── cli_output_parser.py      # Layer 2: CLI adapters & evidence extraction
│   ├── output_processor.py       # Layer 3: buffers, dedupe, modal lock, backoff
│   ├── output_formatter.py       # Layer 4: Telegram bubble formatter
│   ├── cli_providers.py          # Conversation & model discovery, resume builder
│   ├── remote_control.py         # /resume, /models, key commands, callbacks
│   ├── remote_keyboard.py        # Key mappings & inline keyboard builders
│   ├── tmux_manager.py           # Prefix-guarded tmux wrapper
│   ├── topic_manager.py          # Forum topic API wrapper
│   ├── lifecycle.py              # Topic service events & orphan audit
│   ├── dashboard.py              # Pinned General dashboard
│   ├── healthcheck.py            # Optional external dead-man's switch pinger
│   ├── quota.py                  # Cached provider quota sync
│   ├── monitor.py                # State classification regex patterns
│   ├── output_text.py            # ANSI stripping & fence-aware splitting
│   └── state_manager.py          # Atomic JSON state store
└── tests/                        # Unit, integration, regression & security tests
```

---

## 🧪 Development & Deployment

```bash
# Activate environment
source .venv/bin/activate

# Compile & run full test suite
python -m compileall -q src tests
pytest -q

# Optional lint check
ruff check src tests

# Safe production restart (preserves state.json and active tgorch_* sessions)
./scripts/deploy.sh
./scripts/deploy.sh --dry-run      # validate only, no restart
./scripts/deploy.sh --skip-tests   # restart after running pytest separately
```

### 24/7 VPS Deployment (`systemd`)

Copy [`scripts/tg-orchestrator.service.example`](scripts/tg-orchestrator.service.example) to `/etc/systemd/system/tg-orchestrator.service`, replace `YOUR_LINUX_USER`, then run:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now tg-orchestrator
sudo journalctl -u tg-orchestrator -f
```

Every pull request and push to `main` runs the CI matrix on Python **3.11** and **3.12** via [`.github/workflows/ci.yml`](.github/workflows/ci.yml).

---

## 🛠 Troubleshooting

| Symptom | Cause / Fix |
| --- | --- |
| `/` popup menu doesn't appear or looks stale | Close and reopen the Telegram group chat so the client refreshes cached `set_my_commands`. |
| Commands feel slow or time out | Check `/tmp/tgorch-deploy.log` for network `TimedOut` errors; run `/orphans` to check for stale topics flagged *missing*. |
| `Directory does not exist` on `/tab_new` | Verify path exists and sits inside `ALLOWED_PROJECT_ROOTS`. |
| `executable not found` on `/agy`, `/codex`, `/opencode` | Install the CLI or set its full path (`AGY_BIN`, `CODEX_BIN`, `OPENCODE_BIN`) in `.env`, then run `./scripts/deploy.sh`. |
| Topic deleted natively in Telegram still shows in `/orphans` | Expected Bot API limitation (no `forum_topic_deleted`). Run `/orphans` in General and tap the cleanup button. |
| `tmux` session exited after host reboot | Use `/orphans` to remove stale state, or recreate the tab with `/tab_new`. |

---

## 🗺 Roadmap

- [ ] Optional **FastAPI** adapter for webhook deployment and lightweight `/health` endpoint
- [ ] Optional **OpenCode** verified slash-command discovery when CLI exposes a headless list
- [x] `/cd <folder>` command to change working directory and sync `state.json` in one step
- [x] `/git` read-only status & diff summary command

---

## License

Released under the [MIT License](LICENSE).
