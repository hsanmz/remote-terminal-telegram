# Agensi.io Ready-to-Paste Listing Content

## Product 1: `tui-cli-output-pipeline`

- **Archive:** `dist/tui-cli-output-pipeline.zip` (`14149` bytes)
- **Suggested Price:** **$9.99–$14.99**
- **License:** MIT (bundled `LICENSE`)
- **Listing Title:** `TUI & AI CLI Output Pipeline — Clean Chat Notifications Without Spam`
- **Short Description:**  
  Build a 4-layer output processor for interactive AI CLIs (Antigravity/Agy, Codex, OpenCode, Shell) that suppresses spinners, TUI redraws, banners, and internal reasoning while preserving real errors, Markdown lists, and verified evidence.
- **Long Description:**  
  Forwarding raw `tmux capture-pane` text into Telegram, Slack, or Discord turns productive coding-agent sessions into unreadable walls of spinners, logos, box borders, and thought blocks. This standalone `SKILL.md` package gives your AI coding agent a proven 4-layer architecture (**Observation → Provider-Aware Parsing → Stateful Deduplication → Unified Formatting**), verified noise and evidence patterns for Agy, Codex, OpenCode, and Shell, an anti-confusion state matrix (preventing premature completion during tool calls, approval prompts, or stalls), and a zero-dependency Python helper script (`cli_noise_filter.py`) featuring bounded stdin, linear-time ANSI/OSC/DCS/C1 stripping, conservative state hints, and collision-free canonical JSON SHA-256 deduplication.
- **Key Benefits:**
  - Eliminates TUI redraw spam and leaked chain-of-thought blocks.
  - Prevents premature "completed" alerts during tool calls, approval prompts, and stalls.
  - Preserves real errors, Markdown bullets/rules, changed files, and exact test results.
  - Works with any messaging API (Telegram, Slack, Discord, webhooks, dashboards).
- **Target Users:** Developers building remote coding-agent bots, terminal-to-chat bridges, or automated build/CLI notifiers.
- **Requirements:** Any agent supporting `SKILL.md`; Python 3.11+ stdlib only for `scripts/cli_noise_filter.py` (no `pip install`, no network calls).

---

## Product 2: `telegram-tmux-orchestrator`

- **Archive:** `dist/telegram-tmux-orchestrator.zip` (`10685` bytes)
- **Suggested Price:** **$9.99–$14.99**
- **License:** MIT (bundled `LICENSE`; note that external `python-telegram-bot` is LGPL-3.0-only and NOT bundled)
- **Listing Title:** `Telegram Forum Topic ↔ tmux Orchestrator — Secure 1:1 Blueprint`
- **Short Description:**  
  Architect a locked-down Telegram bot that maps Forum Topics 1:1 to owned `tmux` sessions with prefix ownership guards, honest Bot API 8.2 limits, nonce-protected callbacks, atomic JSON persistence, and safe restarts.
- **Long Description:**  
  Remote terminal bots fail fast when they ignore session ownership prefixes, assume non-existent Telegram delete events, or overwrite state files during startup timeouts. This standalone `SKILL.md` blueprint covers the full security and lifecycle design: strict 1:1 `topic_id` ↔ `<prefix><topic_id>` binding, per-topic concurrency locks, nonce-based inline-button replay protection, verified Telegram Bot API 8.2 limitations (no `forum_topic_deleted`, no `getForumTopics`, no per-topic `set_my_commands`), atomic state persistence, safe deploy sequencing, and a read-only `orphan_audit.py` script that audits `state.json` against live owned `tmux` sessions with explicit `tmux_status` reporting and zero destructive operations.
- **Key Benefits:**
  - Protects unrelated `tmux` sessions from accidental commands or kills.
  - Blocks unauthorized users/chats, cross-topic actions, and double-click replay on inline buttons.
  - Handles Bot API 8.2 lifecycle blind spots honestly with audit-first recovery.
  - Includes a stdlib-only, read-only `orphan_audit.py` script with bounded reads and schema checks.
- **Target Users:** Engineers self-hosting remote AI coding CLIs, dev servers, or persistent terminal workspaces from Telegram.
- **Requirements:** Any agent supporting `SKILL.md`; Python 3.11+ and `tmux` for `scripts/orphan_audit.py`; `python-telegram-bot` 21.x (`LGPL-3.0-only`, installed separately) if implementing the full bot.
