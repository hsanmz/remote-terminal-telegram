---
name: telegram-tmux-orchestrator
description: Architect a secure, isolated Telegram Forum Topic to tmux session orchestrator using python-telegram-bot, strict session-prefix ownership, native topic lifecycle handling, orphan auditing, stale-callback nonce guards, atomic JSON persistence, and zero-downtime restarts. Use when building or hardening a Telegram bot that controls local terminals, dev servers, or AI coding CLIs remotely.
license: MIT
compatibility: Linux/WSL2, Python 3.11+, tmux, python-telegram-bot 21.x (Bot API 8.2+). Helper script uses Python stdlib + tmux only.
metadata:
  author: hsanmz
  version: "1.0.0"
  category: devops
  source_repo: https://github.com/hsanmz/remote-terminal-telegram
---

# Telegram ↔ tmux Orchestrator

Build a reliable, locked-down remote terminal bot where every Telegram Forum Topic maps 1:1 to a single owned `tmux` session — without ever touching unrelated user sessions or losing state on restart.

## Core Architecture

1. **Strict 1:1 Binding**:
   - Map `topic_id` (`message_thread_id`) → `<prefix><topic_id>` (e.g. `tgorch_101`).
   - Validate ownership on **every** tmux operation (`create`, `kill`, `respawn`, `send_text`, `send_key`, `capture_output`, `pane_command`, `pane_path`).
   - Never run commands against any session outside the configured prefix.

2. **Per-Topic Concurrency Isolation**:
   - Assign each topic its own watcher task, `asyncio.Event`, monitor lock, and callback lock.
   - Use adaptive polling intervals driven by `asyncio.wait_for(event.wait(), timeout=interval)` (fast when running, slower when idle/waiting/exited) instead of a fixed global `sleep`.

3. **Telegram Authorization & Callback Security**:
   - Authorize **every** handler and inline callback against both `ALLOWED_USER_ID` and `ALLOWED_CHAT_ID`.
   - Bind inline buttons to `<ns>|<action>|<topic_id>|<nonce>|<arg>` and reject callbacks if:
     - user or chat does not match,
     - `topic_id != message_thread_id`,
     - `nonce` does not match the topic's current `ui_nonce`.
   - Rotate `ui_nonce` before executing destructive or restart actions (prevents double-click races).
   - Attach a token-redacting `logging.Filter` to root and HTTP loggers so bot tokens never appear in logs.

4. **Honest Native Topic Lifecycle Handling**:
   - Handle the service messages Telegram Bot API actually provides (`forum_topic_closed`, `forum_topic_reopened`, `forum_topic_edited`, `forum_topic_created`).
   - Do **not** assume Telegram sends `forum_topic_deleted` or provides `getForumTopics`. See [references/telegram-api-limits.md](references/telegram-api-limits.md).
   - Flag `Message thread not found` errors passively for audit — never auto-kill live `tmux` sessions on ambiguous API errors.
   - Provide an `/orphans` audit command with explicit one-tap cleanup buttons scoped strictly to owned sessions.

5. **Atomic State Persistence & Safe Restarts**:
   - Write `state.json` atomically (`mkstemp` in same directory → `fsync` → `os.replace`).
   - Guard `post_shutdown()` with a `self._state_loaded` flag so a failed startup (e.g. network timeout during `get_me()`) never overwrites `state.json` with empty state.
   - Restart **only** the bot's own process/tmux session during deploy; back up `state.json` first and verify startup health before finishing. See [references/security-checklist.md](references/security-checklist.md).

6. **Responsive UX Essentials**:
   - Register bot commands automatically via `set_my_commands(..., scope=BotCommandScopeChat(chat_id))` in `post_init()`.
   - Strip `@botname` suffixes before routing forwarded slash commands in groups.
   - Enable `concurrent_updates(True)` with explicit HTTP timeouts so slow CLI commands never stall quick `/esc` or `/ctrl_c` interrupts.
   - Send an instant lightweight acknowledgement bubble and edit/replace it on completion.
   - Always terminate timed-out or cancelled subprocesses (`proc.kill()` + `await proc.communicate()`).

## Included Read-Only Audit Script

Run [scripts/orphan_audit.py](scripts/orphan_audit.py) to compare `state.json` against live owned `tmux` sessions without mutating or killing anything:

```bash
python3 scripts/orphan_audit.py --state state.json --prefix tgorch_
python3 scripts/orphan_audit.py --state state.json --prefix tgorch_ --json
```

## Verification Checklist

- Non-owned tmux sessions (outside prefix) are refused by every tmux method and excluded from orphan reports.
- Unauthorized user/chat, wrong topic thread, and stale nonce callbacks are all rejected.
- Startup failure before `state.load()` leaves `state.json` untouched on shutdown.
- `forum_topic_closed` / `forum_topic_reopened` update dashboard counts without duplicate notifications or killing unrelated sessions.
- Subprocess timeout kills the child process cleanly (no zombies).
- Logs contain zero bot token substrings.
