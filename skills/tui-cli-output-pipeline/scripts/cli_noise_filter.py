#!/usr/bin/env python3
"""Standalone zero-dependency CLI noise filter & semantic fingerprint helper.

Usage:
    python3 cli_noise_filter.py --demo
    cat pane.txt | python3 cli_noise_filter.py --json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys

ANSI_RE = re.compile(
    r"\x1b(?:\][^\x07\x1b]*(?:\x07|\x1b\\)|P.*?\x1b\\|\[[0-?]*[ -/]*[@-~]|[@-Z\\-_])",
    re.DOTALL,
)
CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
BOX_LINE_RE = re.compile(r"^[\s─━═┌┐└┘├┤┬┴┼│┃╭╮╰╯▄▀█▌▐▓▒░\-\*_]{3,}$")
LOGO_GLYPH_RE = re.compile(r"[▄▀█▌▐▓▒░]")
SPINNER_RE = re.compile(r"^\s*[⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏⣾⣽⣻⢿⡿⣟⣯⣷◐◓◑◒|/\\-]\s+")
THOUGHT_START_RE = re.compile(r"^\s*(?:[▸▾►▼]\s*Thought\b|[•●]\s*Thinking\b)", re.IGNORECASE)
STATUS_BAR_RE = re.compile(
    r"(\?\s*for shortcuts|press ctrl\+c again to exit|ctrl\+o to expand|"
    r"shift\+tab to cycle|ctrl\+p commands|shift\+tab agents|auto mode\s*:)",
    re.IGNORECASE,
)
MOTD_RE = re.compile(
    r"(welcome to ubuntu|^\*\s*(documentation|management|support):|"
    r"^system information as of|updates can be applied immediately)",
    re.IGNORECASE,
)
ERROR_LINE_RE = re.compile(
    r"(?i)(traceback \(most recent call last\)|^\s*error(?:\[[^\]]+\])?:|exception:|"
    r"command failed|exit code [1-9]|permission denied|no such (file or )?directory|"
    r"not found\b|syntaxerror|typeerror|importerror|modulenotfounderror|assertionerror)"
)
NEGATED_APPROVAL_RE = re.compile(r"(?i)(auto-approved|shift\+tab to cycle)")
APPROVAL_RE = re.compile(
    r"(?i)(allow once|always allow|do you want to proceed|approve\?|enter continue\s*[·|]\s*esc skip)"
)


def clean_terminal_text(raw: str) -> str:
    """Strip ANSI/OSC/DCS escapes and non-whitespace control characters."""
    text = ANSI_RE.sub("", raw.replace("\r\n", "\n").replace("\r", "\n"))
    return CONTROL_RE.sub("", text)


def is_noise_line(line: str) -> bool:
    stripped = line.strip()
    if not stripped:
        return False
    if BOX_LINE_RE.match(stripped) or LOGO_GLYPH_RE.search(stripped):
        return True
    if SPINNER_RE.match(line):
        return True
    if STATUS_BAR_RE.search(stripped) or MOTD_RE.search(stripped):
        return True
    return False


def filter_cli_output(raw: str) -> dict[str, object]:
    """Classify lines into clean content, real errors, approval flag, and dropped noise count."""
    cleaned = clean_terminal_text(raw)
    kept: list[str] = []
    errors: list[str] = []
    dropped_noise = 0
    waiting_approval = False
    in_thought = False

    for line in cleaned.splitlines():
        if THOUGHT_START_RE.match(line):
            in_thought = True
            dropped_noise += 1
            continue
        if in_thought:
            if not line.strip() or line.startswith(("  ", "\t", "│", "┃")):
                dropped_noise += 1
                continue
            in_thought = False

        if is_noise_line(line):
            dropped_noise += 1
            continue

        if not NEGATED_APPROVAL_RE.search(line) and APPROVAL_RE.search(line):
            waiting_approval = True

        if ERROR_LINE_RE.search(line):
            errors.append(line.strip())

        kept.append(line.rstrip())

    body = "\n".join(kept).strip()
    return {
        "body": body,
        "errors": errors,
        "waiting_approval": waiting_approval,
        "dropped_noise_lines": dropped_noise,
    }


def semantic_fingerprint(kind: str, cli: str, body: str, errors: list[str]) -> str:
    """Compute stable SHA-256[:16] fingerprint independent of scrolled-off prompts."""
    payload = "|".join([kind.strip().lower(), cli.strip().upper(), body.strip(), "\n".join(errors)])
    return hashlib.sha256(payload.encode("utf-8", errors="replace")).hexdigest()[:16]


def main() -> int:
    parser = argparse.ArgumentParser(description="Filter CLI/TUI noise and compute semantic fingerprints.")
    parser.add_argument("--demo", action="store_true", help="Run against a built-in realistic sample.")
    parser.add_argument("--json", action="store_true", help="Output structured JSON.")
    parser.add_argument("--cli", default="GENERIC", help="Provider label for fingerprint.")
    parser.add_argument("--kind", default="success", help="Report kind for fingerprint.")
    args = parser.parse_args()

    if args.demo:
        sample = (
            "\x1b[32mWelcome to Ubuntu 24.04 LTS\x1b[0m\n"
            "────────────────────────\n"
            "  ▄▄▄▄  CLI v1.0\n"
            "⠋ Running checks...\n"
            "> Auto mode: edits & safe commands auto-approved (shift+tab to cycle)\n"
            "▸ Thought\n"
            "  Let me verify the file before reporting.\n"
            "Updated config.py and 12 passed in 0.4s.\n"
            "Error: missing optional dependency foo\n"
        )
    else:
        sample = sys.stdin.read()

    result = filter_cli_output(sample)
    result["fingerprint"] = semantic_fingerprint(
        args.kind, args.cli, str(result["body"]), list(result["errors"])
    )

    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        print(result["body"])
        print("---")
        print(
            f"dropped_noise={result['dropped_noise_lines']} "
            f"errors={len(result['errors'])} "
            f"waiting_approval={result['waiting_approval']} "
            f"fingerprint={result['fingerprint']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
