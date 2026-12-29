---
name: telegram-tmux-orchestrator
description: Architect a secure, isolated Telegram Forum Topic to tmux session orchestrator using python-telegram-bot, strict session-prefix ownership, native topic lifecycle handling, orphan auditing, stale-callback nonce guards, atomic JSON persistence, and zero-downtime restarts. Use when building or hardening a Telegram bot that controls local terminals, dev servers, or AI coding CLIs remotely.
license: MIT
compatibility: Blueprint works with any agent or language. Reference stack uses Linux/WSL2, Python 3.11+, tmux, and python-telegram-bot 21.x (Bot API 8.2+); helper script uses Python stdlib + read-only tmux only.
metadata:
  author: hsanmz
  version: "1.0.0"
  category: devops
  source_repo: https://github.com/hsanmz/remote-terminal-telegram
---

# Telegram ↔ tmux Orchestrator

Build a reliable, locked-down remote terminal bot where every Telegram Forum Topic maps 1:1 to a single owned `tmux` session — without touching unrelated user sessions or losing state on restart. This blueprint is standalone and usable without copying any specific bot codebase.

## Prerequisites

- **Design / architecture usage**: Any AI coding agent supporting `SKILL.md`.
- **Target runtime (for the bot you build)**: Linux or WSL2, Python 3.11+, `tmux`, a Telegram bot token from `@BotFather`, and a private supergroup with **Topics** enabled (bot added as Admin with **Manage Topics** and **Pin Messages**).
- **Included helper script**: Python 3.11+ stdlib + `tmux` binary in `PATH` (read-only; no external Python packages, no network calls).

> **Third-party dependency note**: This skill package is licensed under MIT. If your application imports `python-telegram-bot` (21.10), note that it is licensed separately under **LGPL-3.0-only** (`python-dotenv` and `httpx` are BSD-3-Clause).

## Core Architecture

1. **Strict 1:1 Binding & Prefix Ownership**:
   - Map `topic_id` (`message_thread_id`) → `<prefix><topic_id>` (e.g. `tgorch_101`).
   - Validate ownership on **every** tmux operation (`create`, `kill`, `respawn`, `send_text`, `send_key`, `capture_output`, `pane_command`, `pane_path`).
   - Reject any session name that does not start with `<prefix>` AND match the exact topic binding `f"{prefix}{topic_id}"` during topic cleanup.

2. **Per-Topic Concurrency Isolation**:
   - Assign each topic its own watcher task, `asyncio.Event`, monitor lock, and callback lock.
   - Use adaptive polling intervals driven by `asyncio.wait_for(event.wait(), timeout=interval)` (fast when running, slower when idle/waiting/exited) instead of a fixed global `sleep`.

3. **Telegram Authorization & Callback Security**:
   - Authorize **every** handler and inline callback against both `ALLOWED_USER_ID` and `ALLOWED_CHAT_ID`.
   - Bind inline buttons to `<ns>|<action>|<topic_id>|<nonce>|<arg>` and reject callbacks if:
     - user or chat does not match,
     - `topic_id != message_thread_id`,
     - `nonce` does not match the topic's current `ui_nonce`.
   - Rotate `ui_nonce` **before** executing destructive or restart actions (blocks double-click replay races).
   - Attach a token-redacting `logging.Filter` to root and HTTP loggers so bot tokens never appear in logs.

4. **Honest Native Topic Lifecycle Handling**:
   - Handle the service messages Telegram Bot API actually provides (`forum_topic_closed`, `forum_topic_reopened`, `forum_topic_edited`, `forum_topic_created`).
   - Do **not** assume Telegram sends `forum_topic_deleted` or provides `getForumTopics`. See [references/telegram-api-limits.md](references/telegram-api-limits.md).
   - Flag `Message thread not found` errors passively for audit — never auto-kill live `tmux` sessions on ambiguous API errors.
   - Provide an `/orphans` audit command with explicit one-tap cleanup buttons scoped strictly to owned sessions.

