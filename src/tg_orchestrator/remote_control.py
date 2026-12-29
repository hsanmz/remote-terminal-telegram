"""Inline keyboard remote control, conversation picker, and model picker."""

from __future__ import annotations

import asyncio
import html
import logging
import secrets
from dataclasses import dataclass, field

from telegram import CallbackQuery, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import TelegramError
from telegram.ext import ContextTypes

from .bot import CLI_MODES, OrchestratorBot, html_escape
from .cli_output_parser import check_workdir_path
from .cli_providers import (
    Conversation,
    ModelCatalog,
    current_codex_session_id,
    list_conversations,
    list_models,
    q,
    resume_command,
)
from .remote_keyboard import (
    KEY_ACTIONS,
    KEY_MAP,
    CallbackPayload,
    build_confirm_keyboard,
    build_picker_keyboard,
    encode_callback,
    parse_callback,
    remote_header,
)
from .state_manager import TopicState, utc_now

logger = logging.getLogger(__name__)

PICKER_PAGE_SIZE = 8


@dataclass(slots=True)
class PickerCache:
    kind: str
    page: int = 0
    query: str = ""
    items: list[tuple[str, str]] = field(default_factory=list)
    pending: tuple[str, str] | None = None  # (command_to_run, description)
    note: str = ""
    workdir: str = ""
    meta: list[tuple[str, str, str]] = field(default_factory=list)  # (title, project, activity)


