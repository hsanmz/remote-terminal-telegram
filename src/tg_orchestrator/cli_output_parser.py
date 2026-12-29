"""Layer 2: CLI-aware output parsing and evidence extraction.

Supports:
- Antigravity CLI (AGY): structured JSON/stream-json records (documented by
  `agy --help`: `--output-format json|stream-json`) and real interactive TUI snapshots.
- OpenAI Codex CLI (CODEX): interactive TUI snapshots.
- OpenCode CLI (OPENCODE): interactive TUI snapshots.
- SHELL: standard shell command/output turns.

Never fabricates flags, file changes, test results, or final answers.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from .monitor import (
    APPROVAL_RE,
    CLIS,
    FAILED_RE,
    IDLE_PATTERNS,
    INTERRUPT_RE,
    PROCESSING_RE,
    SHELL_COMMANDS,
    SPINNER_RE,
    is_cli_command,
)

# Visual / TUI chrome patterns (never forwarded to Telegram).
BOX_LINE_RE = re.compile(r"^[\s─━═┌┐└┘├┤┬┴┼│┃╭╮╰╯▄▀█▌▐▓▒░\-\*_]{3,}$")
LOGO_GLYPH_RE = re.compile(r"[▄▀█▌▐▓▒░]")
AGY_THOUGHT_RE = re.compile(r"^\s*[▸▾►▼]\s*Thought\b", re.IGNORECASE)
AGY_TOOL_RE = re.compile(r"^\s*[●•◦◉]\s*(Ran|Read|Wrote|Edited|Updated|Created|Deleted|Search(?:ed)?|List(?:ed)?|Glob|Grep|Called|Running|Tool)\b(.*)$", re.IGNORECASE)
AGY_STATUS_BAR_RE = re.compile(
    r"(\?\s*for shortcuts|press ctrl\+c again to exit|ctrl\+o to expand|"
    r"shift\+tab to cycle|ctrl\+f grouped view|ctrl\+p commands|shift\+tab agents|"
    r"^\s*(?:auto|plan|accept[- ]edits)\s*·\s*|^\s*CLI\s+Other\s+\(tab to cycle\)|"
    r"^\s*[>›]?\s*auto mode\s*:)",
    re.IGNORECASE,
)
ACCOUNT_BANNER_RE = re.compile(
    r"(Antigravity CLI\s+\d|OpenAI Codex\b|\S+@\S+\.\S+\s*\(.*(Pro|Plus|Team|Trial|Free)\)|"
    r"Gemini\s+\w+.*\(?(High|Medium|Low|XHigh)\)?)",
    re.IGNORECASE,
)
AGY_HISTORY_RE = re.compile(r"^\s*(Conversations|Search:|No matching conversations\.|Keyboard:\s+↑/↓)", re.IGNORECASE)
MODAL_HEADER_RE = re.compile(r"^\s*[└├]\s+(.+)$")
MODAL_FOOTER_RE = re.compile(r"(esc\s+close|esc\s+go\s+back|ctrl\+home\s+top|←/→\s+switch\s+view|↑/↓\s+scroll)", re.IGNORECASE)
CODEX_MENU_FOOTER_RE = re.compile(r"enter\s+continue\s*[·|]\s*esc\s+skip", re.IGNORECASE)
MENU_CHOICE_PROMPT_RE = re.compile(r"^\s*[>›]\s*\d+\.\s+")
SCROLL_COUNTER_RE = re.compile(r"^\s*\(\d+[–-]\d+\s+of\s+\d+\s+lines?\)\s*$", re.IGNORECASE)
BLOCK_BAR_RE = re.compile(r"\[[█▓▒░=#\-\s]{4,}\]\s*")
ACCOUNT_LINE_RE = re.compile(r"^\s*Account:\s+\S+@\S+", re.IGNORECASE)
SHELL_PROMPT_LINE_RE = re.compile(r"^[^\s]{1,80}@[^\s]{1,80}:[^\n]{0,160}[$#]\s*(.*)$")
SIMPLE_SHELL_PROMPT_RE = re.compile(r"^[^\s]{1,80}[$#]\s*$")
USER_PROMPT_RE = re.compile(r"^\s*[>›]\s+(.+)$")
BARE_PROMPT_RE = re.compile(r"^\s*[>›]\s*$")
CODEX_IDLE_LINE_RE = re.compile(r"(Ask Codex to do anything|\?\s*for shortcuts)", re.IGNORECASE)
OPENCODE_IDLE_LINE_RE = re.compile(r"(Ask anything|shift\+tab agents|ctrl\+p commands)", re.IGNORECASE)

# Evidence extraction patterns (conservative; only exact matches kept).
ERROR_LINE_RE = re.compile(
    r"(?i)(traceback \(most recent call last\)|^\s*error(?:\[[^\]]+\])?:|exception:|"
    r"command failed|exit code [1-9]|permission denied|no such (file or )?directory|"
    r"not found\b|gagal\b|failed\b|not signed in|authentication failed|"
    r"rate limit exceeded|quota exceeded|connection refused|syntaxerror|typeerror|"
    r"nameerror|importerror|modulenotfounderror|assertionerror|runtimeerror|e\s{2,}assertion)"
)
WARNING_LINE_RE = re.compile(r"(?i)^\s*(warning:|warn:|⚠)")
TEST_RESULT_RE = re.compile(
    r"(?i)(\b\d+\s+(?:passed|failed|skipped|errors?)\b|\bPASS\b|\bFAIL\b|"
    r"tests?\s+(?:passed|failed)|all\s+\d+\s+tests?\s+passed)"
)
BUILD_RESULT_RE = re.compile(
    r"(?i)(build\s+(?:succeeded|failed)|successfully\s+(?:built|compiled)|"
    r"compilation\s+(?:succeeded|failed)|compiled\s+successfully|error\[E\d+\])"
)
CHANGED_FILE_RE = re.compile(
    r"(?:Created file(?:\s+at)?:?\s*|Wrote\s+|Edited\s+|"
    r"Made\s+\d+\s+replacements?\s+in\s+|modified:\s+|new file:\s+|deleted:\s+)"
    r"([A-Za-z0-9_./\\-]+\.[A-Za-z0-9]+)"
)
WINDOWS_ABS_PATH_RE = re.compile(r"^/?[A-Za-z]:[/\\]")
PATH_FAILURE_IN_TEXT_RE = re.compile(
    r"(?i)(/[A-Za-z]:/[^\s]+|[A-Za-z]:\\[^\s]+)\s+.*(tidak ditemukan|no such directory|not found)"
)
USER_QUESTION_RE = re.compile(r"(?i)(mohon konfirmasi|please confirm|which .* do you want|choose an option|\?\s*$)")


@dataclass(slots=True)
class WorkdirCheck:
    valid: bool
    path: str
    issue: str = ""


def check_workdir_path(path: str) -> WorkdirCheck:
    """Validate a Linux session working directory without silently substituting another path."""
    raw = (path or "").strip()
    if not raw:
        return WorkdirCheck(False, "", "Working directory is empty.")
    if WINDOWS_ABS_PATH_RE.match(raw):
        return WorkdirCheck(
            False,
            raw,
            f"Windows-style path '{raw}' is not a valid Linux directory.",
        )
    p = Path(raw)
    if not p.is_absolute():
        return WorkdirCheck(False, raw, f"Working directory '{raw}' must be an absolute path.")
    if not p.exists():
        return WorkdirCheck(False, raw, f"Directory does not exist: '{raw}'.")
    if not p.is_dir():
        return WorkdirCheck(False, raw, f"Path is not a directory: '{raw}'.")
    return WorkdirCheck(True, str(p.resolve()), "")


def detect_path_error_in_text(text: str) -> str:
    m = PATH_FAILURE_IN_TEXT_RE.search(text or "")
    if m:
        return m.group(0).strip()
    return ""


def _dedupe_keep_order(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        key = item.strip()
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(key)
    return out


def is_noise_line(line: str, mode: str = "") -> bool:
    """Return True if a line is purely TUI chrome, spinner, banner, or status bar."""
    stripped = line.strip()
    if not stripped:
        return True
    if BOX_LINE_RE.match(stripped):
        return True
    if len(LOGO_GLYPH_RE.findall(stripped)) >= 3:
        return True
    if AGY_STATUS_BAR_RE.search(stripped):
        return True
    if AGY_THOUGHT_RE.match(stripped):
        return True
    if AGY_HISTORY_RE.match(stripped):
        return True
    if ACCOUNT_BANNER_RE.search(stripped):
        return True
    if SPINNER_RE.search(stripped) and not ERROR_LINE_RE.search(stripped) and not APPROVAL_RE.search(stripped):
        return True
    if mode == "CODEX" and CODEX_IDLE_LINE_RE.search(stripped):
        return True
    if mode == "OPENCODE" and OPENCODE_IDLE_LINE_RE.search(stripped):
        return True
    # Standalone tilde or short cwd banner line right under logo
    if stripped == "~":
        return True
    return False


@dataclass(slots=True)
class ParsedTurn:
    cli: str
    state: str  # initializing | running | waiting_input | completed | failed | interrupted | exited | idle
    user_prompt: str = ""
    assistant_final: str = ""
    intermediate_output: list[str] = field(default_factory=list)
    tool_calls: list[str] = field(default_factory=list)
    tool_results: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    approval_prompt: str = ""
    test_results: list[str] = field(default_factory=list)
    build_results: list[str] = field(default_factory=list)
    changed_files: list[str] = field(default_factory=list)
    suppressed_noise_count: int = 0
    structured_source: bool = False
    note: str = ""


def _extract_evidence(lines: list[str], turn: ParsedTurn) -> None:
    for line in lines:
        s = line.strip()
        if not s:
            continue
        if ERROR_LINE_RE.search(s):
            turn.errors.append(s)
        elif WARNING_LINE_RE.search(s):
            turn.warnings.append(s)
        if TEST_RESULT_RE.search(s):
            turn.test_results.append(s)
        if BUILD_RESULT_RE.search(s):
            turn.build_results.append(s)
        for m in CHANGED_FILE_RE.finditer(s):
            turn.changed_files.append(m.group(1))
    turn.errors = _dedupe_keep_order(turn.errors)
    turn.warnings = _dedupe_keep_order(turn.warnings)
    turn.test_results = _dedupe_keep_order(turn.test_results)
    turn.build_results = _dedupe_keep_order(turn.build_results)
    turn.changed_files = _dedupe_keep_order(turn.changed_files)


def _trim_blank_edges(lines: list[str]) -> list[str]:
    start = 0
    end = len(lines)
    while start < end and not lines[start].strip():
        start += 1
    while end > start and not lines[end - 1].strip():
        end -= 1
    return lines[start:end]


def _extract_approval_lines(lines: list[str], mode: str = "") -> str:
    hits: list[str] = []
    for idx, line in enumerate(lines):
        if is_noise_line(line, mode):
            continue
        if APPROVAL_RE.search(line):
            window = [
                l.strip()
                for l in lines[max(0, idx - 1) : min(len(lines), idx + 2)]
                if l.strip() and not is_noise_line(l, mode)
            ]
            hits.extend(window)
    return "\n".join(_dedupe_keep_order(hits))[:600]


def _try_parse_agy_structured_json(text: str) -> ParsedTurn | None:
    """Parse documented `agy --print --output-format json|stream-json` records if present."""
    non_empty = [l.strip() for l in text.splitlines() if l.strip()]
    if not non_empty:
        return None
    if not all(l.startswith("{") and l.endswith("}") for l in non_empty):
        return None
    parsed_objs: list[dict] = []
    for line in non_empty:
        try:
            obj = json.loads(line)
        except Exception:
            return None
        if not isinstance(obj, dict):
            return None
        parsed_objs.append(obj)

    turn = ParsedTurn(cli="AGY", state="running", structured_source=True)
    for obj in parsed_objs:
        etype = str(obj.get("type") or obj.get("event") or "").lower()
        status = str(obj.get("status") or "").lower()
        if etype in {"tool_use", "tool_call"}:
            name = str(obj.get("name") or obj.get("tool") or "tool")
            turn.tool_calls.append(name)
        elif etype in {"tool_result"}:
            content = str(obj.get("content") or obj.get("output") or "").strip()
            if content:
                turn.tool_results.append(content[:400])
        elif etype in {"error"} or status == "error":
            err = str(obj.get("error") or obj.get("message") or obj.get("response") or "").strip()
            if err:
                turn.errors.append(err)
            turn.state = "failed"
        elif etype in {"result", "final"} or "result" in obj or "response" in obj:
            resp = str(obj.get("result") or obj.get("response") or obj.get("text") or "").strip()
            if resp:
                turn.assistant_final = resp
            if turn.state != "failed":
                turn.state = "completed"
    if turn.assistant_final:
        _extract_evidence(turn.assistant_final.splitlines(), turn)
    turn.tool_calls = _dedupe_keep_order(turn.tool_calls)
    return turn


def _parse_cli_tui(
    mode: str,
    text: str,
    pane_cmd: str,
    *,
    previous_status: str = "idle",
    pending_interrupt: bool = False,
    known_cli_running: bool = True,
) -> ParsedTurn:
    turn = ParsedTurn(cli=mode, state="idle")
    cmd = (pane_cmd or "").rsplit("/", 1)[-1].strip().lower()
    raw_lines = text.splitlines()
    non_empty = [l for l in raw_lines if l.strip()]
    tail_text = "\n".join(non_empty[-12:])

    # Exited CLI returning to shell prompt.
    if mode in CLIS and cmd in SHELL_COMMANDS and known_cli_running:
        turn.state = "exited"
        turn.note = f"pane command is {cmd}"
        _extract_evidence(non_empty[-15:], turn)
        return turn

    # Isolate the active CLI session block after the last shell command invocation.
    start_idx = 0
    for i, line in enumerate(raw_lines):
        m = SHELL_PROMPT_LINE_RE.match(line.strip())
        if m:
            cmd_part = m.group(1).strip().lower()
            if any(tok in cmd_part for tok in (mode.lower(), "--conversation", "--session", "resume")):
                start_idx = i + 1
    session_lines = raw_lines[start_idx:]

    # Check for interactive modal panel rendered below a bare `>` prompt (e.g. AGY /usage, /context, /help).
    last_bare_idx = -1
    for i, line in enumerate(session_lines):
        if BARE_PROMPT_RE.match(line.strip()):
            last_bare_idx = i
    if last_bare_idx >= 0 and last_bare_idx < len(session_lines) - 1:
        below_lines = session_lines[last_bare_idx + 1 :]
        has_modal_header = any(MODAL_HEADER_RE.match(l) for l in below_lines)
        has_modal_footer = any(MODAL_FOOTER_RE.search(l) for l in below_lines)
        if has_modal_header or has_modal_footer:
            panel_lines: list[str] = []
            for pl in below_lines:
                ps = pl.strip()
                if not ps:
                    if panel_lines and panel_lines[-1] != "":
                        panel_lines.append("")
                    continue
                if (
                    BOX_LINE_RE.match(ps)
                    or MODAL_FOOTER_RE.search(ps)
                    or AGY_STATUS_BAR_RE.search(ps)
                    or SCROLL_COUNTER_RE.match(ps)
                    or ACCOUNT_LINE_RE.match(ps)
                ):
                    turn.suppressed_noise_count += 1
                    continue
                mh = MODAL_HEADER_RE.match(pl)
                if mh:
                    panel_lines.append(mh.group(1).strip())
                else:
                    # Drop wide TUI progress bars that wrap badly on mobile; keep exact values.
                    cleaned_pl = BLOCK_BAR_RE.sub("", ps)
                    if cleaned_pl.strip():
                        panel_lines.append(cleaned_pl.strip())
            panel_lines = _trim_blank_edges(panel_lines)
            if len(panel_lines) > 25:
                hidden = len(panel_lines) - 25
                panel_lines = panel_lines[:25] + [f"… (+{hidden} baris lagi)"]
            if panel_lines:
                turn.assistant_final = "\n".join(panel_lines).strip()
                turn.state = "completed"
                turn.note = "modal_panel"
                return turn

    # Detect interactive startup menus (e.g. Codex "Update available ... enter continue · esc skip")
    # so they trigger a clean waiting notification instead of a fake "running" heartbeat.
    if CODEX_MENU_FOOTER_RE.search(tail_text):
        header_line = next((l.strip() for l in non_empty if "update available" in l.lower()), "")
        turn.state = "waiting_input"
        turn.approval_prompt = (
            f"{header_line}\nTap Esc untuk skip." if header_line else "Menu interaktif terbuka. Tap Enter atau Esc."
        )
        return turn

    # Track the last user prompt inside the active CLI session.
    last_prompt_idx = -1
    for i, line in enumerate(session_lines):
        stripped = line.strip()
        if AGY_STATUS_BAR_RE.search(stripped) or BARE_PROMPT_RE.match(stripped) or MENU_CHOICE_PROMPT_RE.match(line):
            continue
        m = USER_PROMPT_RE.match(line)
        if m:
            candidate = m.group(1).strip()
            if candidate and not candidate.lower().startswith("auto mode:") and not CODEX_IDLE_LINE_RE.search(candidate):
                last_prompt_idx = i
                turn.user_prompt = candidate

    content_lines = session_lines[last_prompt_idx + 1 :] if last_prompt_idx >= 0 else session_lines
    assistant_lines: list[str] = []
    seen_tool_or_thought = False
    has_idle_prompt = False

    for line in content_lines:
        stripped = line.strip()
        if not stripped:
            if assistant_lines and assistant_lines[-1] != "":
                assistant_lines.append("")
            continue

        # Tool call markers (never treated as final assistant answer).
        tm = AGY_TOOL_RE.match(line)
        if tm:
            seen_tool_or_thought = True
            tool_label = re.sub(r"\s*\(ctrl\+o to expand\)\s*$", "", f"{tm.group(1)}{tm.group(2)}", flags=re.I).strip()
            turn.tool_calls.append(tool_label)
            continue

        # Check idle prompt footer (signals end of current turn).
        if BARE_PROMPT_RE.match(stripped):
            has_idle_prompt = True
            turn.suppressed_noise_count += 1
            continue
        if any(p.search(stripped) for p in IDLE_PATTERNS.get(mode, ())):
            has_idle_prompt = True
            turn.suppressed_noise_count += 1
            continue

        if is_noise_line(line, mode):
            if AGY_THOUGHT_RE.match(stripped):
                seen_tool_or_thought = True
            turn.suppressed_noise_count += 1
            continue

        # Keep meaningful lines (deduplicate consecutive identical lines from redraws).
        if assistant_lines and assistant_lines[-1] == line.rstrip():
            turn.suppressed_noise_count += 1
            continue
        # Drop stray CLI launch command echoes like `/home/.../agy --conversation ...`
        if stripped.startswith("/") and ("--conversation" in stripped or "--session" in stripped):
            turn.suppressed_noise_count += 1
            continue
        # Drop single-line cwd banner right after logo (e.g. `/mnt/c/...` before any prompt)
        if last_prompt_idx < 0 and not seen_tool_or_thought and stripped.startswith("/") and " " not in stripped:
            turn.suppressed_noise_count += 1
            continue
        assistant_lines.append(line.rstrip())

    assistant_lines = _trim_blank_edges(assistant_lines)
    # Remove any trailing spinner/processing text if present.
    clean_assistant = "\n".join(assistant_lines).strip()
    if assistant_lines:
        _extract_evidence(assistant_lines, turn)
    turn.tool_calls = _dedupe_keep_order(turn.tool_calls)
    for tc in turn.tool_calls:
        for fm in CHANGED_FILE_RE.finditer(tc):
            turn.changed_files.append(fm.group(1))
    turn.changed_files = _dedupe_keep_order(turn.changed_files)

    # Check approval/permission prompt first on noise-stripped lines (never banners or box lines).
    filtered_tail_lines = [l for l in non_empty[-12:] if not is_noise_line(l, mode)]
    filtered_tail_text = "\n".join(filtered_tail_lines)
    if APPROVAL_RE.search(filtered_tail_text):
        turn.state = "waiting_input"
        turn.approval_prompt = _extract_approval_lines(filtered_tail_lines, mode)
        if clean_assistant:
            turn.intermediate_output.append(clean_assistant)
        return turn

    # Check active processing indicators.
    processing_tail = "\n".join(non_empty[-8:])
    if PROCESSING_RE.search(processing_tail) or SPINNER_RE.search(processing_tail):
        turn.state = "running"
        if clean_assistant:
            turn.intermediate_output.append(clean_assistant)
        return turn

    # Interrupted by user.
    if pending_interrupt or INTERRUPT_RE.search(tail_text):
        turn.state = "interrupted"
        turn.assistant_final = clean_assistant
        return turn

    # Idle prompt visible => turn finished (or waiting at initial prompt).
    if has_idle_prompt or any(p.search(tail_text) for p in IDLE_PATTERNS.get(mode, ())):
        if clean_assistant:
            turn.assistant_final = clean_assistant
            if FAILED_RE.search("\n".join(non_empty[-12:])) or (
                turn.errors and re.search(r"(?i)(gagal|command failed|traceback|exception:|no such directory)", clean_assistant)
            ):
                turn.state = "failed"
            elif previous_status == "running" or seen_tool_or_thought or turn.user_prompt:
                turn.state = "completed"
            else:
                turn.state = "idle"
        else:
            if FAILED_RE.search("\n".join(non_empty[-8:])) or turn.errors:
                turn.state = "failed"
            else:
                turn.state = "idle" if last_prompt_idx < 0 else ("completed" if previous_status == "running" else "idle")
        return turn

    # No idle prompt, no spinner: check explicit error.
    if FAILED_RE.search("\n".join(non_empty[-8:])):
        turn.state = "failed"
        turn.assistant_final = clean_assistant
        return turn

    if not non_empty:
        turn.state = "initializing"
        return turn

    if clean_assistant:
        turn.intermediate_output.append(clean_assistant)
    turn.state = "initializing" if not is_cli_command(pane_cmd) and last_prompt_idx < 0 else "running"
    return turn


def parse_shell_output(
    text: str,
    pane_cmd: str,
    *,
    previous_status: str = "idle",
    pending_interrupt: bool = False,
) -> ParsedTurn:
    turn = ParsedTurn(cli="SHELL", state="idle")
    lines = text.splitlines()
    if not lines or not any(l.strip() for l in lines):
        return turn

    # Find last command executed in shell.
    last_prompt_idx = -1
    cmd_start_idx = -1
    for i, line in enumerate(lines):
        stripped = line.strip()
        m = SHELL_PROMPT_LINE_RE.match(stripped)
        if m:
            if m.group(1).strip():
                cmd_start_idx = i
                turn.user_prompt = m.group(1).strip()
            last_prompt_idx = i
        elif SIMPLE_SHELL_PROMPT_RE.match(stripped):
            last_prompt_idx = i

    if cmd_start_idx >= 0:
        end_idx = last_prompt_idx if last_prompt_idx > cmd_start_idx else len(lines)
        body_lines = _trim_blank_edges(lines[cmd_start_idx + 1 : end_idx])
    else:
        body_lines = [l for l in lines if not SIMPLE_SHELL_PROMPT_RE.match(l.strip())]
        body_lines = _trim_blank_edges(body_lines)

    filtered: list[str] = []
    for l in body_lines:
        if BOX_LINE_RE.match(l.strip()) or SPINNER_RE.search(l):
            turn.suppressed_noise_count += 1
            continue
        filtered.append(l.rstrip())

    body = "\n".join(filtered).strip()
    if filtered:
        _extract_evidence(filtered, turn)

    tail_text = "\n".join(l for l in lines[-8:] if l.strip())
    if pending_interrupt or INTERRUPT_RE.search(tail_text):
        turn.state = "interrupted"
        turn.assistant_final = body
        return turn
    if APPROVAL_RE.search(tail_text):
        turn.state = "waiting_input"
        turn.approval_prompt = _extract_approval_lines(lines[-10:])
        return turn
    if FAILED_RE.search("\n".join(filtered[-8:])) or (turn.errors and last_prompt_idx > cmd_start_idx):
        turn.state = "failed"
        turn.assistant_final = body
        return turn
    if last_prompt_idx > cmd_start_idx and cmd_start_idx >= 0:
        turn.state = "completed" if body else "idle"
        turn.assistant_final = body
        return turn
    if body:
        turn.assistant_final = body
        turn.state = "completed" if previous_status == "running" else "idle"
    return turn


def parse_agy_output(
    text: str,
    pane_cmd: str,
    *,
    previous_status: str = "idle",
    pending_interrupt: bool = False,
    known_cli_running: bool = True,
) -> ParsedTurn:
    structured = _try_parse_agy_structured_json(text)
    if structured is not None:
        return structured
    return _parse_cli_tui(
        "AGY",
        text,
        pane_cmd,
        previous_status=previous_status,
        pending_interrupt=pending_interrupt,
        known_cli_running=known_cli_running,
    )


def parse_codex_output(
    text: str,
    pane_cmd: str,
    *,
    previous_status: str = "idle",
    pending_interrupt: bool = False,
    known_cli_running: bool = True,
) -> ParsedTurn:
    return _parse_cli_tui(
        "CODEX",
        text,
        pane_cmd,
        previous_status=previous_status,
        pending_interrupt=pending_interrupt,
        known_cli_running=known_cli_running,
    )


def parse_opencode_output(
    text: str,
    pane_cmd: str,
    *,
    previous_status: str = "idle",
    pending_interrupt: bool = False,
    known_cli_running: bool = True,
) -> ParsedTurn:
    return _parse_cli_tui(
        "OPENCODE",
        text,
        pane_cmd,
        previous_status=previous_status,
        pending_interrupt=pending_interrupt,
        known_cli_running=known_cli_running,
    )


def parse_cli_output(
    mode: str,
    clean_text: str,
    pane_cmd: str,
    *,
    previous_status: str = "idle",
    pending_interrupt: bool = False,
    known_cli_running: bool = True,
) -> ParsedTurn:
    mode = (mode or "SHELL").upper()
    if mode == "AGY":
        return parse_agy_output(
            clean_text,
            pane_cmd,
            previous_status=previous_status,
            pending_interrupt=pending_interrupt,
            known_cli_running=known_cli_running,
        )
    if mode == "CODEX":
        return parse_codex_output(
            clean_text,
            pane_cmd,
            previous_status=previous_status,
            pending_interrupt=pending_interrupt,
            known_cli_running=known_cli_running,
        )
    if mode == "OPENCODE":
        return parse_opencode_output(
            clean_text,
            pane_cmd,
            previous_status=previous_status,
            pending_interrupt=pending_interrupt,
            known_cli_running=known_cli_running,
        )
    return parse_shell_output(
        clean_text,
        pane_cmd,
        previous_status=previous_status,
        pending_interrupt=pending_interrupt,
    )
