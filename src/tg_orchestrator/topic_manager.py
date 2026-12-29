"""Telegram Forum Topic lifecycle operations."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from telegram import Bot
from telegram.error import TelegramError

logger = logging.getLogger(__name__)


MODE_LABELS = {
    "SHELL": "SHELL",
    "AGY": "AGY",
    "CODEX": "CODEX",
    "OPENCODE": "OPENCODE",
}


def topic_title(project_name: str, mode: str) -> str:
    label = MODE_LABELS.get(mode.upper(), mode.upper())
    base = project_name.strip() or "project"
    # Telegram topic names have practical length limits; keep it short.
    max_base = 80
    if len(base) > max_base:
        base = base[:max_base].rstrip()
    return f"{base} [{label}]"


@dataclass(slots=True)
class TopicInfo:
    topic_id: int
    name: str


class TopicManager:
    def __init__(self, bot: Bot, chat_id: int) -> None:
        self.bot = bot
        self.chat_id = chat_id

    async def create_topic(self, project_name: str, mode: str = "SHELL") -> TopicInfo:
        title = topic_title(project_name, mode)
        topic = await self.bot.create_forum_topic(chat_id=self.chat_id, name=title)
        return TopicInfo(topic_id=topic.message_thread_id, name=title)

    async def rename_topic(self, topic_id: int, project_name: str, mode: str) -> str:
        title = topic_title(project_name, mode)
        try:
            await self.bot.edit_forum_topic(chat_id=self.chat_id, message_thread_id=topic_id, name=title)
        except TelegramError as exc:
            logger.warning("Failed to rename topic %s: %s", topic_id, exc)
        return title

    async def delete_topic(self, topic_id: int) -> None:
        await self.bot.delete_forum_topic(chat_id=self.chat_id, message_thread_id=topic_id)
