"""Text-only terminal output extraction, cleanup, deduplication, and splitting."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .tmux_manager import strip_ansi

CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
OSC_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")


def clean_terminal_text(raw: str) -> str:
    """Return readable plain text from a tmux capture-pane buffer."""
    text = OSC_RE.sub("", raw)
    text = strip_ansi(text)
    text = CONTROL_CHARS_RE.sub("", text)
    lines = [line.rstrip() for line in text.splitlines()]
    # Collapse runs of 3+ blank lines into two to keep output readable.
    out: list[str] = []
    blank_run = 0
    for line in lines:
        if not line.strip():
            blank_run += 1
            if blank_run <= 2:
                out.append("")
        else:
            blank_run = 0
            out.append(line)
    return "\n".join(out).strip("\n")


def meaningful_delta(previous: str, current: str) -> str:
    """Return only genuinely new text compared to the previous capture."""
    if not current or current == previous or current in previous:
        return ""
    if not previous:
        return current.strip("\n")
    if current.startswith(previous):
        return current[len(previous):].strip("\n")
    if current.endswith(previous) and len(current) > len(previous):
        return current[: -len(previous)].strip("\n")
    old_lines = previous.splitlines()
    new_lines = current.splitlines()
    # Prefer whole-line overlap (pane scrollback or redraw at a line boundary).
    for k in range(min(len(old_lines), len(new_lines)), 0, -1):
        if old_lines[-k:] == new_lines[:k]:
            return "\n".join(new_lines[k:]).strip("\n")
    # Character-level overlap only at a substantial boundary to avoid dropping real text.
    for k in range(min(len(previous), len(current)), 2, -1):
        if k >= len(previous) * 0.5 and previous.endswith(current[:k]):
            return current[k:].strip("\n")
    p = 0
    while p < len(old_lines) and p < len(new_lines) and old_lines[p] == new_lines[p]:
        p += 1
    if p > 0 and len(new_lines) > len(old_lines) and new_lines[p : p + len(old_lines) - p] == old_lines[p:]:
        return "\n".join(new_lines[p + len(old_lines) - p :]).strip("\n")
    # Screen redraw or scrollback shift: return the new lines not seen before.
    seen = set(old_lines)
    fresh = [line for line in new_lines if line not in seen]
    return "\n".join(fresh).strip("\n") if fresh else ""


@dataclass(slots=True)
class TextChunk:
    text: str
    part: int
    total: int


def split_telegram_text(text: str, limit: int = 3500) -> list[str]:
    """Split text safely without breaking code fences when possible."""
    if limit < 100:
        limit = 100
    if len(text) <= limit:
        return [text] if text else []
    lines = text.splitlines()
    chunks: list[str] = []
    current: list[str] = []
    size = 0
    in_fence = False

    def flush() -> None:
        nonlocal current, size
        if current:
            chunks.append("\n".join(current).rstrip())
            current = []
            size = 0

    for line in lines:
        fence = line.lstrip().startswith("```")
        reserve_close = 4 if in_fence else 0
        needed = (1 if current else 0) + len(line) + reserve_close
        if current and size + needed > limit:
            if in_fence:
                current.append("```")
                flush()
                current.append("```")
                size = 3
            else:
                flush()
        # Hard-split a single line longer than the limit.
        if len(line) > limit:
            flush()
            for i in range(0, len(line), limit):
                chunks.append(line[i : i + limit])
            in_fence = False
            continue
        current.append(line)
        size += (1 if len(current) > 1 else 0) + len(line)
        if fence:
            in_fence = not in_fence
    flush()
    return [c for c in chunks if c]


def is_error_text(text: str) -> bool:
    lower = text.lower()
    markers = (
        "traceback (most recent call last)",
        "error:",
        "exception:",
        "command failed",
        "exit code 1",
        "permission denied",
        "not found",
    )
    return any(m in lower for m in markers)
