# Security & Reliability Checklist

Use this checklist before exposing any Telegram-to-tmux bot to daily use.

## 1. Session Ownership
- Require a dedicated prefix (default `tgorch_`) and verify `session_name.startswith(prefix)` AND exact binding `session_name == f"{prefix}{topic_id}"`.
- Enforce ownership inside every wrapper method (`create`, `kill`, `respawn`, `send_text`, `send_key`, `capture_output`, `pane_command`, `pane_path`), not only `kill_session`.
- Keep orphan audits read-only by default; require explicit user confirmation or button click to kill anything.

## 2. Authorization & Callback Protection
- Check `from_user.id == ALLOWED_USER_ID` and `chat.id == ALLOWED_CHAT_ID` on every command, message, service event, and callback query.
- Encode callbacks with a per-topic `ui_nonce` and `topic_id`; validate both plus `query.message.message_thread_id == topic_id`.
- Rotate `ui_nonce` **before** launching a process restart or destructive action to block double-clicks.
- Hold a per-topic callback lock around state mutations.

## 3. Secrets & Log Safety
- Store `BOT_TOKEN` in `.env` with `chmod 600`; ignore `.env` in `.gitignore`.
- Attach a regex redaction filter (masking `bot<digits>:<token>` and literal `BOT_TOKEN`) to the root logger, `telegram`, `httpx`, and `httpcore`.
- HTML-escape all dynamic user/directory/topic names when using `ParseMode.HTML`.

## 4. Subprocess & Async Safety
- Always pass argument lists (`create_subprocess_exec`), never `shell=True`, for `tmux` and CLI invocations.
- On `asyncio.TimeoutError` or `asyncio.CancelledError`, kill the child process (`proc.kill()`), swallow `ProcessLookupError`, and await `proc.communicate()` to avoid zombie processes.
- Cancel background watcher, dashboard, and quota tasks cleanly in `post_shutdown()`.

## 5. Persistence & Deploy Safety
- Use atomic writes (`tempfile.mkstemp` in target dir → `write` → `flush` → `os.fsync` → `os.replace`).
- Gate `post_shutdown()` saves on `self._state_loaded` so an early boot failure never wipes `state.json`.
- Deploy script sequence:
  1. `python -m compileall`
  2. `pytest`
  3. Backup `state.json` (retain last 10)
  4. Restart **only** the bot session (never kill owned `tgorch_*` sessions)
  5. Verify startup log contains `Application started`
  6. Restore backup `state.json` if startup health check fails
- Optionally configure a dead-man's-switch heartbeat URL (`HEALTHCHECK_URL`) for silent-hang detection.
