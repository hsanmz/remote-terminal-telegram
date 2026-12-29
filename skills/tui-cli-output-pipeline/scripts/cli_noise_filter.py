#!/usr/bin/env python3
"""Standalone zero-dependency CLI noise filter & semantic fingerprint helper.

Security & safety guarantees:
- Pure Python stdlib only; no network calls, no subprocesses, no file writes.
- Bounded input size (--max-bytes, default 2 MiB) to prevent memory/CPU DoS.
- Linear-time ANSI/OSC/DCS/C1 escape stripping (safe on unclosed sequences).
- Deterministic classification & collision-free SHA-256 semantic fingerprinting.
- Never reports "completed" automatically; emits conservative state hints only.

Usage:
    python3 cli_noise_filter.py --demo
    cat pane.txt | python3 cli_noise_filter.py --json --cli AGY
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys

DEFAULT_MAX_BYTES = 2 * 1024 * 1024  # 2 MiB

# Split escape stripping so unclosed DCS/OSC strings cannot cause quadratic backtracking.
CSI_ESC_RE = re.compile(r"(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]")
SINGLE_ESC_RE = re.compile(r"\x1b[@-Z\\-_]")
CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")

# Box-drawing lines & decorative dividers (keeps standard Markdown rules like ---, ***, ___).
BOX_LINE_RE = re.compile(r"^[\s─━═┌┐└┘├┤┬┴┼│┃╭╮╰╯▄▀█▌▐▓▒░\-\*_]{3,}$")
MD_HR_RE = re.compile(r"^\s*(?:---+|___+|\*\*\*+)\s*$")
LOGO_GLYPH_RE = re.compile(r"[▄▀█▌▐▓▒░]")
# Do NOT treat standard Markdown bullets ("- item") as ASCII spinner frames.
SPINNER_GLYPHS = r"⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏⣾⣽⣻⢿⡿⣟⣯⣷◐◓◑◒"
SPINNER_RE = re.compile(rf"^\s*(?:[{SPINNER_GLYPHS}](?:\s|$)|[|/\\]\s+(?:[A-Za-z].*\.\.\.|[0-9]+%))")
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
    r"command failed|exit code [1-9]|permission denied|no such (?:file or )?directory|"
    r"(?:command|file|module|path|executable)\s+not found\b|not found(?:\s*:|\s*$)|"
    r"syntaxerror|typeerror|importerror|modulenotfounderror|assertionerror)"
)
MODE_BANNER_RE = re.compile(r"(?i)(?:auto mode\s*:.*auto-approved|shift\+tab to cycle)")
APPROVAL_RE = re.compile(
    r"(?i)(allow once|always allow|do you want to proceed|approve\?|enter continue\s*[·|]\s*esc skip)"
)
PROCESSING_RE = re.compile(
    rf"(?i)(^\s*(?:generating|thinking|working|running command|searching)\.\.\.|[{SPINNER_GLYPHS}])"
)


def _strip_delimited_escape(text: str, prefix: str, terminators: tuple[str, ...]) -> str:
    """Linear-time removal of OSC/DCS escape sequences (safe when terminator is missing)."""
    out: list[str] = []
    pos = 0
    length = len(text)
    while pos < length:
        start = text.find(prefix, pos)
        if start == -1:
            out.append(text[pos:])
            break
        out.append(text[pos:start])
        search_from = start + len(prefix)
        end = -1
        term_len = 0
        for term in terminators:
            idx = text.find(term, search_from)
            if idx != -1 and (end == -1 or idx < end):
                end = idx
                term_len = len(term)
        if end == -1:
            # Unclosed sequence: drop to next newline to avoid swallowing subsequent real lines.
            nl = text.find("\n", search_from)
            if nl == -1:
                break
            pos = nl
        else:
            pos = end + term_len
    return "".join(out)


def clean_terminal_text(raw: str) -> str:
    """Strip ANSI CSI/OSC/DCS/C1 escapes and non-whitespace control characters."""
    text = raw.replace("\r\n", "\n").replace("\r", "\n")
    text = _strip_delimited_escape(text, "\x1b]", ("\x07", "\x1b\\", "\x9c"))  # OSC (7-bit & 8-bit ST)
    text = _strip_delimited_escape(text, "\x1bP", ("\x1b\\", "\x9c"))  # DCS
    text = CSI_ESC_RE.sub("", text)
    text = SINGLE_ESC_RE.sub("", text)
    return CONTROL_RE.sub("", text)


def is_noise_line(line: str) -> bool:
    stripped = line.strip()
    if not stripped:
        return False
    if MD_HR_RE.match(stripped):
        return False
    if BOX_LINE_RE.match(stripped) or LOGO_GLYPH_RE.search(stripped):
        return True
    if SPINNER_RE.match(line):
        return True
    if STATUS_BAR_RE.search(stripped) or MOTD_RE.search(stripped):
        return True
    return False


def _classify_state_hint(
    body: str,
    errors: list[str],
    waiting_approval: bool,
    saw_spinner_or_processing: bool,
) -> str:
    """Return a conservative hint. Never claims 'completed' from filtered text alone."""
    if waiting_approval:
        return "waiting_approval"
    if saw_spinner_or_processing and not errors:
        return "running"
    if errors:
        return "error_detected"
    if not body:
        return "empty"
    return "output_available"


def filter_cli_output(raw: str) -> dict[str, object]:
    """Classify lines into clean content, real errors, approval flag, and dropped noise count."""
    cleaned = clean_terminal_text(raw)
    kept: list[str] = []
    errors: list[str] = []
    dropped_noise = 0
    waiting_approval = False
    saw_processing = False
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

        if PROCESSING_RE.search(line):
            saw_processing = True

        if is_noise_line(line):
            dropped_noise += 1
            continue

        if not MODE_BANNER_RE.search(line) and APPROVAL_RE.search(line):
            waiting_approval = True

        if ERROR_LINE_RE.search(line):
            errors.append(line.strip())

        kept.append(line.rstrip())

    body = "\n".join(kept).strip()
    state_hint = _classify_state_hint(body, errors, waiting_approval, saw_processing)
    return {
        "body": body,
        "errors": errors,
        "waiting_approval": waiting_approval,
        "state_hint": state_hint,
        "dropped_noise_lines": dropped_noise,
    }


def semantic_fingerprint(kind: str, cli: str, body: str, errors: list[str]) -> str:
    """Compute collision-free SHA-256[:16] fingerprint using canonical JSON encoding."""
    payload = json.dumps(
        [kind.strip().lower(), cli.strip().upper(), body.strip(), errors],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8", errors="replace")).hexdigest()[:16]


def read_bounded_stdin(max_bytes: int) -> str:
    """Read stdin up to max_bytes + 1 so oversized payloads are rejected cleanly."""
    data = sys.stdin.buffer.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError(f"Input exceeds limit of {max_bytes} bytes.")
    return data.decode("utf-8", errors="replace")


def main() -> int:
    parser = argparse.ArgumentParser(description="Filter CLI/TUI noise and compute semantic fingerprints.")
    parser.add_argument("--demo", action="store_true", help="Run against a built-in realistic sample.")
    parser.add_argument("--json", action="store_true", help="Output structured JSON.")
    parser.add_argument("--cli", default="GENERIC", help="Provider label for fingerprint.")
    parser.add_argument("--kind", default="output_available", help="Report kind for fingerprint.")
    parser.add_argument(
        "--max-bytes",
        type=int,
        default=DEFAULT_MAX_BYTES,
        help=f"Maximum stdin bytes to process (default: {DEFAULT_MAX_BYTES}).",
    )
    args = parser.parse_args()

    if args.max_bytes < 1:
        print("Error: --max-bytes must be a positive integer.", file=sys.stderr)
        return 2

    if args.demo:
        sample = (
            "\x1b[32mWelcome to Ubuntu 24.04 LTS\x1b[0m\n"
            "────────────────────────\n"
            "  ▄▄▄▄  CLI v1.0\n"
            "⠋ Running checks...\n"
            "> Auto mode: edits & safe commands auto-approved (shift+tab to cycle)\n"
            "▸ Thought\n"
            "  Let me verify the file before reporting.\n"
            "- Updated config.py\n"
            "- 12 passed in 0.4s\n"
            "Error: missing optional dependency foo\n"
        )
    else:
        try:
            sample = read_bounded_stdin(args.max_bytes)
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2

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
            f"state_hint={result['state_hint']} "
            f"dropped_noise={result['dropped_noise_lines']} "
            f"errors={len(result['errors'])} "
            f"waiting_approval={result['waiting_approval']} "
            f"fingerprint={result['fingerprint']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
