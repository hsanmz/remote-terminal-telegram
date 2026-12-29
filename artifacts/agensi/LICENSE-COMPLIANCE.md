# License Compliance Audit — Agensi.io Skill Packages

**Repository:** `remote-terminal-telegram`  
**Branch:** `feat/agensi-skills`  
**Date:** 2026-12-30

## 1. Root Repository License

- **File:** `LICENSE` (unchanged)
- **License:** MIT License
- **Copyright:** `Copyright (c) 2026 hsanmz`
- **Commercial redistribution / sale:** Permitted by MIT License, provided copyright and permission notices are included in all copies or substantial portions.

## 2. Third-Party Dependency Licenses (Verified from Installed Metadata)

| Package | Installed Version | License | Bundled in Skill ZIPs? |
| --- | --- | --- | --- |
| `python-telegram-bot` | `21.10` | `LGPL-3.0-only` | **No** |
| `python-dotenv` | `1.0.1` | `BSD-3-Clause` | **No** |
| `httpx` | `0.29.0` | `BSD-3-Clause` | **No** |
| `httpcore` | `1.0.9` | `BSD-3-Clause` | **No** |
| `anyio` | `4.16.0` | `MIT` | **No** |

> Important nuance: While the root repository declares `MIT` in `pyproject.toml`, `python-telegram-bot` carries its own **`LGPL-3.0-only`** license. Neither skill package bundles or imports any third-party library — both helper scripts rely solely on the Python standard library — so the skill ZIPs themselves remain cleanly distributable under MIT. Downstream users who build a bot with `python-telegram-bot` are notified of its `LGPL-3.0-only` license inside `skills/telegram-tmux-orchestrator/SKILL.md` and `skills/README.md`.

## 3. Per-Product Compliance Findings

### Product 1: `tui-cli-output-pipeline`
- `SKILL.md` frontmatter declares `license: MIT` and `metadata.author: hsanmz`.
- Bundled `tui-cli-output-pipeline/LICENSE` matches root `LICENSE` byte-for-byte.
- Zero third-party code bundled; `scripts/cli_noise_filter.py` uses Python stdlib only.
- **Finding:** **COMPLIANT** for commercial distribution under MIT.

### Product 2: `telegram-tmux-orchestrator`
- `SKILL.md` frontmatter declares `license: MIT` and `metadata.author: hsanmz`.
- Bundled `telegram-tmux-orchestrator/LICENSE` matches root `LICENSE` byte-for-byte.
- Zero third-party code bundled; `scripts/orphan_audit.py` uses Python stdlib + local `tmux` binary invocation only.
- Explicitly documents `python-telegram-bot` (`LGPL-3.0-only`), `python-dotenv`, and `httpx` (`BSD-3-Clause`) as separate external dependencies if the buyer builds a full bot.
- **Finding:** **COMPLIANT** for commercial distribution under MIT.
