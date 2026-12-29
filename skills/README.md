# Agensi.io Skill Packages (`feat/agensi-skills`)

Standalone, Agent Skills spec-compliant `SKILL.md` packages extracted from **Remote Terminal Telegram**, ready to zip and submit to [Agensi.io](https://www.agensi.io/sell) or install into agents that support `SKILL.md`.

## Products

| Product | Folder | Suggested Price | Helper Script |
| --- | --- | --- | --- |
| **TUI & AI CLI Output Pipeline** | [`tui-cli-output-pipeline`](./tui-cli-output-pipeline/SKILL.md) | **$9.99–$14.99** | `scripts/cli_noise_filter.py` (stdlib only, no subprocess/network/writes) |
| **Telegram Forum Topic ↔ tmux Orchestrator** | [`telegram-tmux-orchestrator`](./telegram-tmux-orchestrator/SKILL.md) | **$9.99–$14.99** | `scripts/orphan_audit.py` (stdlib only, read-only `tmux list-sessions`) |

## Listing Copy

### Product 1: `tui-cli-output-pipeline`
- **Title:** TUI & AI CLI Output Pipeline — Clean Chat Notifications Without Spam
- **Short Description:** Build a 4-layer output processor for interactive AI CLIs (Antigravity/Agy, Codex, OpenCode, Shell) that suppresses spinners, redraws, banners, and internal reasoning while preserving real errors and verified evidence.
- **Long Description:** Forwarding raw `tmux capture-pane` text into chat apps turns useful agent runs into unreadable walls of spinners, logos, box borders, and thought blocks. This standalone skill gives your AI coding agent a proven 4-layer architecture (Observation → Provider-Aware Parsing → Stateful Deduplication → Unified Formatting), verified noise/evidence patterns for Agy, Codex, OpenCode, and Shell, an anti-confusion state matrix, and a zero-dependency Python helper script (`cli_noise_filter.py`) for ANSI stripping, conservative state hints, and SHA-256 semantic deduplication.
- **Key Benefits:**
  - Stops raw TUI redraw spam and leaked chain-of-thought blocks.
  - Prevents premature "completed" alerts during tool calls, approval prompts, or stalls.
  - Keeps real errors, Markdown bullets, changed file paths, and exact test results intact.
  - Works with Telegram, Slack, Discord, webhooks, or custom dashboards.
- **Target Users:** Developers building remote coding-agent bots, terminal-to-chat bridges, or automated build/CLI notifiers.
- **Requirements:** Any agent supporting `SKILL.md`; Python 3.11+ stdlib only to run the included helper script.
- **Suggested Price:** `$9.99–$14.99` (or free lead magnet).

### Product 2: `telegram-tmux-orchestrator`
- **Title:** Telegram Forum Topic ↔ tmux Orchestrator — Secure 1:1 Blueprint
- **Short Description:** Architect a locked-down Telegram bot that maps Forum Topics 1:1 to owned `tmux` sessions with prefix ownership guards, honest Bot API 8.2 limits, nonce-protected callbacks, atomic JSON persistence, and safe restarts.
- **Long Description:** Controlling live terminals from Telegram breaks easily when bots ignore prefix ownership, assume non-existent Bot API events, or wipe state during startup timeouts. This standalone skill documents the complete security and lifecycle blueprint: strict 1:1 `topic_id` ↔ `<prefix><topic_id>` binding, per-topic concurrency locks, callback replay/nonce protection, verified Telegram Bot API 8.2 limitations (no `forum_topic_deleted`, no `getForumTopics`), atomic state persistence, safe deploy sequencing, and a read-only `orphan_audit.py` script that detects mismatches without ever killing sessions.
- **Key Benefits:**
  - Prevents accidental commands or kills against unrelated `tmux` sessions.
  - Protects inline buttons against unauthorized chats, wrong topics, and double-click replay.
  - Handles Telegram Bot API 8.2 limitations honestly with safe audit-first recovery.
  - Includes a zero-dependency, read-only orphan audit script with explicit `tmux_status` reporting.
- **Target Users:** Engineers self-hosting remote AI coding CLIs, dev servers, or terminal workspaces controlled via Telegram.
- **Requirements:** Any agent supporting `SKILL.md`; Python 3.11+ and `tmux` to run `orphan_audit.py`; `python-telegram-bot` 21.x (LGPL-3.0-only, installed separately by your app) if building the full bot.
- **Suggested Price:** `$9.99–$14.99`.

## Validate & Package

```bash
# 1. Validate spec compliance, links, scripts, and packaging hygiene
python3 -B skills/validate_skills.py

# 2. Build clean distributable ZIPs in dist/ with normalized POSIX permissions
python3 -B -c "
import pathlib, zipfile
dist = pathlib.Path('dist'); dist.mkdir(exist_ok=True)
for name in ('tui-cli-output-pipeline', 'telegram-tmux-orchestrator'):
    src = pathlib.Path('skills') / name
    with zipfile.ZipFile(dist / f'{name}.zip', 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(src.rglob('*')):
            if p.is_file() and '__pycache__' not in p.parts and p.suffix != '.pyc':
                zi = zipfile.ZipInfo(str(p.relative_to('skills')))
                mode = 0o755 if p.suffix == '.py' else 0o644
                zi.external_attr = (0o100000 | mode) << 16
                zf.writestr(zi, p.read_bytes(), compress_type=zipfile.ZIP_DEFLATED)
"
```

Verify archives contain only the expected root folder (`tui-cli-output-pipeline/` or `telegram-tmux-orchestrator/`), `SKILL.md`, `LICENSE`, `references/`, and `scripts/` — with zero `.env`, `state.json`, logs, or `__pycache__`.

## Licensing Note

Both standalone skill packages are distributed under the **MIT License** (`Copyright (c) 2026 hsanmz`), with a bundled `LICENSE` file in each archive. Third-party dependencies referenced in documentation (such as `python-telegram-bot`, LGPL-3.0-only) are **not** bundled inside these packages.
