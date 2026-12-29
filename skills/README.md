# Agensi.io Skill Packages (`feat/agensi-skills`)

Standalone, Agent Skills spec-compliant `SKILL.md` packages extracted from **Remote Terminal Telegram**, ready to zip and list on [Agensi.io](https://www.agensi.io/sell) or install directly into Claude Code, Cursor, Copilot, Codex, OpenCode, or Antigravity.

## Packages

| Skill | Suggested Price | What It Solves | Helper Script |
| --- | --- | --- | --- |
| [`tui-cli-output-pipeline`](./tui-cli-output-pipeline/SKILL.md) | **$9–$15** | 4-layer architecture for turning noisy interactive AI CLI output (Agy, Codex, OpenCode, Shell) into clean, deduplicated, structured notifications without raw TUI spam, leaked reasoning, or premature completion. | `scripts/cli_noise_filter.py` (stdlib only) |
| [`telegram-tmux-orchestrator`](./telegram-tmux-orchestrator/SKILL.md) | **$9–$15** | Blueprint for mapping Telegram Forum Topics 1:1 to owned `tmux` sessions safely: prefix ownership guards, Bot API 8.2 lifecycle limits, nonce-protected callbacks, atomic state writes, and zero-downtime restarts. | `scripts/orphan_audit.py` (stdlib only, read-only) |

> **Bundle idea:** You can list each skill individually ($9–$12) and optionally add a combined listing later if buyers request both together.

## Validate Before Packaging

```bash
python3 skills/validate_skills.py
python3 skills/tui-cli-output-pipeline/scripts/cli_noise_filter.py --demo
```

## Package as `.zip` for Agensi.io

Upload each folder **separately** so the root folder name inside the archive matches `name` in `SKILL.md`:

```bash
cd skills
zip -r tui-cli-output-pipeline.zip tui-cli-output-pipeline -x "*/__pycache__/*"
zip -r telegram-tmux-orchestrator.zip telegram-tmux-orchestrator -x "*/__pycache__/*"
```

## Ready-to-Use Listing Copy

### Listing 1: `tui-cli-output-pipeline`
- **Title:** TUI & AI CLI Output Pipeline — Clean Chat Notifications Without Spam
- **Short Summary:** Build a 4-layer output processor for interactive AI CLIs (Antigravity/Agy, Codex, OpenCode, Shell) that suppresses spinners, TUI redraws, banners, and internal reasoning while preserving real errors, changed files, and verified test results.
- **Best For:** Developers building Telegram/Slack/Discord coding-agent bots, remote terminal wrappers, or automated build notifiers.

### Listing 2: `telegram-tmux-orchestrator`
- **Title:** Telegram Forum Topic ↔ tmux Orchestrator (Secure 1:1 Blueprint)
- **Short Summary:** Architect a locked-down Telegram bot that maps Forum Topics 1:1 to owned `tmux` sessions with prefix ownership validation, honest Bot API 8.2 lifecycle handling, nonce-protected inline buttons, atomic JSON persistence, and safe restarts.
- **Best For:** Engineers self-hosting remote coding CLIs or dev terminals from Telegram without risking unrelated sessions or wiping state.

## Upload Steps on Agensi.io
1. Open [agensi.io/sell](https://www.agensi.io/sell) and sign in.
2. Upload each `.zip` package (`SKILL.md` + `references/` + `scripts/`).
3. Review the automated security scan result (both helper scripts are stdlib-only, read-only, and make no network calls).
4. Set your price (or free), publish, and save your affiliate link (per Agensi's terms: 70% standard share / 90% via your affiliate link for new signups).
