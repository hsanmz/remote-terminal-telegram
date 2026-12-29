# Independent Review Record & Resolution Matrix

**Reviewer:** Independent read-only `research` subagent (separate conversation `439e8d67-abea-4366-afd0-51f997fbaba3`)  
**Date:** 2026-12-30  
**Target Audited:** Branch `feat/agensi-skills` + initial `dist/*.zip` archives  
**Pre-fix Verdicts:** Both products `READY WITH LIMITATIONS` (zero P0 blockers; 2 P1, 5 P2, 4 P3 findings).

## Findings & Resolution Status

| # | Severity | Finding | Resolution | Status |
| --- | --- | --- | --- | --- |
| 1 | **P1 — High** | `orphan_audit.py` read `suspected_missing`, missing `topic_missing_suspected` from `state_manager.py`; schema undocumented in `SKILL.md`. | Updated `_is_suspected_missing()` to accept both `topic_missing_suspected` (canonical) and `suspected_missing` (alias); aligned `telegram-api-limits.md`; documented full topic JSON schema in `SKILL.md`; added unit test. | **RESOLVED** |
| 2 | **P1 — High** | Leftover `__pycache__/` directories caused `skills/validate_skills.py` to exit `1`. | Removed all `__pycache__/` under `skills/`, updated test & packaging commands to use `-B`, verified `validate_skills.py` exits `0`. | **RESOLVED** |
| 3 | **P2 — Medium** | `orphan_audit.py` classified `"error connecting ... (Permission denied)"` as `no_server` (exit `0`). | Excluded `permission denied` / `operation not permitted` and required `no such file or directory` for `error connecting` match; added unit test. | **RESOLVED** |
| 4 | **P2 — Medium** | `PREFIX_RE` used `$` (matched trailing `\n`) and lacked delimiter guidance. | Switched to `\A...\Z` with `fullmatch()`; added trailing-newline CLI test; documented trailing `_`/`-` guidance in `SKILL.md` and docstring. | **RESOLVED** |
| 5 | **P2 — Medium** | `semantic_fingerprint()` used `"|".join(...)` (collision-prone) and differed from `notification-contract.md`. | Replaced with canonical JSON array encoding before SHA-256[:16] in both script and contract doc; added collision test. | **RESOLVED** |
| 6 | **P2 — Medium** | `cli_noise_filter.py` heuristic bugs (dropped `---`, bare braille spinner `⠋`, `◐◓◑◒` sync, prose `not found`, overly broad `auto-approved` exclusion, 8-bit C1 controls/ST). | Fixed all six in `cli_noise_filter.py` and added regression tests for each. | **RESOLVED** |
| 7 | **P2 — Medium** | Missing/weak tests in `tests/test_agensi_skills.py` (no ZIP test, no AST check of `subprocess.run`, weak CLI coverage). | Expanded suite to 21 tests covering ZIP integrity/permissions/parity, AST literal command check, CLI `--demo --json`, valid stdin exit `0`, exit `1` on unavailable `tmux`, and all regression cases above. | **RESOLVED** |
| 8 | **P3 — Low** | ZIP archive file permissions were `0o666`. | Rebuilt both archives via `ZipInfo.external_attr` (`0o644` docs/license, `0o755` scripts); verified in pytest. | **RESOLVED** |
| 9 | **P3 — Low** | `validate_skills.py` accepted `metadata: "not-a-map"`, unquoted YAML bool/number metadata values, missed closing `---` at EOF, and scanned scripts only in `SKILL.md`. | Hardened `parse_frontmatter()` and extended `SCRIPT_REF_RE` scan to all `*.md` files; added validator tests. | **RESOLVED** |
| 10 | **P3 — Low** | `orphan_audit.py` TOCTOU `stat()`+`read_text()`, duplicate `topic_id`, truthy string `"false"` for `topic_closed`. | Switched to bounded binary read (`max_bytes + 1`), added duplicate `topic_id` tracking, and enforced `is True` checks; added tests. | **RESOLVED** |
| 11 | **P3 — Low** | `tui-cli-output-pipeline/SKILL.md` example JSON fingerprint did not match `--demo --json`. | Updated example JSON fingerprint to `eef52fb062202b1f` (verified by CLI test). | **RESOLVED** |

## Post-Fix Verification Summary

- `python3 -B skills/validate_skills.py`: **PASS** (2/2 OK)
- `python3 -B -m pytest -q tests/test_agensi_skills.py`: **21 passed in 4.15s**
- Rebuilt `dist/tui-cli-output-pipeline.zip` (`5c14ab41e2b9146709e1709ff55861bea5e2e7478e8a73747e3ca75c4f145ae4`) and `dist/telegram-tmux-orchestrator.zip` (`2d264456e80e51559bbf0556c8ad82886d3bc5d56d8140c6f72df8b830d03198`).
- All P0, P1, P2, and P3 findings from the independent review are resolved.
