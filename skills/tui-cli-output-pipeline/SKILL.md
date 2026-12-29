---
name: tui-cli-output-pipeline
description: Design and implement a 4-layer CLI/TUI output processing pipeline that transforms noisy interactive AI coding CLI output (Antigravity/Agy, OpenAI Codex, OpenCode, Shell) into clean, deduplicated, structured chat notifications for Telegram, Slack, Discord, or dashboards. Use when building a remote CLI bot, log notifier, or terminal wrapper that must suppress spinners, redraws, banners, and internal reasoning without hiding real errors or causing premature completion.
license: MIT
compatibility: Python 3.11+ (stdlib only for included helper script; no external packages or network access required). Works with any messaging API (Telegram Bot API, Slack, Discord, webhooks).
metadata:
  author: hsanmz
  version: "1.0.0"
  category: developer-tools
  source_repo: https://github.com/hsanmz/remote-terminal-telegram
---

# TUI / CLI Output Pipeline

Turn raw interactive terminal captures into structured, human-readable notifications instead of forwarding noisy TUI spam to chat apps. This skill is fully standalone and works without cloning any specific bot repository.

## Prerequisites

- **Design / blueprint usage**: Any AI coding agent supporting `SKILL.md` (no extra runtime dependencies).
- **Helper script usage**: Python 3.11+ standard library only (no `pip install`, no network calls, no subprocesses, no file writes).

## Core Principle

**Never forward raw terminal output directly to a chat channel.** Separate observation, parsing, stateful deduplication, and formatting into four strict layers with isolated per-session state.

```text
tmux / PTY / CLI stdout
  -> 1. Observation   (read-only snapshot + command + path + stability hash)
  -> 2. Parsing       (provider-aware structured JSON or TUI state adapter)
  -> 3. Processing    (per-session buffer, anti-premature completion, SHA-256 dedupe, retry backoff)
  -> 4. Formatting    (unified notification contract, safe escaping, message splitting)
  -> Messaging API    (Telegram / Slack / Discord / webhook)
```

## Workflow

1. **Isolate state per session.**
   Create one output buffer, parser state, lock, and status message pointer per session/topic ID. Never share global mutable buffers across concurrent sessions.

2. **Build Layer 1 — Observation (`terminal_observer`).**
   - Capture plain text only (e.g. `tmux capture-pane -p -S -N`, no ANSI color flags when avoidable).
   - Also capture `pane_current_command` and `pane_current_path` so you know whether a CLI is still running or exited back to a shell.
   - Hash each normalized snapshot and track consecutive unchanged captures for stability detection — **never** emit a "completed" notification just because output stopped changing for a few seconds.

3. **Build Layer 2 — Provider-Aware Parsing (`cli_output_parser`).**
   - Prefer **official structured output** (`json` / `stream-json`) when verified by the CLI's own `--help`. Do not invent flags or assume schemas.
   - Fall back to provider-specific TUI adapters only where structured output is unavailable. See [references/provider-patterns.md](references/provider-patterns.md) for verified patterns across Agy, Codex, OpenCode, and Shell.
   - Strip visual chrome (ANSI/OSC/DCS escapes, box borders, logos, spinners, status bars, MOTD banners) and internal reasoning blocks (`Thought`, `Thinking`).
   - Keep **evidence only**: real error lines, warnings, exit codes, explicit test/build summaries, and explicitly reported changed file paths.
   - Validate working directories before resuming sessions — use the live pane path (`pane_current_path`) as source of truth and reject stale cross-OS paths (e.g. `/C:/...` on Linux).

4. **Build Layer 3 — Stateful Processing & Deduplication (`output_processor`).**
   - **Prevent premature completion**:
     - If a tool call ran during the turn, wait for a real post-tool final response or confirmed idle prompt + no active spinner/processing marker.
     - An interactive approval prompt or startup update menu is `waiting`, never `completed`.
     - A minor failing shell command inside an agent turn must not trigger a final failure report if the agent is still continuing the turn.
   - **Deduplicate by semantic outcome**:
     - Hash `(kind, provider, normalized_body_or_prompt, errors)` with SHA-256 (truncated to 16 hex chars).
     - Exclude echoed prompts from the hash key when body text exists, otherwise a prompt scrolling off-screen after turn reset triggers duplicate final notifications.
   - **Lock modal panels**:
     - Track a stable modal header key (ignoring ticking countdown timers like `3m 33s -> 3m 34s`) so open CLI modals never spam notification loops.
   - **Track progress & stalls separately**:
     - Maintain one editable `status_message_id` for `running` / `stalled` updates (heartbeat throttle).
     - Delete or replace the temporary running bubble once the final outcome arrives.
   - **Retry safely**:
     - Apply bounded exponential backoff on delivery failures without changing the semantic fingerprint.