5. **Atomic State Persistence & Safe Restarts**:
   - Write `state.json` atomically (`mkstemp` in same directory → `flush` → `fsync` → `os.replace`).
   - Guard `post_shutdown()` with a `self._state_loaded` flag so a failed startup (e.g. network timeout during `get_me()`) never overwrites `state.json` with empty state.
   - Restart **only** the bot's own process/tmux session during deploy; back up `state.json` first and verify startup health before finishing. See [references/security-checklist.md](references/security-checklist.md).

6. **Responsive UX Essentials**:
   - Register bot commands automatically via `set_my_commands(..., scope=BotCommandScopeChat(chat_id))` in `post_init()`.
   - Strip `@botname` suffixes before routing forwarded slash commands in groups.
   - Enable `concurrent_updates(True)` with explicit HTTP timeouts so slow CLI commands never stall quick `/esc` or `/ctrl_c` interrupts.
   - Send an instant lightweight acknowledgement bubble and edit/replace it on completion.
   - Always terminate timed-out or cancelled subprocesses (`proc.kill()` + `await proc.communicate()`).

## Included Read-Only Audit Script

[scripts/orphan_audit.py](scripts/orphan_audit.py) compares `state.json` against live owned `tmux` sessions without modifying files, killing sessions, or touching the network. It invokes only `tmux list-sessions -F "#{session_name}"` (`shell=False`, 10s timeout) and explicitly reports `tmux_status` (`ok`, `no_server`, `unavailable`, or `error`).

### Usage Examples

```bash
# Human-readable audit
python3 scripts/orphan_audit.py --state state.json --prefix tgorch_

# Structured JSON output (for CI or bot diagnostics)
python3 scripts/orphan_audit.py --state state.json --prefix tgorch_ --json
```

### Expected Inputs & Outputs

- **Inputs**:
  - `--state`: path to a regular JSON file (capped by `--max-state-bytes`, default `5 MiB`) with a top-level `topics` object or array. Expected per-topic keys:
    - `topic_id` (positive integer, unique)
    - `tmux_session` (string matching `<prefix><topic_id>`)
    - `topic_closed` (optional boolean)
    - `topic_missing_suspected` (optional boolean; alias `suspected_missing` also accepted)
  - `--prefix`: session ownership prefix matching `\A[A-Za-z0-9][A-Za-z0-9_-]{1,31}\Z` (default: `tgorch_`). **Always end with a delimiter like `_` or `-`** so `--prefix bot` cannot match unrelated sessions like `bot2_1`.
- **Output (`--json`)**:
  ```json
  {
    "prefix": "tgorch_",
    "tmux_status": "ok",
    "tmux_detail": "",
    "owned_live_count": 1,
    "orphan_tmux_sessions": [],
    "missing_tmux_topics": [],
    "closed_topics": [],
    "suspected_missing_topics": [],
    "invalid_bindings": []
  }
  ```
- **Exit codes**: `0` when audit completes (`ok` or `no_server`); `1` when `tmux` is `unavailable` or errors/times out; `2` on invalid CLI args, missing/oversized file, or malformed JSON.

## Limitations & Failure Scenarios

- **Bot API 8.2 blind spots**: Deleted topics cannot be detected automatically because HTTP Bot API lacks `forum_topic_deleted` and `getForumTopics`. Manual/button-confirmed cleanup via `/orphans` is mandatory for safety.
- **No per-topic popup menus**: `set_my_commands` applies per chat, not per `message_thread_id`.
- **Single-host `tmux` scope**: `orphan_audit.py` inspects the local user's default `tmux` server only (it does not audit remote hosts or custom `-L` sockets unless invoked in that environment).
- **Read-only by design**: Cleanup, restart, and session termination are intentionally excluded from `orphan_audit.py` and must always remain explicit opt-in actions in your bot layer.

## Verification Checklist

- Non-owned tmux sessions (outside prefix) are refused by every tmux method and excluded from orphan reports.
- Unauthorized user/chat, wrong topic thread, and stale nonce callbacks are all rejected.
- Startup failure before `state.load()` leaves `state.json` untouched on shutdown.
- `forum_topic_closed` / `forum_topic_reopened` update dashboard counts without duplicate notifications or killing unrelated sessions.
- Subprocess timeout kills the child process cleanly (no zombies).
- Logs contain zero bot token substrings.

## License

MIT License — see bundled [LICENSE](LICENSE).
