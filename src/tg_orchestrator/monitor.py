"""Evidence-based adaptive terminal state classification."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

SPINNER_RE = re.compile(r"[\u2800-\u28ff]")
PROCESSING_RE = re.compile(
    r"(?i)\b(thinking|working|running|generating|streaming|analyzing|executing|"
    r"searching|processing|planning|compacting|fetching|building|loading|"
    r"waiting for model|calling tool|running command)\b"
    r"|esc to (cancel|interrupt|stop|abort)"
    r"|ctrl\+?c to (cancel|interrupt|stop|abort)"
)
APPROVAL_RE = re.compile(
    r"(?i)(allow (once|always|for this session)|permission (required|needed)|"
    r"do you want to (allow|run|approve|continue)|\[y/n\]|\(y/n\)|"
    r"allow tool|needs approval|confirm (command|action|permission)|allow this command|"
    r"(?<!auto-)(?<!auto )\bapprove\b)"
)
FAILED_RE = re.compile(
    r"(?i)(traceback \(most recent call last\)|^\s*error:|exception:|command failed|"
    r"exit code [1-9]|not signed in|authentication failed|rate limit exceeded|"
    r"quota exceeded|connection refused|permission denied)"
)
INTERRUPT_RE = re.compile(r"(?i)(^interrupted|interrupted by user|cancelled by user|aborted by user)")

IDLE_PATTERNS: dict[str, tuple[re.Pattern[str], ...]] = {
    "AGY": (re.compile(r"(?m)^\s*[>›]\s*$"), re.compile(r"\? for shortcuts")),
    "CODEX": (re.compile(r"Ask Codex to do anything"), re.compile(r"\? for shortcuts")),
    "OPENCODE": (
        re.compile(r"Ask anything"),
        re.compile(r"shift\+tab agents"),
        re.compile(r"ctrl\+p commands"),
    ),
    "SHELL": (re.compile(r"(?m)^[^\s]{1,80}[$#]\s*$"),),
}

SHELL_COMMANDS = frozenset({"bash", "zsh", "sh", "dash", "fish", "ash"})
CLIS = frozenset({"AGY", "CODEX", "OPENCODE"})
CLI_COMMANDS = frozenset({"agy", "codex", "opencode", "node", "bun", "init"})


def is_cli_command(pane_cmd: str) -> bool:
    return pane_cmd.rsplit("/", 1)[-1].strip().lower() in CLI_COMMANDS


@dataclass(slots=True)
class MonitorDecision:
    status: str
    event: str = ""
    detail: str = ""
    fingerprint: str = ""


def _fingerprint(event: str, lines: list[str]) -> str:
    payload = event + "\n" + "\n".join(l.strip() for l in lines[-10:] if l.strip())
    return hashlib.sha256(payload.encode("utf-8", errors="replace")).hexdigest()[:16]


def classify_pane(
    mode: str,
    pane_text: str,
    pane_cmd: str,
    previous_status: str = "idle",
    pending_interrupt: bool = False,
    known_cli_running: bool = True,
) -> MonitorDecision:
    mode = mode.upper()
    cmd = pane_cmd.rsplit("/", 1)[-1].strip().lower()
    lines = [l for l in pane_text.splitlines() if l.strip()]
    tail = lines[-12:]
    tail_text = "\n".join(tail)

    # A CLI mode whose pane returned to a shell means the process exited.
    if mode in CLIS and cmd in SHELL_COMMANDS and known_cli_running:
        return MonitorDecision("exited", "exited", f"pane command is {cmd}", _fingerprint("exited", lines))

    if APPROVAL_RE.search(tail_text):
        fp = _fingerprint("waiting_for_input", tail)
        event = "waiting_for_input" if previous_status != "waiting" or fp != _fingerprint("waiting_for_input", lines[:-1]) else ""
        return MonitorDecision("waiting", event, "interactive approval prompt detected", fp)

    if PROCESSING_RE.search(tail_text) or SPINNER_RE.search(tail_text):
        event = "processing" if previous_status not in {"running", "waiting"} else ""
        return MonitorDecision("running", event, "CLI processing indicators", _fingerprint("running", tail))

    if FAILED_RE.search("\n".join(lines[-8:])):
        fp = _fingerprint("failed", lines)
        event = "failed" if previous_status != "failed" else ""
        return MonitorDecision("failed", event, "error indicators in pane", fp)

    if pending_interrupt or INTERRUPT_RE.search(tail_text):
        fp = _fingerprint("interrupted", lines)
        event = "interrupted" if previous_status != "interrupted" else ""
        return MonitorDecision("interrupted", event, "interrupted by user", fp)

    for pattern in IDLE_PATTERNS.get(mode, ()):
        if pattern.search(tail_text):
            if mode == "SHELL":
                return MonitorDecision("idle", "", "shell prompt", _fingerprint("idle", tail))
            event = "completed" if previous_status == "running" else ""
            return MonitorDecision(
                "waiting",
                event,
                f"{mode} input prompt",
                _fingerprint(event or "waiting", tail),
            )

    if mode in CLIS:
        # CLI running but no recognized prompt or spinner yet (startup or redraw).
        return MonitorDecision("running", "", "CLI active", _fingerprint("active", tail))
    return MonitorDecision("idle", "", "no activity", _fingerprint("idle", tail))
