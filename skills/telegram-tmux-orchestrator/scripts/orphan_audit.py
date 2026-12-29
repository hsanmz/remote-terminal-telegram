#!/usr/bin/env python3
"""Read-only audit comparing state.json topics against owned tmux sessions.

Never modifies state.json, never kills any session, and ignores all tmux
sessions outside --prefix.

Usage:
    python3 orphan_audit.py --state state.json --prefix tgorch_
    python3 orphan_audit.py --state state.json --prefix tgorch_ --json
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path


def list_tmux_sessions() -> list[str]:
    proc = subprocess.run(
        ["tmux", "list-sessions", "-F", "#{session_name}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return []
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def load_topics(state_path: Path) -> list[dict]:
    if not state_path.exists():
        return []
    data = json.loads(state_path.read_text(encoding="utf-8"))
    topics = data.get("topics", {})
    if isinstance(topics, dict):
        return list(topics.values())
    if isinstance(topics, list):
        return topics
    return []


def audit(topics: list[dict], all_sessions: list[str], prefix: str) -> dict[str, object]:
    owned_live = {s for s in all_sessions if s.startswith(prefix)}
    tracked_sessions: set[str] = set()
    missing_tmux: list[dict] = []
    closed_topics: list[dict] = []
    suspected_missing: list[dict] = []
    invalid_bindings: list[dict] = []

    for topic in sorted(topics, key=lambda t: int(t.get("topic_id", 0))):
        tid = topic.get("topic_id")
        session = str(topic.get("tmux_session", ""))
        expected = f"{prefix}{tid}"
        if not isinstance(tid, int) or isinstance(tid, bool) or session != expected:
            invalid_bindings.append({"topic_id": tid, "tmux_session": session, "expected": expected})
            continue
        tracked_sessions.add(session)
        if session not in owned_live:
            missing_tmux.append({"topic_id": tid, "tmux_session": session})
        if topic.get("topic_closed"):
            closed_topics.append({"topic_id": tid, "tmux_session": session})
        if topic.get("suspected_missing"):
            suspected_missing.append({"topic_id": tid, "tmux_session": session})

    orphan_tmux = sorted(owned_live - tracked_sessions)
    return {
        "prefix": prefix,
        "owned_live_count": len(owned_live),
        "orphan_tmux_sessions": orphan_tmux,
        "missing_tmux_topics": missing_tmux,
        "closed_topics": closed_topics,
        "suspected_missing_topics": suspected_missing,
        "invalid_bindings": invalid_bindings,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Read-only orphan audit for owned tmux sessions.")
    parser.add_argument("--state", required=True, type=Path, help="Path to state.json")
    parser.add_argument("--prefix", default="tgorch_", help="Required session prefix (default: tgorch_)")
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    args = parser.parse_args()

    if not args.prefix or len(args.prefix) < 2:
        print("Error: --prefix must be at least 2 characters.", file=sys.stderr)
        return 2

    report = audit(load_topics(args.state), list_tmux_sessions(), args.prefix)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"Prefix: {report['prefix']} | Owned live sessions: {report['owned_live_count']}")
        for key in (
            "orphan_tmux_sessions",
            "missing_tmux_topics",
            "closed_topics",
            "suspected_missing_topics",
            "invalid_bindings",
        ):
            items = report[key]
            print(f"- {key}: {len(items)}" + (f" -> {items}" if items else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
