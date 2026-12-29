"""Telegram native forum topic lifecycle helpers and orphan detection."""

from __future__ import annotations

import html
from dataclasses import dataclass, field
from typing import Any, Callable

from .state_manager import TopicState

TELEGRAM_TOPIC_API_NOTE = (
    "Telegram Bot API 8.2 (python-telegram-bot 21.10) exposes forum topic service messages "
    "for created, edited, closed, and reopened topics, plus general topic hide/unhide. "
    "It does NOT provide a forum_topic_deleted event or a getForumTopics listing method. "
    "Deleted topics therefore cannot be detected reliably from Telegram events alone."
)

_THREAD_NOT_FOUND_MARKERS = (
    "message thread not found",
    "topic not found",
    "topic_deleted",
    "thread_not_found",
)


def is_topic_thread_not_found_error(exc: Exception | str) -> bool:
    """Return True if a Telegram error indicates a missing/deleted forum topic thread.

    This is used solely for passive diagnostic flagging. Because API errors can be
    transient or ambiguous, callers must NOT auto-kill tmux sessions based on this.
    """
    text = str(exc).lower()
    return any(marker in text for marker in _THREAD_NOT_FOUND_MARKERS)


def classify_topic_service_event(message: Any) -> tuple[str, int | None]:
    """Classify a Telegram forum topic service message into (event_type, topic_id).

    Returns event_type in {"closed", "reopened", "edited", "created", "unknown"}.
    """
    if message is None:
        return ("unknown", None)
    raw_tid = getattr(message, "message_thread_id", None)
    topic_id = raw_tid if isinstance(raw_tid, int) and not isinstance(raw_tid, bool) and raw_tid > 0 else None

    if getattr(message, "forum_topic_closed", None) is not None:
        return ("closed", topic_id)
    if getattr(message, "forum_topic_reopened", None) is not None:
        return ("reopened", topic_id)
    if getattr(message, "forum_topic_edited", None) is not None:
        return ("edited", topic_id)
    if getattr(message, "forum_topic_created", None) is not None:
        return ("created", topic_id)
    return ("unknown", topic_id)


@dataclass(slots=True)
class OrphanReport:
    orphan_tmux_sessions: list[str] = field(default_factory=list)
    missing_tmux_topics: list[TopicState] = field(default_factory=list)
    closed_topics: list[TopicState] = field(default_factory=list)
    suspected_missing_topics: list[TopicState] = field(default_factory=list)
    invalid_bindings: list[TopicState] = field(default_factory=list)

    @property
    def has_findings(self) -> bool:
        return bool(
            self.orphan_tmux_sessions
            or self.missing_tmux_topics
            or self.closed_topics
            or self.suspected_missing_topics
            or self.invalid_bindings
        )


def audit_orphans(
    topics: list[TopicState],
    owned_sessions: list[str],
    owns_fn: Callable[[str], bool],
    make_session_name_fn: Callable[[int], str],
) -> OrphanReport:
    """Compare state.json topics with owned tmux sessions without mutating anything.

    Sessions outside the configured prefix are filtered out by owns_fn and never reported.
    """
    owned_set = {s for s in owned_sessions if owns_fn(s)}
    tracked_sessions: set[str] = set()
    report = OrphanReport()

    for topic in sorted(topics, key=lambda t: t.topic_id):
        expected = make_session_name_fn(topic.topic_id)
        if not owns_fn(topic.tmux_session) or topic.tmux_session != expected:
            report.invalid_bindings.append(topic)
            continue

        tracked_sessions.add(topic.tmux_session)
        if topic.tmux_session not in owned_set:
            report.missing_tmux_topics.append(topic)
        if topic.topic_closed:
            report.closed_topics.append(topic)
        if topic.topic_missing_suspected:
            report.suspected_missing_topics.append(topic)

    report.orphan_tmux_sessions = sorted(s for s in owned_set if s not in tracked_sessions)
    return report


def format_orphan_report(report: OrphanReport, prefix: str = "tgorch") -> str:
    """Render a compact, mobile-friendly HTML orphan audit report."""
    lines: list[str] = ["<b>Audit Tab &amp; Sesi</b>"]
    if not report.has_findings:
        lines.append("Semua bersih. Tidak ada sesi yatim.")
    else:
        if report.orphan_tmux_sessions:
            lines.append("")
            lines.append(f"<b>Sesi yatim ({len(report.orphan_tmux_sessions)}):</b>")
            for sess in report.orphan_tmux_sessions:
                lines.append(f"• <code>{html.escape(sess)}</code>")
        if report.closed_topics:
            lines.append("")
            lines.append(f"<b>Topic tertutup ({len(report.closed_topics)}):</b>")
            for t in report.closed_topics:
                lines.append(f"• ID <code>{t.topic_id}</code> · {html.escape(t.name)}")
        if report.suspected_missing_topics:
            lines.append("")
            lines.append(f"<b>Topic diduga terhapus ({len(report.suspected_missing_topics)}):</b>")
            for t in report.suspected_missing_topics:
                lines.append(f"• ID <code>{t.topic_id}</code> · {html.escape(t.name)}")
        if report.missing_tmux_topics:
            lines.append("")
            lines.append(f"<b>State tanpa sesi tmux ({len(report.missing_tmux_topics)}):</b>")
            for t in report.missing_tmux_topics:
                lines.append(f"• ID <code>{t.topic_id}</code> · {html.escape(t.name)}")
        if report.invalid_bindings:
            lines.append("")
            lines.append(f"<b>Binding tidak valid ({len(report.invalid_bindings)}):</b>")
            for t in report.invalid_bindings:
                lines.append(f"• ID <code>{t.topic_id}</code> → <code>{html.escape(t.tmux_session)}</code>")

    lines.append("")
    lines.append(f"<i>Scope: <code>{html.escape(prefix)}_*</code> · Bot API tidak kirim event forum_topic_deleted.</i>")
    return "\n".join(lines).rstrip()
