"""Persistent state management with atomic JSON writes."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(slots=True)
class TopicState:
    topic_id: int
    name: str
    tmux_session: str
    workdir: str
    mode: str = "SHELL"  # SHELL | AGY | CODEX | OPENCODE
    status: str = "idle"  # running | idle | exited
    created_at: str = field(default_factory=utc_now)
    last_activity: str = field(default_factory=utc_now)
    last_output: str = ""
    control_message_id: int | None = None
    ui_nonce: str = ""
    cli_seen: bool = False
    last_event: str = ""
    last_completion_at: str = ""
    last_event_fingerprint: str = ""
    progress_sent_at: str = ""
    topic_closed: bool = False
    topic_closed_at: str = ""
    topic_missing_suspected: bool = False
    topic_missing_reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TopicState":
        return cls(
            topic_id=int(data["topic_id"]),
            name=str(data["name"]),
            tmux_session=str(data["tmux_session"]),
            workdir=str(data["workdir"]),
            mode=str(data.get("mode", "SHELL")),
            status=str(data.get("status", "idle")),
            created_at=str(data.get("created_at", utc_now())),
            last_activity=str(data.get("last_activity", utc_now())),
            last_output=str(data.get("last_output", "")),
            control_message_id=int(data["control_message_id"]) if data.get("control_message_id") else None,
            ui_nonce=str(data.get("ui_nonce", "")),
            cli_seen=bool(data.get("cli_seen", False)),
            last_event=str(data.get("last_event", "")),
            last_completion_at=str(data.get("last_completion_at", "")),
            last_event_fingerprint=str(data.get("last_event_fingerprint", "")),
            progress_sent_at=str(data.get("progress_sent_at", "")),
            topic_closed=bool(data.get("topic_closed", False)),
            topic_closed_at=str(data.get("topic_closed_at", "")),
            topic_missing_suspected=bool(data.get("topic_missing_suspected", False)),
            topic_missing_reason=str(data.get("topic_missing_reason", "")),
        )


@dataclass(slots=True)
class AppState:
    dashboard_message_id: int | None = None
    topics: dict[int, TopicState] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "dashboard_message_id": self.dashboard_message_id,
            "topics": {str(k): v.to_dict() for k, v in self.topics.items()},
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AppState":
        topics_raw = data.get("topics", {}) or {}
        topics: dict[int, TopicState] = {}
        for key, value in topics_raw.items():
            try:
                tid = int(key)
                topics[tid] = TopicState.from_dict(value)
            except Exception:
                continue
        dash = data.get("dashboard_message_id")
        return cls(dashboard_message_id=int(dash) if dash is not None else None, topics=topics)


class StateManager:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = asyncio.Lock()
        self.state = AppState()

    async def load(self) -> AppState:
        async with self._lock:
            if not self.path.exists():
                self.state = AppState()
                return self.state
            try:
                text = self.path.read_text(encoding="utf-8")
                data = json.loads(text) if text.strip() else {}
                self.state = AppState.from_dict(data)
            except Exception:
                # Preserve corrupt file as backup for manual inspection.
                backup = self.path.with_suffix(".corrupt.json")
                try:
                    self.path.replace(backup)
                except Exception:
                    pass
                self.state = AppState()
            return self.state

    async def save(self) -> None:
        async with self._lock:
            self._atomic_write(self.state.to_dict())

    def _atomic_write(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".tmp-state-", dir=str(self.path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_name, self.path)
        finally:
            if os.path.exists(tmp_name):
                try:
                    os.remove(tmp_name)
                except Exception:
                    pass

    async def get_topic(self, topic_id: int) -> TopicState | None:
        async with self._lock:
            return self.state.topics.get(topic_id)

    async def upsert_topic(self, topic: TopicState) -> None:
        async with self._lock:
            self.state.topics[topic.topic_id] = topic
            self._atomic_write(self.state.to_dict())

    async def remove_topic(self, topic_id: int) -> TopicState | None:
        async with self._lock:
            removed = self.state.topics.pop(topic_id, None)
            self._atomic_write(self.state.to_dict())
            return removed

    async def list_topics(self) -> list[TopicState]:
        async with self._lock:
            return list(self.state.topics.values())

    async def set_dashboard_message_id(self, message_id: int | None) -> None:
        async with self._lock:
            self.state.dashboard_message_id = message_id
            self._atomic_write(self.state.to_dict())

    async def get_dashboard_message_id(self) -> int | None:
        async with self._lock:
            return self.state.dashboard_message_id