5. **Build Layer 4 — Unified Formatting (`output_formatter`).**
   - Route **all** providers through one notification contract (`success`, `failed`, `waiting`, `running`, `stalled`, `interrupted`, `exited`). See [references/notification-contract.md](references/notification-contract.md).
   - Never fabricate file edits, test counts, build results, or root causes. Omit optional sections when evidence is absent.
   - Escape dynamic text for Telegram HTML (or Slack mrkdwn / Discord markdown) before sending; convert inline `` `code` `` and fenced code blocks cleanly; keep a plain-text fallback on entity parse errors.
   - Split long messages safely under API limits (e.g. `<= 3500` chars for Telegram's 4096-char ceiling) while keeping code blocks balanced.

## State Separation Matrix (Anti-Confusion Rules)

| Situation | Required Classification | Must NEVER Be Treated As |
| --- | --- | --- |
| Spinner or `Generating...` visible | `running` | `completed` |
| Approval prompt or startup menu (`enter continue · esc skip`) | `waiting` | `completed` or `running` loop |
| Output unchanged past stall threshold while CLI is still alive | `stalled` | `failed` or `exited` |
| Repeated identical terminal snapshot after a turn finished | *(no new message — deduped)* | new progress or second final report |
| No test/build/exit evidence in output | omit verification section (`verified=False`) | "tests passed" or "build succeeded" |

## Included Helper Script

[scripts/cli_noise_filter.py](scripts/cli_noise_filter.py) is a standalone, zero-dependency Python helper that strips ANSI/OSC/DCS escapes (linear-time, safe on unclosed sequences), drops chrome/spinners/MOTD/thought blocks without stripping Markdown `- bullet` lists, extracts error lines, detects real approval prompts while ignoring `auto-approved` banners, emits a conservative `state_hint`, and computes a deterministic SHA-256[:16] fingerprint.

### Usage Examples

```bash
# Run built-in realistic demo
python3 scripts/cli_noise_filter.py --demo

# Pipe a terminal snapshot and get structured JSON (bounded to 2 MiB by default)
cat captured_pane.txt | python3 scripts/cli_noise_filter.py --json --cli AGY --kind output_available
```

### Expected Inputs & Outputs

- **Input**: UTF-8 terminal snapshot via `stdin` (capped by `--max-bytes`, default `2097152`), or `--demo`.
- **Output (`--json`)**:
  ```json
  {
    "body": "- Updated config.py\n- 12 passed in 0.4s\nError: missing optional dependency foo",
    "errors": ["Error: missing optional dependency foo"],
    "waiting_approval": false,
    "state_hint": "error_detected",
    "dropped_noise_lines": 7,
    "fingerprint": "eef52fb062202b1f"
  }
  ```
- **Exit codes**: `0` on success; `2` on invalid arguments or stdin exceeding `--max-bytes`.

## Limitations & Failure Scenarios

- **TUI heuristics drift**: Upstream CLI updates (e.g., new spinner glyphs, box styles, or status-bar wording) can bypass regex filters until patterns are updated. Prefer official JSON streams when available.
- **Line-filter scope**: `cli_noise_filter.py` is intentionally stateless — it does **not** track multi-turn buffers, modal countdown locks, or confirm semantic completion. Always pair it with Layer 3 stateful tracking in production.
- **Thought block boundary heuristic**: Unindented text ends a `▸ Thought` block; deeply indented real output directly after a blank line inside a thought block could be skipped until the next unindented line.
- **No semantic exit code**: Without a PTY/exit-code signal or official CLI completion event, TUI idle detection remains heuristic.

## Verification Checklist

Write fixture-based tests covering:
- Startup banners, logos, MOTD, and TUI redraws produce **zero** notifications.
- Tool execution followed by final answer emits **one** final notification (no premature completion).
- Repeated polling snapshots produce **one** message (semantic dedupe holds after scroll-off).
- Approval prompts and update menus emit `waiting`, never `completed`, and keep action buttons intact.
- Banner text containing `auto-approved` does not falsely trigger `waiting`.
- Real errors, HTML special characters (`<`, `>`, `&`), Markdown `- bullet` lists, and long code blocks survive intact.
- Two concurrent sessions never leak buffers, prompts, or outputs into each other.

## License

MIT License — see bundled [LICENSE](LICENSE).
