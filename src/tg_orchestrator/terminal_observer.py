"""Layer 1: Internal terminal observation per topic (never sends to Telegram)."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from .output_text import clean_terminal_text


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _hash_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()[:16]


@dataclass(slots=True)
class TerminalSnapshot:
    topic_id: int
    mode: str
    tmux_session: str
    pane_command: str
    pane_path: str
    raw_text: str
    clean_text: str
    snapshot_hash: str
    stable_count: int
    captured_at: str = field(default_factory=_utc_now)


@dataclass(slots=True)
class TopicObservationState:
    last_snapshot_hash: str = ""
    last_clean_text: str = ""
    stable_count: int = 0
    last_pane_path: str = ""
    last_pane_command: str = ""


class TerminalObserver:
    """Collects isolated internal snapshots for each owned topic tmux session."""

    def __init__(self) -> None:
        self._states: dict[int, TopicObservationState] = {}

    def state_for(self, topic_id: int) -> TopicObservationState:
        st = self._states.get(topic_id)
        if st is None:
            st = TopicObservationState()
            self._states[topic_id] = st
        return st

    def clear_topic(self, topic_id: int) -> None:
        self._states.pop(topic_id, None)

    def seed(self, topic_id: int, clean_text: str = "", pane_path: str = "") -> None:
        st = self.state_for(topic_id)
        st.last_clean_text = clean_text
        st.last_snapshot_hash = _hash_text(clean_text) if clean_text else ""
        st.last_pane_path = pane_path

    async def observe(self, tmux: Any, topic: Any, capture_lines: int = 200) -> TerminalSnapshot:
        """Read-only observation of pane text, current command, and current working directory."""
        tid = topic.topic_id
        session = topic.tmux_session
        raw = await tmux.capture_output(session, capture_lines)
        clean = clean_terminal_text(raw)

        pane_cmd = ""
        if hasattr(tmux, "pane_command"):
            pane_cmd = await tmux.pane_command(session)

        pane_path = ""
        if hasattr(tmux, "pane_path"):
            pane_path = await tmux.pane_path(session)

        snap_hash = _hash_text(clean)
        st = self.state_for(tid)
        if snap_hash == st.last_snapshot_hash and clean:
            st.stable_count += 1
        else:
            st.stable_count = 1 if clean else 0
            st.last_snapshot_hash = snap_hash
        st.last_clean_text = clean
        st.last_pane_command = pane_cmd
        if pane_path:
            st.last_pane_path = pane_path

        return TerminalSnapshot(
            topic_id=tid,
            mode=str(topic.mode).upper(),
            tmux_session=session,
            pane_command=pane_cmd,
            pane_path=pane_path,
            raw_text=raw,
            clean_text=clean,
            snapshot_hash=snap_hash,
            stable_count=st.stable_count,
        )
