#!/usr/bin/env python3
"""Read-only audit comparing state.json topics against owned tmux sessions.

Security & safety guarantees:
- Pure Python stdlib + read-only `tmux list-sessions` invocation (shell=False).
- Never modifies state.json, never kills/restarts sessions, never touches network.
- Strictly ignores tmux sessions outside --prefix (recommended trailing '_' or '-').
- Explicitly reports tmux status (ok / no_server / unavailable / error) so a
  missing server or permission error is never misreported as empty owned sessions.

Usage:
    python3 orphan_audit.py --state state.json --prefix tgorch_
    python3 orphan_audit.py --state state.json --prefix tgorch_ --json
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

DEFAULT_MAX_STATE_BYTES = 5 * 1024 * 1024  # 5 MiB
TMUX_TIMEOUT_SECONDS = 10
PREFIX_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_-]{1,31}\Z")


def list_tmux_sessions(timeout: int = TMUX_TIMEOUT_SECONDS) -> tuple[list[str], str, str]:
    """Return (session_names, status, detail) using read-only `tmux list-sessions`."""
    try:
        proc = subprocess.run(
            ["tmux", "list-sessions", "-F", "#{session_name}"],
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
    except FileNotFoundError:
        return ([], "unavailable", "tmux binary not found in PATH")
    except subprocess.TimeoutExpired:
        return ([], "error", f"tmux list-sessions timed out after {timeout}s")
    except OSError as exc:
        return ([], "error", f"OS error invoking tmux: {exc}")

    if proc.returncode != 0:
        err = (proc.stderr or "").strip()
        lower = err.lower()
        is_perm_err = "permission denied" in lower or "operation not permitted" in lower
        is_no_server = (
            not is_perm_err
            and (
                "no server running" in lower
                or "failed to connect to server" in lower
                or ("error connecting" in lower and "no such file or directory" in lower)
            )
        )
        if is_no_server:
            return ([], "no_server", err or "no tmux server running")
        return ([], "error", err or f"tmux exited with code {proc.returncode}")

    sessions = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    return (sessions, "ok", "")


def load_topics(state_path: Path, max_bytes: int = DEFAULT_MAX_STATE_BYTES) -> list[object]:
    """Load topic entries from state.json safely using a bounded binary read."""
    with state_path.open("rb") as fh:
        raw = fh.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise ValueError(f"State file exceeds limit of {max_bytes} bytes.")

    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("State JSON root must be an object.")
    topics = data.get("topics", {})
    if isinstance(topics, dict):
        return list(topics.values())
    if isinstance(topics, list):
        return topics
    raise ValueError("State JSON 'topics' field must be an object or array.")


def _safe_sort_key(entry: object) -> tuple[int, int, str]:
    if isinstance(entry, dict):
        tid = entry.get("topic_id")
        if isinstance(tid, int) and not isinstance(tid, bool):
            return (0, tid, "")
        return (1, 0, str(tid))
    return (2, 0, str(entry))


def _is_suspected_missing(topic: dict[str, object]) -> bool:
    """Accept canonical `topic_missing_suspected` and documented alias `suspected_missing`."""
    return topic.get("topic_missing_suspected") is True or topic.get("suspected_missing") is True


def audit(
    topics: list[object],
    all_sessions: list[str],
    prefix: str,
    *,
    tmux_status: str = "ok",
    tmux_detail: str = "",
) -> dict[str, object]:
    owned_live = {s for s in all_sessions if s.startswith(prefix)}
    tracked_sessions: set[str] = set()
    seen_topic_ids: set[int] = set()
    missing_tmux: list[dict[str, object]] = []
    closed_topics: list[dict[str, object]] = []
    suspected_missing: list[dict[str, object]] = []
    invalid_bindings: list[dict[str, object]] = []

    for topic in sorted(topics, key=_safe_sort_key):
        if not isinstance(topic, dict):
            invalid_bindings.append({"entry": repr(topic), "reason": "topic entry is not an object"})
            continue

        tid = topic.get("topic_id")
        session = str(topic.get("tmux_session", ""))
        if not isinstance(tid, int) or isinstance(tid, bool) or tid <= 0:
            invalid_bindings.append({"topic_id": tid, "tmux_session": session, "reason": "invalid topic_id"})
            continue
        if tid in seen_topic_ids:
            invalid_bindings.append({"topic_id": tid, "tmux_session": session, "reason": "duplicate topic_id"})
            continue
        seen_topic_ids.add(tid)

        expected = f"{prefix}{tid}"
        if not session.startswith(prefix) or session != expected:
            invalid_bindings.append({"topic_id": tid, "tmux_session": session, "expected": expected})
            continue

        tracked_sessions.add(session)
        if tmux_status in {"ok", "no_server"} and session not in owned_live:
            missing_tmux.append({"topic_id": tid, "tmux_session": session})
        if topic.get("topic_closed") is True:
            closed_topics.append({"topic_id": tid, "tmux_session": session})
        if _is_suspected_missing(topic):
            suspected_missing.append({"topic_id": tid, "tmux_session": session})

    orphan_tmux = sorted(owned_live - tracked_sessions) if tmux_status == "ok" else []
    return {
        "prefix": prefix,
        "tmux_status": tmux_status,
        "tmux_detail": tmux_detail,
        "owned_live_count": len(owned_live),
        "orphan_tmux_sessions": orphan_tmux,
        "missing_tmux_topics": missing_tmux,
        "closed_topics": closed_topics,
        "suspected_missing_topics": suspected_missing,
        "invalid_bindings": invalid_bindings,
    }


def validate_prefix(prefix: str) -> bool:
    return bool(PREFIX_RE.fullmatch(prefix))


def main() -> int:
    parser = argparse.ArgumentParser(description="Read-only orphan audit for owned tmux sessions.")
    parser.add_argument("--state", required=True, type=Path, help="Path to state.json")
    parser.add_argument("--prefix", default="tgorch_", help="Required session prefix (default: tgorch_)")
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    parser.add_argument(
        "--max-state-bytes",
        type=int,
        default=DEFAULT_MAX_STATE_BYTES,
        help=f"Maximum state.json size in bytes (default: {DEFAULT_MAX_STATE_BYTES}).",
    )
    args = parser.parse_args()

    if not validate_prefix(args.prefix):
        print(
            "Error: --prefix must match \\A[A-Za-z0-9][A-Za-z0-9_-]{1,31}\\Z "
            "(no spaces, dots, colons, newlines, or leading dash).",
            file=sys.stderr,
        )
        return 2
    if args.max_state_bytes < 1:
        print("Error: --max-state-bytes must be a positive integer.", file=sys.stderr)
        return 2

    try:
        topics = load_topics(args.state, max_bytes=args.max_state_bytes)
    except (FileNotFoundError, IsADirectoryError, ValueError, json.JSONDecodeError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    sessions, tmux_status, tmux_detail = list_tmux_sessions()
    report = audit(topics, sessions, args.prefix, tmux_status=tmux_status, tmux_detail=tmux_detail)

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        status_note = f" ({tmux_detail})" if tmux_detail else ""
        print(
            f"Prefix: {report['prefix']} | tmux: {tmux_status}{status_note} "
            f"| Owned live sessions: {report['owned_live_count']}"
        )
        for key in (
            "orphan_tmux_sessions",
            "missing_tmux_topics",
            "closed_topics",
            "suspected_missing_topics",
            "invalid_bindings",
        ):
            items = report[key]
            print(f"- {key}: {len(items)}" + (f" -> {items}" if items else ""))
    return 1 if tmux_status in {"unavailable", "error"} else 0


if __name__ == "__main__":
    raise SystemExit(main())