class RemoteControl:
    def __init__(self, orchestrator: OrchestratorBot) -> None:
        self.bot = orchestrator
        self._pickers: dict[int, PickerCache] = {}
        self._cb_locks: dict[int, asyncio.Lock] = {}

    def _cb_lock_for(self, topic_id: int) -> asyncio.Lock:
        lock = self._cb_locks.get(topic_id)
        if lock is None:
            lock = asyncio.Lock()
            self._cb_locks[topic_id] = lock
        return lock

    def _new_nonce(self, topic: TopicState) -> str:
        topic.ui_nonce = secrets.token_hex(4)
        return topic.ui_nonce

    def _clear_picker(self, topic_id: int) -> None:
        self._pickers.pop(topic_id, None)

    def _authorized_query(self, query: CallbackQuery) -> bool:
        return (
            query.from_user is not None
            and query.from_user.id == self.bot.config.allowed_user_id
            and query.message is not None
            and query.message.chat is not None
            and query.message.chat.id == self.bot.config.allowed_chat_id
        )

    async def _render_control(
        self,
        topic: TopicState,
        text: str,
        markup: InlineKeyboardMarkup,
        *,
        fresh: bool = False,
    ) -> None:
        app = self.bot._app
        if app is None:
            return
        mid = topic.control_message_id
        if fresh and mid is not None:
            if hasattr(app.bot, "delete_message"):
                try:
                    await app.bot.delete_message(chat_id=self.bot.config.allowed_chat_id, message_id=mid)
                except TelegramError:
                    pass
            mid = None
            topic.control_message_id = None
        if mid is not None:
            try:
                await app.bot.edit_message_text(
                    chat_id=self.bot.config.allowed_chat_id,
                    message_id=mid,
                    text=text,
                    reply_markup=markup,
                    parse_mode=ParseMode.HTML,
                    disable_web_page_preview=True,
                )
                return
            except TelegramError as exc:
                logger.debug("Control message edit failed, sending a new one: %s", exc)
                topic.control_message_id = None
        msg = await app.bot.send_message(
            chat_id=self.bot.config.allowed_chat_id,
            message_thread_id=topic.topic_id,
            text=text,
            reply_markup=markup,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )
        topic.control_message_id = msg.message_id
        await self.bot.state.upsert_topic(topic)

    async def _close_control(self, topic: TopicState) -> None:
        app = self.bot._app
        mid = topic.control_message_id
        if app is not None and mid is not None:
            try:
                await app.bot.delete_message(chat_id=self.bot.config.allowed_chat_id, message_id=mid)
            except TelegramError:
                pass
        topic.control_message_id = None
        topic.ui_nonce = ""
        self._clear_picker(topic.topic_id)
        await self.bot.state.upsert_topic(topic)

    async def _show_remote(self, topic: TopicState, note: str = "") -> None:
        """Update the control message with a concise status line (no full 17-button keyboard)."""
        self._clear_picker(topic.topic_id)
        topic.ui_nonce = ""
        await self.bot.state.upsert_topic(topic)
        base = remote_header(topic.name, topic.mode)
        text = f"{base}\n{html_escape(note)}" if note else base
        app = self.bot._app
        if app is None:
            return
        mid = topic.control_message_id
        if mid is not None:
            try:
                await app.bot.edit_message_text(
                    chat_id=self.bot.config.allowed_chat_id,
                    message_id=mid,
                    text=text,
                    reply_markup=None,
                    parse_mode=ParseMode.HTML,
                    disable_web_page_preview=True,
                )
                return
            except TelegramError as exc:
                logger.debug("Control message update failed: %s", exc)
                topic.control_message_id = None
        msg = await app.bot.send_message(
            chat_id=self.bot.config.allowed_chat_id,
            message_thread_id=topic.topic_id,
            text=text,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )
        topic.control_message_id = msg.message_id
        await self.bot.state.upsert_topic(topic)

    async def _active_cli(self, topic: TopicState) -> bool:
        pane = (await self.bot.tmux.pane_command(topic.tmux_session)).lower()
        name = pane.rsplit("/", 1)[-1].strip()
        if name in {"agy", "codex", "opencode"}:
            return True
        if topic.mode == "OPENCODE" and name in {"node", "bun", "init"}:
            return True
        return False

    async def _send_key(self, topic: TopicState, action: str) -> bool:
        key = KEY_MAP[action]
        if not await self.bot.tmux.session_exists(topic.tmux_session):
            topic.status = "exited"
            await self.bot.state.upsert_topic(topic)
            return False
        async with self.bot._lock_for(topic.topic_id):
            res = await self.bot.tmux.send_key(topic.tmux_session, key)
            topic.last_activity = utc_now()
            if action == "ctrl_c":
                self.bot._pending_interrupt.add(topic.topic_id)
            await self.bot.state.upsert_topic(topic)
        if not res.ok:
            logger.warning("send-keys failed for %s: %s", topic.tmux_session, res.stderr)
            return False
        self.bot._spawn_capture(topic.topic_id, delay=0.2)
        return True

    async def _resolve_session_workdir(self, topic: TopicState) -> tuple[str, str]:
        """Prefer live tmux pane_current_path over stale metadata; never silently guess."""
        live_path = ""
        if hasattr(self.bot.tmux, "pane_path"):
            live_path = await self.bot.tmux.pane_path(topic.tmux_session)
        if live_path:
            chk = check_workdir_path(live_path)
            if chk.valid:
                if topic.workdir != chk.path:
                    topic.workdir = chk.path
                    await self.bot.state.upsert_topic(topic)
                return chk.path, ""
            return "", f"Invalid tmux working directory: {chk.issue}"
        chk = check_workdir_path(topic.workdir)
        if chk.valid:
            return chk.path, ""
        return "", f"Invalid session working directory: {chk.issue}"

    async def _launch_command(self, topic: TopicState, command: str, note: str, workdir: str | None = None) -> None:
        if workdir is None:
            effective_dir, dir_err = await self._resolve_session_workdir(topic)
            if dir_err:
                logger.warning("Cannot launch in invalid workdir for topic %s: %s", topic.topic_id, dir_err)
                await self._show_remote(topic, dir_err)
                return
        else:
            chk = check_workdir_path(workdir)
            if not chk.valid:
                await self._show_remote(topic, f"Invalid working directory: {chk.issue}")
                return
            effective_dir = chk.path
        async with self.bot._lock_for(topic.topic_id):
            res = await self.bot.tmux.respawn_pane(topic.tmux_session, effective_dir)
            if not res.ok:
                logger.error("respawn-pane failed: %s", res.stderr)
                return
            res2 = await self.bot.tmux.send_text(topic.tmux_session, command, enter=True)
            if not res2.ok:
                logger.error("send command failed: %s", res2.stderr)
                return
            topic.workdir = effective_dir
            topic.last_output = ""
            topic.status = "running"
            topic.cli_seen = False
            topic.last_event = ""
            topic.last_event_fingerprint = ""
            topic.last_activity = utc_now()
            self.bot._unsent_delta.pop(topic.topic_id, None)
            if hasattr(self.bot, "observer"):
                self.bot.observer.clear_topic(topic.topic_id)
            if hasattr(self.bot, "processor"):
                self.bot.processor.clear_topic(topic.topic_id)
            await self.bot.state.upsert_topic(topic)
        self.bot._spawn_capture(topic.topic_id, delay=0.9)
        await self._show_remote(topic, note)

    async def key_command(
        self,
        update: Update,
        context: ContextTypes.DEFAULT_TYPE | None = None,
        *,
        action: str,
    ) -> None:
        if not self.bot._is_authorized(update):
            return
        topic_id = self.bot._topic_id_from_update(update)
        if topic_id is None:
            if update.effective_message:
                await update.effective_message.reply_text(f"Jalankan /{action} di dalam tab.")
            return
        topic = await self.bot.state.get_topic(topic_id)
        if topic is None:
            if update.effective_message:
                await update.effective_message.reply_text("Topic ini belum terdaftar.")
            return
        ok = await self._send_key(topic, action)
        if update.effective_message:
            if ok:
                await update.effective_message.reply_text(f"↩️ {KEY_MAP.get(action, action)}")
            else:
                await update.effective_message.reply_text("tmux session is not running.")

    def _query_text(self, context: ContextTypes.DEFAULT_TYPE) -> str:
        return " ".join(context.args).strip() if context.args else ""

    def _conversation_label(self, conv: Conversation) -> str:
        if conv.project and conv.project != "Agy (global)":
            short_dir = conv.project.rsplit("/", 1)[-1] or conv.project
            return f"{conv.title} ({short_dir})"
        return conv.title

    def _resume_body_text(self, mode: str, cache: PickerCache) -> str:
        total_pages = max(1, (len(cache.items) + PICKER_PAGE_SIZE - 1) // PICKER_PAGE_SIZE)
        page = max(0, min(cache.page, total_pages - 1))
        start = page * PICKER_PAGE_SIZE
        lines = [f"<b>Resume · {html_escape(mode)}</b>"]
        if cache.workdir:
            lines.append(f"Dir: <code>{html_escape(cache.workdir)}</code>")
        if cache.query:
            lines.append(f"Filter: <code>{html_escape(cache.query)}</code>")
        lines.append("")
        meta_slice = cache.meta[start : start + PICKER_PAGE_SIZE]
        for idx, (title, project, activity) in enumerate(meta_slice, start=start + 1):
            short_title = title if len(title) <= 44 else title[:43].rstrip() + "…"
            lines.append(f"{idx}. {html_escape(short_title)}")
            detail_parts = []
            if project:
                detail_parts.append(f"📁 {project}")
            if activity:
                detail_parts.append(activity)
            if detail_parts:
                lines.append(f"   <i>{html_escape(' · '.join(detail_parts))}</i>")
        lines.append("")
        footer = f"Page {page + 1}/{total_pages} · {len(cache.items)} chat"
        if mode == "AGY":
            footer += " · Agy tidak mengekspos folder per chat"
        lines.append(footer)
        return "\n".join(lines)

    async def resume_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self.bot._is_authorized(update):
            return
        topic_id = self.bot._topic_id_from_update(update)
        if topic_id is None:
            await self.bot._reject(update, "Run /resume inside a project topic.")
            return
        topic = await self.bot.state.get_topic(topic_id)
        if topic is None:
            await self.bot._reject(update, "This topic is not registered with this bot.")
            return
        if topic.topic_closed:
            await self.bot._reject(update, "Topic is closed. Reopen it first.")
            return
        if not await self.bot.tmux.session_exists(topic.tmux_session):
            await self.bot._reject(update, "tmux session is not running.")
            return
        if topic.mode not in CLI_MODES:
            await self.bot._reject(update, "Switch to /agy, /codex, or /opencode before using /resume.")
            return
        bin_path = self.bot._resolve_cli_bin(topic.mode)
        if not bin_path:
            await self.bot._reject(update, f"{topic.mode} executable not found.")
            return

        effective_dir, dir_err = await self._resolve_session_workdir(topic)
        if dir_err:
            await self.bot._reject(update, dir_err)
            return

        query = self._query_text(context)
        conversations, err = await list_conversations(topic.mode, bin_path, effective_dir, query)
        if err:
            logger.warning("Conversation listing failed for %s: %s", topic.mode, err)
        if not conversations:
            await self._resume_fallback(topic, query, err)
            return

        items = [(c.id, f"{idx}. {self._conversation_label(c)}") for idx, c in enumerate(conversations, start=1)]
        meta = [(c.title, c.project, c.activity) for c in conversations]
        nonce = self._new_nonce(topic)
        cache = PickerCache(kind="resume", page=0, query=query, items=items, workdir=effective_dir, meta=meta)
        self._pickers[topic.topic_id] = cache
        await self.bot.state.upsert_topic(topic)

        text = self._resume_body_text(topic.mode, cache)
        await self._render_control(
            topic,
            text,
            build_picker_keyboard(topic.topic_id, nonce, items, 0, PICKER_PAGE_SIZE, "resume", query),
            fresh=True,
        )

    async def _resume_fallback(self, topic: TopicState, query: str, err: str) -> None:
        if query:
            await self._show_remote(topic, f"No conversations matched '{query}'. Remote keyboard ready.")
            return
        # Documented interactive resume mechanisms when listing is unavailable.
        bin_path = self.bot._resolve_cli_bin(topic.mode)
        assert bin_path is not None
        if topic.mode == "CODEX":
            fallback_cmd = f"{q(bin_path)} resume"  # opens native interactive picker
            desc = "Codex native resume picker"
        elif topic.mode == "OPENCODE":
            fallback_cmd = f"{q(bin_path)} --continue"
            desc = "OpenCode last session"
        else:
            fallback_cmd = f"{q(bin_path)} --continue"
            desc = "Agy last conversation"
        reason = err or "no conversations listed by CLI"
        if await self._active_cli(topic):
            nonce = self._new_nonce(topic)
            cache = PickerCache(kind="resume", pending=(fallback_cmd, desc))
            self._pickers[topic.topic_id] = cache
            await self.bot.state.upsert_topic(topic)
            text = (
                f"<b>Resume fallback ({topic.mode})</b> | {html_escape(topic.name)}\n"
                f"Listing unavailable ({html_escape(reason)}).\n"
                f"Use {html_escape(desc)}? This restarts the current {topic.mode} process."
            )
            await self._render_control(
                topic,
                text,
                build_confirm_keyboard(
                    topic.topic_id, nonce, "resume_confirm", confirm_label="Restart & resume"
                ),
            )
            return
        await self._launch_command(topic, fallback_cmd, f"Launched {desc}.")

    async def models_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self.bot._is_authorized(update):
            return
        topic_id = self.bot._topic_id_from_update(update)
        if topic_id is None:
            await self.bot._reject(update, "Run /models inside a project topic.")
            return
        topic = await self.bot.state.get_topic(topic_id)
        if topic is None:
            await self.bot._reject(update, "This topic is not registered with this bot.")
            return
        if topic.topic_closed:
            await self.bot._reject(update, "Topic is closed. Reopen it first.")
            return
        if not await self.bot.tmux.session_exists(topic.tmux_session):
            await self.bot._reject(update, "tmux session is not running.")
            return
        if topic.mode not in CLI_MODES:
            await self.bot._reject(update, "Switch to /agy, /codex, or /opencode before using /models.")
            return
        bin_path = self.bot._resolve_cli_bin(topic.mode)
        if not bin_path:
            await self.bot._reject(update, f"{topic.mode} executable not found.")
            return

        query = self._query_text(context)
        catalog, err = await list_models(topic.mode, bin_path, topic.workdir)
        if err or not catalog.models:
            await self._show_remote(topic, f"Model list unavailable for {topic.mode}: {err or 'empty'}")
            return

        filtered = [
            m for m in catalog.models
            if not query or query.lower() in f"{m.id} {m.display_name}".lower()
        ]
        if not filtered:
            await self._show_remote(topic, f"No models matched '{query}'.")
            return

        items = [(m.id, f"{m.display_name} ({m.id})" if m.display_name != m.id else m.id) for m in filtered]
        nonce = self._new_nonce(topic)
        cache = PickerCache(kind="model", page=0, query=query, items=items, note=catalog.note)
        self._pickers[topic.topic_id] = cache
        await self.bot.state.upsert_topic(topic)

        current = catalog.current or "not exposed by CLI"
        header = (
            f"<b>Models ({topic.mode})</b> | {html_escape(topic.name)}\n"
            f"Current: <code>{html_escape(current)}</code>\n"
            f"{len(items)} model(s) from real CLI data"
        )
        if query:
            header += f" (filter: <code>{html_escape(query)}</code>)"
        text = self._picker_text(header, cache, items)
        await self._render_control(
            topic,
            text,
            build_picker_keyboard(topic.topic_id, nonce, items, 0, PICKER_PAGE_SIZE, "model", query),
            fresh=True,
        )

    def _picker_text(self, header: str, cache: PickerCache, items: list[tuple[str, str]]) -> str:
        total_pages = max(1, (len(items) + PICKER_PAGE_SIZE - 1) // PICKER_PAGE_SIZE)
        text = f"{header}\nPage {cache.page + 1}/{total_pages}"
        if cache.note:
            text += f"\n{html_escape(cache.note)}"
        return text

    async def _rotate_nonce(self, topic: TopicState) -> str:
        nonce = self._new_nonce(topic)
        self._clear_picker(topic.topic_id)
        await self.bot.state.upsert_topic(topic)
        return nonce

    async def _resume_pick(self, topic: TopicState, cache: PickerCache, index: int) -> None:
        if index < 0 or index >= len(cache.items):
            await self._show_remote(topic, "Selection no longer available.")
            return
        conv_id, label = cache.items[index]
        await self._rotate_nonce(topic)
        bin_path = self.bot._resolve_cli_bin(topic.mode)
        if not bin_path:
            await self._show_remote(topic, f"{topic.mode} executable not found.")
            return
        effective_dir, dir_err = await self._resolve_session_workdir(topic)
        if dir_err:
            await self._show_remote(topic, dir_err)
            return
        command = resume_command(topic.mode, bin_path, conv_id, workdir=effective_dir)
        if await self._active_cli(topic):
            nonce = topic.ui_nonce
            self._pickers[topic.topic_id] = PickerCache(
                kind="resume", pending=(command, label), note="Restart required"
            )
            text = (
                f"<b>Resume {topic.mode}</b>\n"
                f"{html_escape(label)}\n"
                f"Workdir: <code>{html_escape(effective_dir)}</code>\n\n"
                "A CLI process is active in this topic. Restart it to resume this conversation?"
            )
            await self._render_control(
                topic,
                text,
                build_confirm_keyboard(topic.topic_id, nonce, "resume_confirm", confirm_label="Restart & resume"),
            )
            return
        await self._launch_command(topic, command, f"Resumed {label}. Remote keyboard ready.", workdir=effective_dir)

    async def _model_pick(self, topic: TopicState, cache: PickerCache, index: int) -> None:
        if index < 0 or index >= len(cache.items):
            await self._show_remote(topic, "Selection no longer available.")
            return
        model_id, label = cache.items[index]
        await self._rotate_nonce(topic)
        bin_path = self.bot._resolve_cli_bin(topic.mode)
        if not bin_path:
            await self._show_remote(topic, f"{topic.mode} executable not found.")
            return

        # OpenCode supports in-place /model without restarting the CLI.
        if topic.mode == "OPENCODE":
            if not await self._active_cli(topic):
                await self._show_remote(topic, "Start OpenCode with /opencode before changing the model.")
                return
            async with self.bot._lock_for(topic.topic_id):
                res = await self.bot.tmux.send_text(topic.tmux_session, f"/model {model_id}", enter=True)
                topic.last_activity = utc_now()
                await self.bot.state.upsert_topic(topic)
            if not res.ok:
                await self._show_remote(topic, "Failed to send /model command.")
                return
            self.bot._spawn_capture(topic.topic_id, delay=0.5)
            await self._show_remote(topic, f"Sent /model {model_id}. Select in OpenCode TUI if prompted.")
            return

        # AGY and Codex require -m/--model on startup/resume.
        context_id = None
        if topic.mode == "CODEX":
            context_id = current_codex_session_id(topic.workdir)
        if topic.mode == "AGY":
            command = f"{q(bin_path)} --model {q(model_id)}"
        else:
            if context_id:
                command = f"{q(bin_path)} resume {q(context_id)} -m {q(model_id)}"
                context_note = "The most recent Codex session for this directory will be resumed, preserving context."
            else:
                command = f"{q(bin_path)} -m {q(model_id)}"
                context_note = "No session ID for this directory was found, so a new Codex session will start."
        note = context_note if topic.mode == "CODEX" else "A new Agy session will start with this model."
        nonce = topic.ui_nonce
        self._pickers[topic.topic_id] = PickerCache(kind="model", pending=(command, label))
        text = (
            f"<b>Change {topic.mode} model</b>\n"
            f"Model: <code>{html_escape(label)}</code>\n\n"
            f"{html_escape(note)}\n"
            "This restarts the active CLI process in this topic. Apply?"
        )
        await self._render_control(
            topic,
            text,
            build_confirm_keyboard(topic.topic_id, nonce, "model_confirm", confirm_label="Restart & apply"),
        )

    async def callback_handler(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if query is None:
            return
        if not self._authorized_query(query):
            await query.answer("Unauthorized", show_alert=True)
            return
        payload = parse_callback(query.data or "")
        if payload is None:
            await query.answer("Invalid control", show_alert=True)
            return

        msg = query.message
        thread_id = getattr(msg, "message_thread_id", None)
        if thread_id is None or thread_id != payload.topic_id:
            await query.answer("Wrong topic", show_alert=True)
            return

        async with self._cb_lock_for(thread_id):
            topic = await self.bot.state.get_topic(thread_id)
            if topic is None or not topic.ui_nonce or topic.ui_nonce != payload.nonce:
                await query.answer("Stale control, run /resume or /models", show_alert=True)
                return
            if topic.topic_closed:
                await query.answer("Topic is closed", show_alert=True)
                return
            if not await self.bot.tmux.session_exists(topic.tmux_session):
                await self._close_control(topic)
                await query.answer("Session exited", show_alert=True)
                return
            await query.answer()

            action = payload.action
            cache = self._pickers.get(thread_id)

            if action in KEY_ACTIONS:
                await self._send_key(topic, action)
                return
            if action == "remote_refresh":
                await self._show_remote(topic)
                return
            if action == "remote_close":
                await self._close_control(topic)
                return
            if action == "cancel":
                await self._rotate_nonce(topic)
                await self._show_remote(topic, "Cancelled.")
                return
            if action.endswith("_clear") and cache is not None:
                if action.startswith("resume_"):
                    await self.resume_cmd(update, context)
                elif action.startswith("model_"):
                    await self.models_cmd(update, context)
                return

            if cache is None:
                await self._show_remote(topic, "Stale control, keyboard refreshed.")
                return

            if action in {"resume_prev", "resume_next", "model_prev", "model_next"}:
                try:
                    page = int(payload.extra)
                except ValueError:
                    return
                cache.page = page
                kind = "resume" if action.startswith("resume_") else "model"
                if kind == "resume":
                    rendered_text = self._resume_body_text(topic.mode, cache)
                else:
                    header = f"<b>Models ({topic.mode})</b> | {html_escape(topic.name)}"
                    if cache.query:
                        header += f"\nFilter: <code>{html_escape(cache.query)}</code>"
                    header += f"\n{len(cache.items)} model(s) from real CLI data"
                    rendered_text = self._picker_text(header, cache, cache.items)
                await self._render_control(
                    topic,
                    rendered_text,
                    build_picker_keyboard(
                        topic.topic_id,
                        topic.ui_nonce,
                        cache.items,
                        cache.page,
                        PICKER_PAGE_SIZE,
                        kind,
                        cache.query,
                    ),
                )
                return

            if action == "resume_pick":
                try:
                    await self._resume_pick(topic, cache, int(payload.extra))
                except ValueError:
                    return
                return
            if action == "model_pick":
                try:
                    await self._model_pick(topic, cache, int(payload.extra))
                except ValueError:
                    return
                return
            if action in {"resume_confirm", "model_confirm"} and cache.pending:
                command, label = cache.pending
                await self._rotate_nonce(topic)
                await self._launch_command(topic, command, f"Applied {label}. Remote keyboard ready.")
                return

            await self._show_remote(topic, "Stale control, keyboard refreshed.")
