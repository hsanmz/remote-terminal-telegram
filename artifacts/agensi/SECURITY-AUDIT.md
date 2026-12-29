# Security Audit — Agensi.io Skill Packages

**Branch:** `feat/agensi-skills`  
**Date:** 2026-12-30  
**Scope:** `skills/tui-cli-output-pipeline/scripts/cli_noise_filter.py`, `skills/telegram-tmux-orchestrator/scripts/orphan_audit.py`, `skills/validate_skills.py`, and `dist/*.zip`.

## 1. `cli_noise_filter.py`

| Check | Result | Evidence |
| --- | --- | --- |
| External dependencies | PASS | Stdlib only (`argparse`, `hashlib`, `json`, `re`, `sys`). |
| Network / telemetry / tracking | PASS | AST test verifies zero imports from `socket`, `urllib`, `http`, `requests`, `httpx`. |
| Subprocess execution | PASS | AST test verifies zero `subprocess` or `os` imports. |
| File writes / env access | PASS | No `os`, `pathlib`, `shutil`, or `open()` calls; reads `stdin` only. |
| Hardcoded paths / secrets | PASS | None; secret scan returned `SECRET_SCAN_CLEAN`. |
| DoS / oversized input | PASS | `read_bounded_stdin()` enforces `--max-bytes` (default `2 MiB`), exiting `2` on overflow. |
| ReDoS on unclosed escapes | PASS | `_strip_delimited_escape()` scans OSC/DCS linearly (supports 7-bit & 8-bit ST `\x9c`); benchmark test processes 200 KB unclosed DCS in `< 1.0s`. |
| C1 8-bit control sanitization | PASS | `CSI_ESC_RE` strips `\x9b...` and `CONTROL_RE` strips `\x7f-\x9f`. |
| Determinism & collision resistance | PASS | `semantic_fingerprint()` encodes canonical JSON array before SHA-256[:16]; collision test (`"B|C","D"` vs `"B","C|D"`) passes. |
| Premature completion guard | PASS | `_classify_state_hint()` never emits `"completed"` — only `waiting_approval`, `running`, `error_detected`, `empty`, or `output_available`. |

## 2. `orphan_audit.py`

| Check | Result | Evidence |
| --- | --- | --- |
| External dependencies | PASS | Stdlib only (`argparse`, `json`, `re`, `subprocess`, `sys`, `pathlib`). |
| Read-only guarantee | PASS | AST test verifies **exactly one** `subprocess` call in the entire module: `subprocess.run(["tmux", "list-sessions", "-F", "#{session_name}"], ...)`. Zero write/delete/kill/send calls exist. |
| Network / telemetry / env access | PASS | AST test verifies zero network/env modules imported. |
| Subprocess safety | PASS | Literal argument list (`shell=False`), explicit `timeout=10`, handles `FileNotFoundError`, `TimeoutExpired`, `OSError`. |
| File access & TOCTOU safety | PASS | `load_topics()` opens `state.json` once in `"rb"` mode and reads at most `max_bytes + 1` (default `5 MiB`). |
| JSON schema validation | PASS | Rejects non-dict root, non-dict/non-list `topics`, malformed entries, non-int/boolean/non-positive `topic_id`, and duplicate `topic_id` entries without crashing. |
| Prefix ownership enforcement | PASS | `PREFIX_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_-]{1,31}\Z")` with `fullmatch()` blocks whitespace, `.`, `:`, newlines, and leading `-`. Documented requirement to end prefix with `_` or `-`. |
| Error honesty | PASS | Distinguishes `ok`, `no_server`, `unavailable`, and `error`. Socket `Permission denied` / `Operation not permitted` errors return `tmux_status="error"` and exit `1`, never `no_server`. |
| Hardcoded paths / secrets | PASS | None; secret scan returned `SECRET_SCAN_CLEAN`. |

## 3. Archive & Repository Hygiene

- Both ZIPs contain strictly: `LICENSE`, `SKILL.md`, `references/*.md`, `scripts/*.py`.
- Zero `.env`, `BOT_TOKEN`, `state.json`, `backups/`, `*.log`, `__pycache__/`, `*.pyc`, or personal identifiers present.
- ZIP POSIX permissions normalized: `0o644` for docs/license, `0o755` for scripts.
- `validate_skills.py` uses `tempfile.TemporaryDirectory()` for `py_compile` checks (no predictable `/tmp` filenames) and enforces path-traversal checks on all Markdown links.
- Production bot (`tg-orchestrator`), `.env`, `BOT_TOKEN`, and active `tmux` sessions were **not** modified or restarted.
