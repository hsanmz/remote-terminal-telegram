"""Dashboard generation and updates."""

from __future__ import annotations

import html
import logging
from datetime import datetime, timezone

from telegram import Bot
from telegram.constants import ParseMode
from telegram.error import TelegramError

from .state_manager import TopicState

logger = logging.getLogger(__name__)


def _fmt_time(iso: str) -> str:
    try:
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
    except Exception:
        return iso


STATUS_LABELS = {
    "running": "Running",
    "idle": "Idle",
    "waiting": "Waiting",
    "exited": "Exited",
    "failed": "Failed",
    "interrupted": "Interrupted",
}


def render_dashboard(
    topics: list[TopicState],
    quota: str = "Unavailable",
    quota_synced_at: str | None = None,
) -> str:
    lines: list[str] = []
    lines.append("<b>Telegram Terminal Orchestrator</b>")
    lines.append("")
    active_topics = [t for t in topics if not t.topic_closed and not t.topic_missing_suspected]
    closed_topics = [t for t in topics if t.topic_closed]
    suspected_topics = [t for t in topics if not t.topic_closed and t.topic_missing_suspected]

    lines.append(f"<b>Active tabs:</b> {len(active_topics)}")
    if closed_topics:
        lines.append(f"<b>Closed topics (paused):</b> {len(closed_topics)}")
    if suspected_topics:
        lines.append(f"<b>Unverified/missing topics:</b> {len(suspected_topics)} (run /orphans)")
    quota_text = html.escape(quota)
    if quota == "Unavailable":
        quota_text = "Unavailable"
    elif quota_synced_at:
        quota_text += f" (synced {html.escape(quota_synced_at)})"
    lines.append(f"<b>Quota:</b> {quota_text}")
    if quota == "Unavailable":
        lines.append("Quota sources: AGY verified via `agy usage`; Codex and OpenCode unsupported.")
    lines.append("")
    if not active_topics:
        lines.append("No active tabs.")
        return "\n".join(lines)

    for t in sorted(active_topics, key=lambda x: x.topic_id):
        name = html.escape(t.name)
        workdir = html.escape(t.workdir)
        mode = html.escape(t.mode)
        status = html.escape(STATUS_LABELS.get(t.status, t.status))
        session = html.escape(t.tmux_session)
        last = html.escape(_fmt_time(t.last_activity))
        lines.append(f"<b>{name}</b>")
        lines.append(f"Topic ID: <code>{t.topic_id}</code> · Active CLI: <code>{mode}</code> · Status: <code>{status}</code>")
        lines.append(f"Dir: <code>{workdir}</code>")
        lines.append(f"Last activity: {last}")
        lines.append("")
    return "\n".join(lines).rstrip()


async def publish_dashboard(
    bot: Bot,
    chat_id: int,
    topics: list[TopicState],
    dashboard_message_id: int | None,
    quota: str = "Unavailable",
    quota_synced_at: str | None = None,
) -> int | None:
    text = render_dashboard(topics, quota=quota, quota_synced_at=quota_synced_at)
    if dashboard_message_id is not None:
        try:
            await bot.edit_message_text(
                chat_id=chat_id,
                message_id=dashboard_message_id,
                text=text,
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
            )
            return dashboard_message_id
        except TelegramError as exc:
            if "message is not modified" in str(exc).lower():
                return dashboard_message_id
            logger.warning("Dashboard edit failed, will create a new one: %s", exc)

    try:
        msg = await bot.send_message(
            chat_id=chat_id,
            text=text,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )
        try:
            await bot.pin_chat_message(chat_id=chat_id, message_id=msg.message_id, disable_notification=True)
        except TelegramError as exc:
            logger.warning("Failed to pin dashboard: %s", exc)
        return msg.message_id
    except TelegramError as exc:
        logger.error("Failed to publish dashboard: %s", exc)
        return dashboard_message_id
