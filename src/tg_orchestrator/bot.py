"""Telegram bot entry point and handlers."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import shlex
import shutil
import signal
from functools import partial
from pathlib import Path
from typing import Optional

from telegram import BotCommand, BotCommandScopeChat, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import TelegramError
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from .config import Config
from .dashboard import publish_dashboard, render_dashboard
from .healthcheck import HealthcheckPinger
from .lifecycle import (
    TELEGRAM_TOPIC_API_NOTE,
    audit_orphans,
    classify_topic_service_event,
    format_orphan_report,
    is_topic_thread_not_found_error,
)
from .monitor import is_cli_command
from .output_formatter import format_report, split_telegram_html, strip_html_tags
from .output_processor import OutputProcessor, ProcessedReport
from .output_text import clean_terminal_text, meaningful_delta, split_telegram_text
from .quota import QuotaManager
from .state_manager import StateManager, TopicState, utc_now
from .terminal_observer import TerminalObserver
from .tmux_manager import TmuxManager
from .topic_manager import TopicManager

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)


class TokenRedactingFilter(logging.Filter):
    TELEGRAM_TOKEN_RE = re.compile(r"bot\d{6,}:[A-Za-z0-9_-]+")

    def __init__(self, token: str = "") -> None:
        super().__init__()
        self._token = token

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            record.msg = self._redact(str(record.msg))
            if isinstance(record.args, dict):
                record.args = {
                    k: self._redact(str(v)) if isinstance(v, str) else v
                    for k, v in record.args.items()
                }
            elif record.args:
                record.args = tuple(
                    self._redact(str(a)) if isinstance(a, str) else a
                    for a in record.args
                )
        except Exception:
            pass
        return True

    def _redact(self, text: str) -> str:
        if self._token:
            text = text.replace(self._token, "[REDACTED_TOKEN]")
        return self.TELEGRAM_TOKEN_RE.sub("bot[REDACTED_TOKEN]", text)


BOT_TOKEN_FILTER = TokenRedactingFilter()
logging.getLogger().addFilter(BOT_TOKEN_FILTER)
for _handler in logging.getLogger().handlers:
    _handler.addFilter(BOT_TOKEN_FILTER)

logger = logging.getLogger(__name__)

MANAGEMENT_COMMANDS = {
    "tab_new",
    "tab_close",
    "orphans",
    "shell",
    "agy",
    "codex",
    "opencode",
    "ctrl_c",
    "cli",
    "cd",
    "git",
    "status",
    "help",
    "start",
    "resume",
    "models",
    "esc",
    "enter",
    "up",
    "down",
    "left",
    "right",
    "tab",
    "space",
    "backspace",
    "delete",
    "pgup",
    "pgdn",
    "home",
    "end",
}

CLI_MODES = {"AGY", "CODEX", "OPENCODE"}

# Scoped Telegram popup menu commands (set automatically in post_init).
BOT_MENU_COMMANDS: list[BotCommand] = [
    BotCommand("tab_new", "Buat tab & sesi tmux baru"),
    BotCommand("tab_close", "Tutup tab & hapus sesinya"),
    BotCommand("agy", "Mode Antigravity CLI"),
    BotCommand("codex", "Mode OpenAI Codex CLI"),
    BotCommand("opencode", "Mode OpenCode CLI"),
    BotCommand("shell", "Mode shell biasa"),
    BotCommand("cli", "Menu & kirim /command asli CLI"),
    BotCommand("cd", "Pindah folder kerja (mode shell)"),
    BotCommand("git", "Cek git status & diff ringkas"),
    BotCommand("resume", "Lanjut sesi CLI lama"),
    BotCommand("models", "Ganti model CLI"),
    BotCommand("esc", "Kirim Escape"),
    BotCommand("ctrl_c", "Kirim Ctrl+C"),
    BotCommand("status", "Info tab ini"),
    BotCommand("orphans", "Cek & bersihkan sesi yatim"),
    BotCommand("help", "Daftar perintah"),
]

# Verified native CLI slash commands captured live from installed CLIs.
# OpenCode slash popup was not retrievable in headless probe, so keep it empty
# rather than fabricating commands; users can still send /cli /<cmd> manually.
CLI_SLASH_COMMANDS: dict[str, tuple[tuple[str, str], ...]] = {
    "AGY": (
        ("/clear", "Chat baru"),
        ("/context", "Cek context"),
        ("/usage", "Cek kuota"),
        ("/diff", "Lihat diff"),
        ("/artifact", "Lihat artifact"),
        ("/tasks", "Background task"),
        ("/model", "Model asli AGY"),
        ("/resume", "Resume asli AGY"),
        ("/effort", "Reasoning effort"),
        ("/permissions", "Izin tool"),
        ("/agents", "Daftar agent"),
        ("/skills", "Daftar skill"),
        ("/rewind", "Undo pesan"),
        ("/fork", "Branch chat"),
        ("/credits", "Sisa kredit"),
        ("/goal", "Mode goal"),
        ("/help", "Help asli AGY"),
    ),
    "CODEX": (
        ("/status", "Status & token"),
        ("/resume", "Resume chat"),
        ("/usage", "Cek kuota"),
        ("/model", "Pilih model"),
        ("/permissions", "Izin Codex"),
        ("/presets", "Prompt preset"),
    ),
    "OPENCODE": (),
}


def html_escape(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def diff_output(old: str, new: str) -> str:
    """Backward-compatible wrapper around text-only delta extraction."""
    return meaningful_delta(old, new)


class OrchestratorBot:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.state = StateManager(config.state_file)
        self.tmux = TmuxManager(session_prefix=config.tmux_prefix)
        self.topic_manager: Optional[TopicManager] = None
        self._watch_tasks: dict[int, asyncio.Task] = {}
        self._capture_tasks: set[asyncio.Task] = set()
        self._locks: dict[int, asyncio.Lock] = {}
        self._wake: dict[int, asyncio.Event] = {}
        self._pending_interrupt: set[int] = set()
        self._unsent_delta: dict[int, str] = {}
        self._last_send: dict[int, float] = {}
        self._app: Optional[Application] = None
        self._shutting_down = False
        self._state_loaded = False
        self.quota = QuotaManager()
        self._dashboard_event = asyncio.Event()
        self._dashboard_task: Optional[asyncio.Task] = None
        self._quota_task: Optional[asyncio.Task] = None
        self._dashboard_dirty = False
        self._last_dashboard_refresh = 0.0
        self._last_dashboard_text: Optional[str] = None
        self._last_dashboard_msg_id: Optional[int] = None
        self.observer = TerminalObserver()
        self.processor = OutputProcessor(
            running_interval_seconds=12.0,
            heartbeat_interval_seconds=config.heartbeat_interval_seconds,
            stall_warning_seconds=config.stall_warning_seconds,
        )
        self.healthcheck = HealthcheckPinger(
            url=config.healthcheck_url,
            interval_seconds=config.healthcheck_interval_seconds,
        )
        from .remote_control import RemoteControl

        self.remote = RemoteControl(self)

    def _wake_for(self, topic_id: int) -> asyncio.Event:
        event = self._wake.get(topic_id)
        if event is None:
            event = asyncio.Event()
            self._wake[topic_id] = event
        return event

    def _wake_topic(self, topic_id: int) -> None:
        self._wake_for(topic_id).set()

    def _lock_for(self, topic_id: int) -> asyncio.Lock:
        lock = self._locks.get(topic_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[topic_id] = lock
        return lock

    def _is_authorized(self, update: Update) -> bool:
        user = update.effective_user
        chat = update.effective_chat
        if user is None or chat is None:
            return False
        if user.id != self.config.allowed_user_id:
            return False
        if chat.id != self.config.allowed_chat_id:
            return False
        return True

    async def _reject(self, update: Update, reason: str = "Unauthorized.") -> None:
        msg = update.effective_message
        if msg is None:
            return
        try:
            await msg.reply_text(reason)
        except TelegramError:
            pass

    def _topic_id_from_update(self, update: Update) -> Optional[int]:
        msg = update.effective_message
        if msg is None:
            return None
        # In forum groups, topic messages have message_thread_id. General topic may have None.
        return msg.message_thread_id

    async def _ensure_dashboard(self) -> None:
        if self._app is None:
            return
        topics = await self.state.list_topics()
        dash_id = await self.state.get_dashboard_message_id()
        agy = self.quota.cached("AGY")
        authenticated = agy is not None and agy.state == "authenticated"
        quota_text = agy.summary if authenticated else "Unavailable"
        quota_synced = agy.synced_at if authenticated else None
        rendered = render_dashboard(topics, quota=quota_text, quota_synced_at=quota_synced)
        if dash_id is not None and dash_id == self._last_dashboard_msg_id and rendered == self._last_dashboard_text:
            return
        new_id = await publish_dashboard(
            self._app.bot,
            self.config.allowed_chat_id,
            topics,
            dash_id,
            quota=quota_text,
            quota_synced_at=quota_synced,
        )
        if new_id != dash_id:
            await self.state.set_dashboard_message_id(new_id)
        self._last_dashboard_msg_id = new_id
        self._last_dashboard_text = rendered
        self._last_dashboard_refresh = asyncio.get_event_loop().time()

    def _schedule_quota_sync(self) -> None:
        """Refresh quota asynchronously without delaying dashboard edits."""
        if self.quota.cached("AGY") is not None:
            return
        if self._quota_task and not self._quota_task.done():
            return
        self._quota_task = asyncio.create_task(self._sync_quota(), name="quota-sync")

    async def _sync_quota(self) -> None:
        bin_path = self._resolve_cli_bin("AGY")
        if not bin_path:
            return
        cwd = str(self.config.allowed_project_roots[0]) if self.config.allowed_project_roots else str(Path.home())
        try:
            await asyncio.wait_for(self.quota.sync("AGY", bin_path, cwd), timeout=8.0)
        except asyncio.TimeoutError:
            logger.debug("Quota sync timed out")
        except Exception:
            logger.debug("Quota sync failed", exc_info=True)
        self._schedule_dashboard_refresh()

    def _schedule_dashboard_refresh(self) -> None:
        """Coalesce and throttle dashboard edits to at most one per second."""
        self._dashboard_dirty = True
        self._dashboard_event.set()
        if self._dashboard_task is None or self._dashboard_task.done():
            self._dashboard_task = asyncio.create_task(self._dashboard_loop(), name="dashboard-refresh")

    async def _dashboard_loop(self) -> None:
        try:
            while not self._shutting_down:
                await self._dashboard_event.wait()
                await asyncio.sleep(0.15)  # coalesce bursts of state changes
                self._dashboard_event.clear()
                self._dashboard_dirty = False
                elapsed = asyncio.get_event_loop().time() - self._last_dashboard_refresh
                if elapsed < 1.0:
                    await asyncio.sleep(1.0 - elapsed)
                    self._dashboard_event.clear()
                try:
                    await self._ensure_dashboard()
                except Exception:
                    logger.exception("Dashboard refresh failed")
                self._schedule_quota_sync()
        except asyncio.CancelledError:
            return

    async def _refresh_dashboard_safe(self) -> None:
        self._schedule_dashboard_refresh()

    def _resolve_workdir(self, arg: str | None) -> Path:
        base_default = self.config.allowed_project_roots[0]
        if not arg:
            return base_default
        raw = arg.strip()
        if raw == "~":
            candidate = Path.home()
        else:
            candidate = Path(raw).expanduser()
            if not candidate.is_absolute():
                candidate = base_default / candidate
        return candidate.resolve()

    def _project_name_from_dir(self, path: Path) -> str:
        name = path.name or "project"
        # Keep it filesystem/topic friendly.
        return name.replace("\n", " ").strip()[:60] or "project"

    async def _send_topic_message(self, topic_id: int, text: str, label: str = "") -> bool:
        """Deliver terminal output strictly as readable native Telegram text."""
        if self._app is None:
            return False
        clean = clean_terminal_text(text)
        if label and clean:
            clean = f"{label}\n{clean}"
        elif label:
            clean = label
        if not clean.strip():
            return True
        all_ok = True
        for chunk in split_telegram_text(clean, max(100, self.config.output_max_chars)):
            try:
                await self._app.bot.send_message(
                    chat_id=self.config.allowed_chat_id,
                    message_thread_id=topic_id,
                    text=chunk,
                    disable_web_page_preview=True,
                )
            except TelegramError as exc:
                if is_topic_thread_not_found_error(exc):
                    await self._mark_topic_missing_suspected(topic_id, str(exc))
                    return False
                logger.warning("Failed to send message to topic %s: %s", topic_id, exc)
                all_ok = False
        return all_ok

    async def _send_topic_notification(self, topic_id: int, html_text: str) -> bool:
        """Deliver a processed HTML notification safely with plain-text fallback."""
        if self._app is None:
            return False
        if not html_text.strip():
            return True
        all_ok = True
        for chunk in split_telegram_html(html_text, max(100, self.config.output_max_chars)):
            try:
                await self._app.bot.send_message(
                    chat_id=self.config.allowed_chat_id,
                    message_thread_id=topic_id,
                    text=chunk,
                    parse_mode=ParseMode.HTML,
                    disable_web_page_preview=True,
                )
            except TelegramError as exc:
                if is_topic_thread_not_found_error(exc):
                    await self._mark_topic_missing_suspected(topic_id, str(exc))
                    return False
                if "can't parse entities" in str(exc).lower():
                    try:
                        await self._app.bot.send_message(
                            chat_id=self.config.allowed_chat_id,
                            message_thread_id=topic_id,
                            text=strip_html_tags(chunk),
                            disable_web_page_preview=True,
                        )
                        continue
                    except TelegramError:
                        pass
                logger.warning("Failed to send notification to topic %s: %s", topic_id, exc)
                all_ok = False
        return all_ok

    async def _upsert_status_message(self, topic_id: int, text: str, *, parse_mode: str | None = ParseMode.HTML) -> bool:
        """Edit a single transient running status bubble instead of spamming chat."""
        if self._app is None:
            return False
        buf = self.processor.buffer_for(topic_id)
        if buf.status_message_id is not None:
            try:
                await self._app.bot.edit_message_text(
                    chat_id=self.config.allowed_chat_id,
                    message_id=buf.status_message_id,
                    text=text,
                    parse_mode=parse_mode,
                    disable_web_page_preview=True,
                )
                return True
            except TelegramError as exc:
                if "message is not modified" in str(exc).lower():
                    return True
                if is_topic_thread_not_found_error(exc):
                    await self._mark_topic_missing_suspected(topic_id, str(exc))
                    return False
                buf.status_message_id = None
        try:
            msg = await self._app.bot.send_message(
                chat_id=self.config.allowed_chat_id,
                message_thread_id=topic_id,
                text=text,
                parse_mode=parse_mode,
                disable_web_page_preview=True,
            )
            buf.status_message_id = getattr(msg, "message_id", None)
            return True
        except TelegramError as exc:
            if is_topic_thread_not_found_error(exc):
                await self._mark_topic_missing_suspected(topic_id, str(exc))
                return False
            logger.warning("Failed to send running status to topic %s: %s", topic_id, exc)
            return False

    async def _delete_status_message(self, topic_id: int) -> None:
        buf = self.processor.buffer_for(topic_id)
        mid = buf.status_message_id
        buf.status_message_id = None
        if self._app is None or mid is None or not hasattr(self._app.bot, "delete_message"):
            return
        try:
            await self._app.bot.delete_message(chat_id=self.config.allowed_chat_id, message_id=mid)
        except TelegramError:
            pass

    def _build_approval_keyboard(self, topic_id: int, nonce: str) -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("✅ Allow", callback_data=f"appr|{topic_id}|{nonce}|allow"),
                    InlineKeyboardButton("❌ Deny", callback_data=f"appr|{topic_id}|{nonce}|deny"),
                    InlineKeyboardButton("Esc", callback_data=f"appr|{topic_id}|{nonce}|esc"),
                ]
            ]
        )

    async def approval_callback_handler(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Handle contextual one-tap Allow/Deny/Esc buttons for approval prompts."""
        query = update.callback_query
        if query is None:
            return
        if not self.remote._authorized_query(query):
            await query.answer("Unauthorized", show_alert=True)
            return
        parts = (query.data or "").split("|", 3)
        if len(parts) != 4 or parts[0] != "appr":
            await query.answer("Invalid action", show_alert=True)
            return
        try:
            payload_tid = int(parts[1])
        except ValueError:
            await query.answer("Invalid topic", show_alert=True)
            return
        nonce, choice = parts[2], parts[3]
        thread_id = getattr(query.message, "message_thread_id", None)
        if thread_id is None or thread_id != payload_tid:
            await query.answer("Wrong topic", show_alert=True)
            return

        async with self.remote._cb_lock_for(thread_id):
            topic = await self.state.get_topic(thread_id)
            if topic is None or not topic.ui_nonce or topic.ui_nonce != nonce:
                await query.answer("Tombol sudah kadaluarsa", show_alert=True)
                return
            if topic.topic_closed:
                await query.answer("Topic sedang tertutup", show_alert=True)
                return
            if not await self.tmux.session_exists(topic.tmux_session) or not self.tmux.owns_session(topic.tmux_session):
                topic.ui_nonce = ""
                await self.state.upsert_topic(topic)
                await query.answer("Sesi tmux tidak aktif", show_alert=True)
                return

            prompt_text = (getattr(query.message, "text", "") or "").lower()
            is_yn = "[y/n]" in prompt_text or "(y/n)" in prompt_text
            topic.ui_nonce = ""
            topic.last_activity = utc_now()
            async with self._lock_for(thread_id):
                if choice == "allow":
                    res = (
                        await self.tmux.send_text(topic.tmux_session, "y", enter=True)
                        if is_yn
                        else await self.tmux.send_key(topic.tmux_session, "Enter")
                    )
                    label = "✅ Allowed"
                elif choice == "deny":
                    res = (
                        await self.tmux.send_text(topic.tmux_session, "n", enter=True)
                        if is_yn
                        else await self.tmux.send_key(topic.tmux_session, "Escape")
                    )
                    label = "❌ Denied"
                elif choice == "esc":
                    res = await self.tmux.send_key(topic.tmux_session, "Escape")
                    label = "↩️ Escape"
                else:
                    await query.answer("Invalid choice", show_alert=True)
                    return
                await self.state.upsert_topic(topic)
            if not res.ok:
                await query.answer("Gagal kirim ke tmux", show_alert=True)
                return
            await query.answer(label)
            try:
                await query.edit_message_text(label)
            except TelegramError:
                pass
            self._spawn_capture(thread_id, delay=0.35)

    async def _deliver_report(self, topic: TopicState, report: ProcessedReport) -> bool:
        formatted = format_report(report)
        if not formatted.strip():
            return False
        tid = topic.topic_id
        if report.kind == "running":
            return await self._upsert_status_message(tid, formatted)
        if report.kind == "waiting" and self._app is not None:
            nonce = self.remote._new_nonce(topic)
            await self.state.upsert_topic(topic)
            try:
                await self._app.bot.send_message(
                    chat_id=self.config.allowed_chat_id,
                    message_thread_id=tid,
                    text=formatted,
                    parse_mode=ParseMode.HTML,
                    reply_markup=self._build_approval_keyboard(tid, nonce),
                    disable_web_page_preview=True,
                )
                self.processor.mark_delivered(tid, report.fingerprint)
                return True
            except TelegramError as exc:
                if is_topic_thread_not_found_error(exc):
                    await self._mark_topic_missing_suspected(tid, str(exc))
                else:
                    logger.warning("Failed to send waiting prompt to topic %s: %s", tid, exc)
                    self.processor.record_delivery_failure(tid, report.fingerprint, asyncio.get_event_loop().time())
                return False
        ok = await self._send_topic_notification(tid, formatted)
        if ok:
            self.processor.mark_delivered(tid, report.fingerprint)
            if report.kind in {"success", "failed", "interrupted", "exited"}:
                await self._delete_status_message(tid)
        else:
            self.processor.record_delivery_failure(tid, report.fingerprint, asyncio.get_event_loop().time())
        return ok

    async def _mark_topic_missing_suspected(self, topic_id: int, reason: str) -> None:
        """Passively flag a topic when Telegram reports its thread is missing.

        Never auto-kills the tmux session because Bot API errors are not a
        reliable deletion event.
        """
        topic = await self.state.get_topic(topic_id)
        if topic is None or topic.topic_missing_suspected:
            return
        topic.topic_missing_suspected = True
        topic.topic_missing_reason = reason[:200]
        topic.ui_nonce = ""
        topic.last_event = "topic_missing_suspected"
        topic.last_event_fingerprint = f"topic_missing_suspected:{topic_id}"
        topic.last_activity = utc_now()
        await self.state.upsert_topic(topic)
        logger.warning(
            "Topic %s reported missing thread (%s); tmux session %s preserved pending manual verification",
            topic_id,
            reason,
            topic.tmux_session,
        )
        self._schedule_dashboard_refresh()

    async def _emit_delta(self, topic: TopicState, label: str = "", min_gap: float = 0.0, force: bool = False) -> bool:
        tid = topic.topic_id
        text = self._unsent_delta.get(tid, "")
        now = asyncio.get_event_loop().time()
        if not force and now - self._last_send.get(tid, 0.0) < min_gap:
            return False
        if not text.strip() and not label:
            self._unsent_delta.pop(tid, None)
            return False
        await self._send_topic_message(tid, text, label=label)
        self._unsent_delta.pop(tid, None)
        self._last_send[tid] = now
        return True

    async def _start_watcher(self, topic_id: int) -> None:
        old = self._watch_tasks.get(topic_id)
        if old and not old.done():
            return
        self._wake_for(topic_id)
        task = asyncio.create_task(self._watch_loop(topic_id), name=f"watch-{topic_id}")
        self._watch_tasks[topic_id] = task

    async def _stop_watcher(self, topic_id: int) -> None:
        task = self._watch_tasks.pop(topic_id, None)
        if task and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        self._unsent_delta.pop(topic_id, None)
        self._pending_interrupt.discard(topic_id)

    async def _watch_loop(self, topic_id: int) -> None:
        wake = self._wake_for(topic_id)
        try:
            while not self._shutting_down:
                topic = await self.state.get_topic(topic_id)
                if topic is None or topic.topic_closed:
                    return
                interval = 0.6 if topic.status == "running" else (5.0 if topic.status == "exited" else 2.5)
                wake.clear()
                try:
                    await asyncio.wait_for(wake.wait(), timeout=interval)
                except asyncio.TimeoutError:
                    pass
                topic = await self.state.get_topic(topic_id)
                if topic is None or topic.topic_closed:
                    return
                async with self._lock_for(topic_id):
                    await self._monitor_tick(topic)
        except asyncio.CancelledError:
            return
        except Exception:
            logger.exception("Watcher loop crashed for topic %s", topic_id)

    async def _monitor_tick(self, topic: TopicState) -> None:
        if topic.topic_closed or topic.topic_missing_suspected:
            return
        tid = topic.topic_id
        if not await self.tmux.session_exists(topic.tmux_session):
            fp = f"exited:{topic.tmux_session}"
            if topic.last_event_fingerprint != fp:
                topic.status = "exited"
                topic.last_event = "exited"
                topic.last_event_fingerprint = fp
                topic.last_activity = utc_now()
                await self.state.upsert_topic(topic)
                report = ProcessedReport(kind="exited", cli=topic.mode, fingerprint=fp)
                await self._deliver_report(topic, report)
                self._schedule_dashboard_refresh()
            return

        if topic.status == "exited":
            topic.status = "idle"
            topic.cli_seen = False
            topic.last_output = ""
            topic.last_event = ""
            topic.last_event_fingerprint = ""
            self.observer.clear_topic(tid)
            self.processor.clear_topic(tid)
            await self.state.upsert_topic(topic)
            self._schedule_dashboard_refresh()

        # Layer 1: Internal terminal observation (never sent raw to Telegram).
        snapshot = await self.observer.observe(self.tmux, topic, self.config.capture_lines)
        if is_cli_command(snapshot.pane_command):
            topic.cli_seen = True
        if snapshot.pane_path and snapshot.pane_path != topic.workdir and Path(snapshot.pane_path).is_dir():
            topic.workdir = snapshot.pane_path

        pending_interrupt = tid in self._pending_interrupt
        self._pending_interrupt.discard(tid)

        # Layer 2 & 3: CLI-aware parsing + buffering + deduplication.
        project_name = Path(snapshot.pane_path or topic.workdir).name or ""
        turn, report = self.processor.process(
            snapshot,
            previous_status=topic.status,
            pending_interrupt=pending_interrupt,
            known_cli_running=topic.cli_seen,
            now=asyncio.get_event_loop().time(),
            stable_required=1,
            project=project_name,
        )

        # Map semantic turn state to persisted dashboard status.
        state_to_status = {
            "initializing": "running" if topic.mode in CLI_MODES else "idle",
            "running": "running",
            "waiting_input": "waiting",
            "completed": "waiting" if topic.mode in CLI_MODES else "idle",
            "failed": "failed",
            "interrupted": "interrupted",
            "exited": "exited",
            "idle": "waiting" if topic.mode in CLI_MODES else "idle",
        }
        new_status = state_to_status.get(turn.state, topic.status)
        status_changed = topic.status != new_status
        topic.status = new_status

        event_map = {
            "success": "completed",
            "failed": "failed",
            "waiting": "waiting_for_input",
            "interrupted": "interrupted",
            "exited": "exited",
            "running": "",
        }
        delivered = False
        if report is not None:
            # Layer 4: Format & deliver structured report (never raw terminal dump).
            delivered = await self._deliver_report(topic, report)
            ev = event_map.get(report.kind, "")
            if delivered and ev:
                topic.last_event = ev
                topic.last_event_fingerprint = report.fingerprint
                if ev in {"completed", "interrupted", "failed"}:
                    topic.last_completion_at = utc_now()

        if snapshot.clean_text != topic.last_output or status_changed or delivered:
            topic.last_activity = utc_now()
        topic.last_output = snapshot.clean_text
        await self.state.upsert_topic(topic)
        if status_changed or (delivered and report is not None and report.kind != "running"):
            self._schedule_dashboard_refresh()

    def _spawn_capture(self, topic_id: int, delay: float = 0.4) -> None:
        """Wake the adaptive monitor promptly after user input."""
        task = asyncio.create_task(self._wake_after(topic_id, delay=delay))
        self._capture_tasks.add(task)
        task.add_done_callback(self._capture_tasks.discard)

    async def _wake_after(self, topic_id: int, delay: float = 0.4) -> None:
        if delay > 0:
            await asyncio.sleep(delay)
        self._wake_topic(topic_id)

    async def start_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update):
            await self._reject(update)
            return
        await self.help_cmd(update, context)

    async def _notify_general(self, text: str, *, parse_mode: str | None = None) -> None:
        """Send a concise notification to the General topic of the allowed chat."""
        if self._app is None or not text.strip():
            return
        try:
            await self._app.bot.send_message(
                chat_id=self.config.allowed_chat_id,
                text=text,
                parse_mode=parse_mode,
                disable_web_page_preview=True,
            )
        except TelegramError as exc:
            logger.debug("Failed to send General notification: %s", exc)

    def _build_orphan_keyboard(self, report) -> InlineKeyboardMarkup | None:
        rows: list[list[InlineKeyboardButton]] = []
        for sess in report.orphan_tmux_sessions[:8]:
            cb = f"orph|kill|{sess}"
            if len(cb.encode("utf-8")) <= 64:
                rows.append([InlineKeyboardButton(f"🗑 Hapus {sess}", callback_data=cb)])
        for t in (report.closed_topics + report.suspected_missing_topics + report.missing_tmux_topics)[:8]:
            cb = f"orph|close|{t.topic_id}"
            if len(cb.encode("utf-8")) <= 64:
                rows.append([InlineKeyboardButton(f"🗑 Tutup ID {t.topic_id}", callback_data=cb)])
        return InlineKeyboardMarkup(rows) if rows else None

    async def orphan_callback_handler(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Handle one-tap /orphans cleanup buttons with strict auth & ownership checks."""
        query = update.callback_query
        if query is None:
            return
        if not self.remote._authorized_query(query):
            await query.answer("Unauthorized", show_alert=True)
            return
        parts = (query.data or "").split("|", 2)
        if len(parts) != 3 or parts[0] != "orph":
            await query.answer("Invalid action", show_alert=True)
            return
        action, target = parts[1], parts[2].strip()
        thread_id = getattr(query.message, "message_thread_id", None)

        if action == "kill":
            if not self.tmux.owns_session(target):
                await query.answer("Refused: non-owned session", show_alert=True)
                return
            topics = await self.state.list_topics()
            if target in {t.tmux_session for t in topics}:
                await query.answer("Refused: session masih aktif", show_alert=True)
                return
            owned = await self.tmux.list_owned_sessions()
            if target not in owned:
                await query.answer("Session sudah tidak ada", show_alert=True)
            else:
                res = await self.tmux.kill_session(target)
                if not res.ok:
                    await query.answer(f"Gagal hapus {target}", show_alert=True)
                    return
                await query.answer(f"Dihapus: {target}")
                if thread_id is not None:
                    await self._notify_general(f"🗑️ Sesi yatim dihapus: {target}")
        elif action == "close":
            try:
                tid = int(target)
                if tid <= 0:
                    raise ValueError
            except ValueError:
                await query.answer("Invalid topic_id", show_alert=True)
                return
            topic = await self.state.get_topic(tid)
            if topic is None:
                await query.answer("Topic sudah tidak terdaftar", show_alert=True)
            else:
                async with self._lock_for(tid):
                    ok, msg = await self._cleanup_owned_topic(topic, reason="orphan_button_close")
                if not ok:
                    await query.answer("Refused: ownership check failed", show_alert=True)
                    return
                await query.answer(f"Ditutup: ID {tid}")
                remaining = len(await self.state.list_topics())
                await self._notify_general(f"🗑️ Tab dihapus: {topic.name} (ID {tid})\nTab aktif: {remaining}")
        else:
            await query.answer("Invalid action", show_alert=True)
            return

        # Refresh audit message in place.
        topics = await self.state.list_topics()
        owned = await self.tmux.list_owned_sessions()
        report = audit_orphans(topics, owned, self.tmux.owns_session, self.tmux.make_session_name)
        try:
            await query.edit_message_text(
                format_orphan_report(report, prefix=self.tmux.session_prefix),
                parse_mode=ParseMode.HTML,
                reply_markup=self._build_orphan_keyboard(report),
            )
        except TelegramError:
            pass

    async def help_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update):
            await self._reject(update)
            return
        text = (
            "<b>Perintah Harian</b>\n"
            "• /tab_new [folder] — buat tab baru\n"
            "• /tab_close — tutup tab ini\n"
            "• /agy · /codex · /opencode · /shell — ganti CLI\n"
            "• /cli [perintah] — menu &amp; kirim /command asli CLI\n"
            "• /cd &lt;folder&gt; — pindah folder kerja\n"
            "• /git — cek status &amp; diff read-only\n"
            "• /resume [cari] — lanjut sesi lama\n"
            "• /models [cari] — ganti model\n"
            "• /esc · /ctrl_c\n\n"
            "<b>Manajemen</b>\n"
            "• /status — info tab ini\n"
            "• /orphans — cek &amp; bersihkan sesi yatim\n\n"
            "<i>Pesan biasa di dalam tab langsung dikirim ke terminal.</i>"
        )
        msg = update.effective_message
        if msg:
            await msg.reply_text(text, parse_mode=ParseMode.HTML)

    async def status_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update):
            await self._reject(update)
            return
        topic_id = self._topic_id_from_update(update)
        if topic_id is None:
            topics = await self.state.list_topics()
            active = [t for t in topics if not t.topic_closed and not t.topic_missing_suspected]
            await update.effective_message.reply_text(
                f"Tab aktif: {len(active)}\nJalankan /status di dalam tab untuk detailnya."
            )
            return
        topic = await self.state.get_topic(topic_id)
        if topic is None:
            await self._reject(update, "Topic ini belum terdaftar.")
            return
        exists = await self.tmux.session_exists(topic.tmux_session)
        if not exists and topic.status != "exited":
            topic.status = "exited"
            topic.last_activity = utc_now()
            await self.state.upsert_topic(topic)
            self._schedule_dashboard_refresh()
        flags: list[str] = []
        if topic.topic_closed:
            flags.append("closed")
        if topic.topic_missing_suspected:
            flags.append("missing?")
        flag_str = f" ({', '.join(flags)})" if flags else ""
        await update.effective_message.reply_text(
            f"{topic.name} · {topic.status}{flag_str}\n"
            f"ID {topic.topic_id} · {topic.tmux_session}\n"
            f"{topic.workdir}"
        )

    async def tab_new_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update):
            await self._reject(update)
            return
        if not self.tmux.is_available():
            await self._reject(update, "tmux is not installed or not found.")
            return
        arg = " ".join(context.args).strip() if context.args else ""
        workdir = self._resolve_workdir(arg or None)
        if not workdir.exists() or not workdir.is_dir():
            await self._reject(update, f"Directory does not exist: {workdir}")
            return
        if not self.config.is_path_allowed(workdir):
            await self._reject(update, f"Directory is outside allowed roots: {workdir}")
            return

        project_name = self._project_name_from_dir(workdir)
        assert self.topic_manager is not None
        try:
            info = await self.topic_manager.create_topic(project_name, mode="SHELL")
        except TelegramError as exc:
            logger.exception("Failed to create topic")
            await self._reject(update, f"Failed to create topic: {exc}")
            return

        session_name = self.tmux.make_session_name(info.topic_id)
        res = await self.tmux.create_session(session_name, str(workdir))
        if not res.ok:
            logger.error("Failed to create tmux session: %s %s", res.stdout, res.stderr)
            # Cleanup topic on failure.
            try:
                await self.topic_manager.delete_topic(info.topic_id)
            except Exception:
                pass
            await self._reject(update, f"Failed to create tmux session: {res.stderr or res.stdout}")
            return

        topic = TopicState(
            topic_id=info.topic_id,
            name=info.name,
            tmux_session=session_name,
            workdir=str(workdir),
            mode="SHELL",
            status="idle",
            last_activity=utc_now(),
            last_output="",
        )
        await self.state.upsert_topic(topic)
        await self._start_watcher(info.topic_id)
        await self._refresh_dashboard_safe()

        # Send confirmation in General/current chat.
        msg = update.effective_message
        if msg:
            await msg.reply_text(f"✅ Tab siap: {project_name} (ID {info.topic_id})\n{workdir}")
        # Also post a short welcome line in the new topic.
        await self._send_topic_message(info.topic_id, f"📁 {workdir} · SHELL")

    def _is_verified_topic_session(self, topic: TopicState) -> bool:
        if not isinstance(topic.topic_id, int) or isinstance(topic.topic_id, bool) or topic.topic_id <= 0:
            return False
        if hasattr(self.tmux, "is_session_for_topic"):
            return bool(self.tmux.is_session_for_topic(topic.tmux_session, topic.topic_id))
        return self.tmux.owns_session(topic.tmux_session) and topic.tmux_session == self.tmux.make_session_name(topic.topic_id)

    async def _cleanup_owned_topic(self, topic: TopicState, *, reason: str) -> tuple[bool, str]:
        """Safely stop watcher, kill verified owned tmux session, and remove state."""
        topic_id = topic.topic_id
        if not self._is_verified_topic_session(topic):
            logger.error(
                "Refusing cleanup for topic %s (%s): session binding %r failed ownership verification",
                topic_id,
                reason,
                topic.tmux_session,
            )
            return False, f"Refused: session '{topic.tmux_session}' failed ownership verification for topic {topic_id}."

        await self._stop_watcher(topic_id)
        kill_res = await self.tmux.kill_session(topic.tmux_session)
        if not kill_res.ok and "can't find session" not in (kill_res.stderr or "").lower():
            logger.warning("Kill session issue for %s (%s): %s", topic.tmux_session, reason, kill_res.stderr)

        if hasattr(self.remote, "_clear_picker"):
            self.remote._clear_picker(topic_id)
        self.observer.clear_topic(topic_id)
        self.processor.clear_topic(topic_id)
        await self.state.remove_topic(topic_id)
        await self._refresh_dashboard_safe()
        logger.info("Cleaned up topic %s (%s, reason=%s)", topic_id, topic.tmux_session, reason)
        return True, f"Cleaned up topic {topic_id} and session {topic.tmux_session}."

    async def tab_close_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update):
            await self._reject(update)
            return
        topic_id = self._topic_id_from_update(update)
        if topic_id is None:
            await self._reject(update, "Jalankan /tab_close di dalam tab yang mau ditutup.")
            return
        topic = await self.state.get_topic(topic_id)
        if topic is None:
            await self._reject(update, "This topic is not registered with this bot.")
            return

        async with self._lock_for(topic_id):
            ok, msg = await self._cleanup_owned_topic(topic, reason="tab_close")
            if not ok:
                await self._reject(update, msg)
                return

            try:
                assert self.topic_manager is not None
                await self.topic_manager.delete_topic(topic_id)
            except TelegramError as exc:
                logger.error("Failed to delete topic %s: %s", topic_id, exc)
                # Topic state is already removed; report error and notify General.
                remaining = len(await self.state.list_topics())
                await self._notify_general(
                    f"🗑️ Tab dihapus dari orchestrator: {topic.name} (ID {topic_id})\n"
                    f"Topic Telegram gagal dihapus: {exc}\n"
                    f"Tab aktif: {remaining}"
                )
                return

        remaining = len(await self.state.list_topics())
        await self._notify_general(f"🗑️ Tab ditutup: {topic.name} (ID {topic_id})\nTab aktif: {remaining}")
        logger.info("Closed topic %s (%s)", topic_id, topic.name)

    # ---------- Native Telegram forum topic lifecycle ----------

    async def on_forum_topic_closed(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Handle Telegram native forum_topic_closed service message.

        Policy: closing a forum topic in Telegram is reversible, so preserve the
        tmux session, mark the topic closed, stop its watcher, invalidate stale
        remote controls, and update the General dashboard active count once.
        """
        if not self._is_authorized(update):
            return
        event, topic_id = classify_topic_service_event(update.effective_message)
        if event != "closed" or topic_id is None:
            logger.debug("Ignoring invalid forum_topic_closed event (event=%s, topic_id=%s)", event, topic_id)
            return
        topic = await self.state.get_topic(topic_id)
        if topic is None:
            logger.info("Native topic close ignored for unregistered topic %s", topic_id)
            return
        async with self._lock_for(topic_id):
            if topic.topic_closed:
                return  # duplicate event; suppress repeated updates
            topic.topic_closed = True
            topic.topic_closed_at = utc_now()
            topic.ui_nonce = ""
            topic.last_event = "topic_closed"
            topic.last_event_fingerprint = f"topic_closed:{topic_id}"
            topic.last_activity = utc_now()
            await self._stop_watcher(topic_id)
            if hasattr(self.remote, "_clear_picker"):
                self.remote._clear_picker(topic_id)
            self.observer.clear_topic(topic_id)
            self.processor.clear_topic(topic_id)
            await self.state.upsert_topic(topic)
        logger.info(
            "Native topic %s closed; watcher stopped and tmux session %s preserved",
            topic_id,
            topic.tmux_session,
        )
        self._schedule_dashboard_refresh()

    async def on_forum_topic_reopened(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Handle Telegram native forum_topic_reopened service message."""
        if not self._is_authorized(update):
            return
        event, topic_id = classify_topic_service_event(update.effective_message)
        if event != "reopened" or topic_id is None:
            logger.debug("Ignoring invalid forum_topic_reopened event (event=%s, topic_id=%s)", event, topic_id)
            return
        topic = await self.state.get_topic(topic_id)
        if topic is None:
            logger.info("Native topic reopen ignored for unregistered topic %s", topic_id)
            return
        exists = False
        async with self._lock_for(topic_id):
            if not topic.topic_closed and not topic.topic_missing_suspected:
                return  # duplicate event; suppress repeated updates
            topic.topic_closed = False
            topic.topic_closed_at = ""
            topic.topic_missing_suspected = False
            topic.topic_missing_reason = ""
            topic.last_event = "topic_reopened"
            topic.last_event_fingerprint = f"topic_reopened:{topic_id}"
            topic.last_activity = utc_now()
            exists = await self.tmux.session_exists(topic.tmux_session)
            if exists:
                if topic.status == "exited":
                    topic.status = "idle"
            else:
                topic.status = "exited"
                topic.last_event_fingerprint = f"exited:{topic.tmux_session}"
            await self.state.upsert_topic(topic)
            if exists:
                await self._start_watcher(topic_id)
        logger.info("Native topic %s reopened (tmux_exists=%s)", topic_id, exists)
        note = (
            f"[Topic reopened] Preserved tmux session {topic.tmux_session} resumed."
            if exists
            else f"[Topic reopened] tmux session {topic.tmux_session} is no longer running."
        )
        await self._send_topic_message(topic_id, note)
        self._schedule_dashboard_refresh()

    async def on_forum_topic_edited(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Sync topic display name if a registered topic is renamed natively."""
        if not self._is_authorized(update):
            return
        msg = update.effective_message
        event, topic_id = classify_topic_service_event(msg)
        if event != "edited" or topic_id is None:
            return
        edited = getattr(msg, "forum_topic_edited", None)
        new_name = getattr(edited, "name", None) if edited is not None else None
        if not new_name:
            return
        topic = await self.state.get_topic(topic_id)
        if topic is None or topic.name == new_name:
            return
        async with self._lock_for(topic_id):
            topic.name = str(new_name)[:120]
            topic.last_activity = utc_now()
            await self.state.upsert_topic(topic)
        self._schedule_dashboard_refresh()

    async def on_forum_topic_created(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Log natively created forum topics without auto-creating tmux sessions."""
        if not self._is_authorized(update):
            return
        _, topic_id = classify_topic_service_event(update.effective_message)
        logger.info("Native topic created event observed (topic_id=%s); no tmux session auto-created", topic_id)

    async def on_unknown_topic_event(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Safely ignore unsupported or unknown forum status updates."""
        if not self._is_authorized(update):
            return
        event, topic_id = classify_topic_service_event(update.effective_message)
        logger.debug("Ignoring unknown/unsupported topic status event (event=%s, topic_id=%s)", event, topic_id)

    async def handle_topic_deleted_event(
        self,
        topic_id: int | None,
        *,
        verified: bool = False,
        source: str = "",
    ) -> tuple[bool, str]:
        """Clean up state and owned tmux session only on verified deletion evidence.

        IMPORTANT: Telegram Bot API 8.2 / python-telegram-bot 21.10 does NOT emit
        a forum_topic_deleted event. Nothing in this bot invokes this automatically.
        """
        if not verified:
            logger.warning("Refusing unverified topic delete request (topic_id=%s, source=%s)", topic_id, source)
            return False, "Refused: topic deletion event is not verified."
        if not isinstance(topic_id, int) or isinstance(topic_id, bool) or topic_id <= 0:
            return False, "Refused: invalid topic_id."
        topic = await self.state.get_topic(topic_id)
        if topic is None:
            return False, f"Topic {topic_id} not found in state."
        async with self._lock_for(topic_id):
            return await self._cleanup_owned_topic(topic, reason=f"verified_delete:{source or 'unknown'}")

    async def orphans_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Read-only audit of state.json vs owned tmux sessions, plus explicit recovery."""
        if not self._is_authorized(update):
            await self._reject(update)
            return
        args = list(context.args) if context.args else []
        sub = args[0].lower() if args else "audit"

        if sub == "audit" and len(args) <= 1:
            topics = await self.state.list_topics()
            owned = await self.tmux.list_owned_sessions()
            report = audit_orphans(topics, owned, self.tmux.owns_session, self.tmux.make_session_name)
            await update.effective_message.reply_text(
                format_orphan_report(report, prefix=self.tmux.session_prefix),
                parse_mode=ParseMode.HTML,
                reply_markup=self._build_orphan_keyboard(report),
            )
            return

        if sub == "kill" and len(args) == 2:
            target = args[1].strip()
            if not self.tmux.owns_session(target):
                await self._reject(
                    update,
                    f"Refused: '{target}' is outside owned prefix '{self.tmux.session_prefix}_'.",
                )
                return
            topics = await self.state.list_topics()
            tracked = {t.tmux_session for t in topics}
            if target in tracked:
                await self._reject(
                    update,
                    f"Refused: '{target}' is actively tracked in state.json. Use /orphans close <topic_id> or /tab_close.",
                )
                return
            owned = await self.tmux.list_owned_sessions()
            if target not in owned:
                await self._reject(update, f"Owned orphan tmux session not found: '{target}'.")
                return
            res = await self.tmux.kill_session(target)
            if not res.ok:
                await self._reject(update, f"Failed to kill orphan session '{target}': {res.stderr or res.stdout}")
                return
            await update.effective_message.reply_text(f"🗑️ Sesi yatim dihapus: {target}")
            if self._topic_id_from_update(update) is not None:
                await self._notify_general(f"🗑️ Sesi yatim dihapus: {target}")
            return

        if sub == "close" and len(args) == 2:
            raw_tid = args[1].strip()
            try:
                topic_id = int(raw_tid)
                if topic_id <= 0:
                    raise ValueError
            except ValueError:
                await self._reject(update, "Invalid topic_id. Usage: /orphans close <topic_id>")
                return
            topic = await self.state.get_topic(topic_id)
            if topic is None:
                await self._reject(update, f"Topic {topic_id} is not registered in state.json.")
                return
            async with self._lock_for(topic_id):
                ok, msg = await self._cleanup_owned_topic(topic, reason="manual_orphan_close")
            if not ok:
                await self._reject(update, msg)
                return
            remaining = len(await self.state.list_topics())
            notice = f"🗑️ Tab dihapus: {topic.name} (ID {topic_id})\nTab aktif: {remaining}"
            await update.effective_message.reply_text(notice)
            if self._topic_id_from_update(update) is not None:
                await self._notify_general(notice)
            return

        await self._reject(
            update,
            (
                "Usage:\n"
                "/orphans — read-only audit of state.json vs owned tmux sessions\n"
                "/orphans kill <session_name> — kill an untracked owned tmux session\n"
                "/orphans close <topic_id> — remove state and kill owned tmux session for a closed/deleted topic\n\n"
                f"Note: {TELEGRAM_TOPIC_API_NOTE}"
            ),
        )

    def _resolve_cli_bin(self, mode: str) -> str | None:
        key = mode.lower()
        configured = self.config.cli_paths.get(key, key)
        # Accept absolute/relative path or command name.
        if "/" in configured:
            p = Path(configured).expanduser()
            if p.exists() and os.access(str(p), os.X_OK):
                return str(p)
            return None
        found = shutil.which(configured)
        return found

    async def _switch_mode(self, update: Update, mode: str) -> None:
        if not self._is_authorized(update):
            await self._reject(update)
            return
        topic_id = self._topic_id_from_update(update)
        if topic_id is None:
            await self._reject(update, "Run this command inside a project topic.")
            return
        topic = await self.state.get_topic(topic_id)
        if topic is None:
            await self._reject(update, "This topic is not registered with this bot.")
            return

        mode = mode.upper()
        async with self._lock_for(topic_id):
            if mode in CLI_MODES:
                bin_path = self._resolve_cli_bin(mode)
                if not bin_path:
                    await self._reject(update, f"{mode} executable not found. Check installation/PATH.")
                    return
            if topic.mode == mode:
                await update.effective_message.reply_text(f"Already in {mode} mode.")
                return

            # Switch CLI cleanly via respawn-pane in the live working directory
            # so commands like /codex never get typed into a still-open AGY prompt.
            if topic.mode in CLI_MODES and topic.mode != mode:
                live_dir = await self.tmux.pane_path(topic.tmux_session) if hasattr(self.tmux, "pane_path") else ""
                target_dir = live_dir if live_dir and Path(live_dir).is_dir() else topic.workdir
                if hasattr(self.tmux, "respawn_pane"):
                    rres = await self.tmux.respawn_pane(topic.tmux_session, target_dir)
                    if not rres.ok:
                        await self._reject(update, f"Failed to reset pane for {mode}: {rres.stderr or rres.stdout}")
                        return
                    topic.workdir = target_dir
                    await asyncio.sleep(0.15)
                else:
                    await self.tmux.send_ctrl_c(topic.tmux_session)
                    await asyncio.sleep(0.2)

            if mode in CLI_MODES:
                bin_path = self._resolve_cli_bin(mode)
                assert bin_path is not None
                cmd = shlex.quote(bin_path)
                res = await self.tmux.send_text(topic.tmux_session, cmd, enter=True)
                if not res.ok:
                    await self._reject(update, f"Failed to start {mode}: {res.stderr or res.stdout}")
                    return

            topic.mode = mode
            topic.status = "running" if mode in CLI_MODES else "idle"
            topic.cli_seen = False
            topic.last_output = ""
            topic.last_event = ""
            topic.last_event_fingerprint = ""
            topic.last_activity = utc_now()
            self._unsent_delta.pop(topic_id, None)
            self.observer.clear_topic(topic_id)
            self.processor.clear_topic(topic_id)
            # Compute display name immediately; rename Telegram topic in background so replies stay instant.
            project_name = Path(topic.workdir).name or "project"
            base_name = topic.name.rsplit(" [", 1)[0] if " [" in topic.name else project_name
            topic.name = f"{base_name} [{mode}]"
            await self.state.upsert_topic(topic)

        await update.effective_message.reply_text(f"Mode: {mode}")
        if self.topic_manager is not None:
            rename_task = asyncio.create_task(self.topic_manager.rename_topic(topic_id, base_name, mode))
            self._capture_tasks.add(rename_task)
            rename_task.add_done_callback(self._capture_tasks.discard)
        if topic.control_message_id is not None:
            await self.remote._show_remote(topic, f"Active CLI: {mode}")
        self._schedule_dashboard_refresh()
        self._spawn_capture(topic_id, delay=0.3)

    async def shell_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await self._switch_mode(update, "SHELL")

    async def agy_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await self._switch_mode(update, "AGY")

    async def codex_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await self._switch_mode(update, "CODEX")

    async def opencode_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await self._switch_mode(update, "OPENCODE")

    async def ctrl_c_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update):
            await self._reject(update)
            return
        topic_id = self._topic_id_from_update(update)
        if topic_id is None:
            await self._reject(update, "Run /ctrl_c inside a project topic.")
            return
        topic = await self.state.get_topic(topic_id)
        if topic is None:
            await self._reject(update, "This topic is not registered with this bot.")
            return
        async with self._lock_for(topic_id):
            res = await self.tmux.send_ctrl_c(topic.tmux_session)
            self._pending_interrupt.add(topic_id)
            topic.last_activity = utc_now()
            await self.state.upsert_topic(topic)
        if not res.ok:
            await self._reject(update, f"Failed to send Ctrl+C: {res.stderr or res.stdout}")
            return
        await update.effective_message.reply_text("Sent Ctrl+C.")
        self._spawn_capture(topic_id, delay=0.25)

    async def forward_text(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._is_authorized(update):
            return
        msg = update.effective_message
        if msg is None or msg.text is None:
            return
        topic_id = self._topic_id_from_update(update)
        if topic_id is None:
            # Ignore general topic chatter.
            return
        topic = await self.state.get_topic(topic_id)
        if topic is None:
            # Not a registered topic; ignore.
            return

        text = self._strip_bot_mention(msg.text)
        if topic.mode.upper() == "AGY" and text.strip().lower() in {"/usage", "/quota"}:
            report_text = await self._send_agy_usage_report(topic)
            await msg.reply_text(report_text)
            return
        # If it's a command but not one of ours, forward it as-is (including slash).
        # This handler is used for both plain text and unknown commands.
        # If a real message arrives in a topic previously flagged closed/suspected missing,
        # clear those stale flags and resume monitoring cleanly.
        reopened_from_message = False
        async with self._lock_for(topic_id):
            if topic.topic_closed or topic.topic_missing_suspected:
                topic.topic_closed = False
                topic.topic_closed_at = ""
                topic.topic_missing_suspected = False
                topic.topic_missing_reason = ""
                reopened_from_message = True
            if not await self.tmux.session_exists(topic.tmux_session):
                topic.status = "exited"
                await self.state.upsert_topic(topic)
                await self._reject(update, "tmux session is not running. Use /tab_close or recreate the tab.")
                await self._refresh_dashboard_safe()
                return
            if text.strip().startswith("/"):
                self.processor.expect_command(topic_id, text.strip())
            elif topic.mode in CLI_MODES:
                topic.status = "running"
            res = await self.tmux.send_text(topic.tmux_session, text, enter=True)
            topic.last_activity = utc_now()
            await self.state.upsert_topic(topic)
        if reopened_from_message:
            await self._start_watcher(topic_id)
            self._schedule_dashboard_refresh()
        if not res.ok:
            await self._reject(update, f"Failed to send input: {res.stderr or res.stdout}")
            return
        if not text.strip().startswith("/") and topic.mode in CLI_MODES:
            # Immediate feedback bubble (updated in place by heartbeat & deleted on completion).
            proj_name = Path(topic.workdir).name or ""
            ack_html = format_report(ProcessedReport(kind="running", cli=topic.mode, project=proj_name))
            task = asyncio.create_task(self._upsert_status_message(topic_id, ack_html))
            self._capture_tasks.add(task)
            task.add_done_callback(self._capture_tasks.discard)
        self._spawn_capture(topic_id, delay=0.25)

    async def unknown_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        # Forward unknown slash commands (e.g. /resume, /model) to active terminal.
        await self.forward_text(update, context)

    async def handle_plain_text(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await self.forward_text(update, context)

    async def reconcile_on_startup(self) -> None:
        await self.state.load()
        self._state_loaded = True
        topics = await self.state.list_topics()
        logger.info("Loaded %d topic(s) from state", len(topics))
        for topic in topics:
            # Invalidate control buttons from before this restart; keep fingerprint in processor memory
            # so the already-delivered final report is not re-sent on the first watcher tick.
            persisted_fp = topic.last_event_fingerprint
            if topic.ui_nonce or topic.last_event_fingerprint:
                topic.ui_nonce = ""
                topic.last_event_fingerprint = ""
                await self.state.upsert_topic(topic)
            exists = await self.tmux.session_exists(topic.tmux_session)
            if exists:
                if topic.status == "exited":
                    topic.status = "idle"
                    topic.last_activity = utc_now()
                    await self.state.upsert_topic(topic)
            else:
                if topic.status != "exited":
                    topic.status = "exited"
                    topic.last_activity = utc_now()
                    await self.state.upsert_topic(topic)
            if topic.last_output:
                self.observer.seed(topic.topic_id, topic.last_output, topic.workdir)
            if persisted_fp:
                self.processor.seed_delivered(topic.topic_id, persisted_fp, topic.status)
            if not topic.topic_closed:
                await self._start_watcher(topic.topic_id)

        # Audit owned tmux sessions and state consistency (read-only; never kills).
        owned = await self.tmux.list_owned_sessions()
        report = audit_orphans(topics, owned, self.tmux.owns_session, self.tmux.make_session_name)
        if report.orphan_tmux_sessions:
            logger.warning("Owned tmux sessions not in state (left untouched): %s", report.orphan_tmux_sessions)
        if report.closed_topics:
            logger.info("Closed topics with preserved state: %s", [t.topic_id for t in report.closed_topics])
        if report.suspected_missing_topics:
            logger.warning(
                "Topics suspected missing on Telegram (left untouched): %s",
                [t.topic_id for t in report.suspected_missing_topics],
            )
        if report.invalid_bindings:
            logger.error(
                "Topics with invalid session bindings (refused automatically): %s",
                [(t.topic_id, t.tmux_session) for t in report.invalid_bindings],
            )

    def _build_cli_slash_keyboard(self, topic_id: int, nonce: str, mode: str) -> InlineKeyboardMarkup | None:
        cmds = CLI_SLASH_COMMANDS.get(mode.upper(), ())
        if not cmds:
            return None
        rows: list[list[InlineKeyboardButton]] = []
        row: list[InlineKeyboardButton] = []
        for cmd, desc in cmds:
            cb = f"cli|{topic_id}|{nonce}|{cmd}"
            if len(cb.encode("utf-8")) > 64:
                continue
            row.append(InlineKeyboardButton(cmd, callback_data=cb))
            if len(row) == 3:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        cancel_cb = f"cli|{topic_id}|{nonce}|__cancel__"
        rows.append([InlineKeyboardButton("Batal", callback_data=cancel_cb)])
        return InlineKeyboardMarkup(rows)

    def _strip_bot_mention(self, text: str) -> str:
        """Strip trailing @botname from a leading slash command (e.g. /usage@mybot -> /usage)."""
        stripped = text.strip()
        if not stripped.startswith("/"):
            return text
        parts = stripped.split(None, 1)
        cmd = parts[0]
        if "@" in cmd:
            cmd = cmd.split("@", 1)[0]
        return cmd if len(parts) == 1 else f"{cmd} {parts[1]}"

    async def _send_agy_usage_report(self, topic: TopicState) -> str:
        """Fetch live AGY quota via official `agy usage --json` (no modal stuck in tmux)."""
        bin_path = self._resolve_cli_bin("AGY")
        if not bin_path:
            return "❌ Binary agy tidak ditemukan."
        try:
            res = await asyncio.wait_for(self.quota.sync("AGY", bin_path, topic.workdir, force=True), timeout=10.0)
        except asyncio.TimeoutError:
            return "❌ Timeout saat mengambil kuota AGY."
        if res.state != "authenticated":
            return f"⚠️ Kuota AGY ({res.state}): {res.summary}"
        blocks: list[str] = ["📊 Kuota AGY"]
        for detail in res.details:
            short = detail.replace("GEMINI MODELS ", "").replace(" Remaining:", ":").strip()
            if " (reset " in short and short.endswith(")"):
                main, reset = short[:-1].split(" (reset ", 1)
                main = main.replace(": ", " — ")
                blocks.append(f"{main}\nReset: {reset}")
            else:
                blocks.append(short.replace(": ", " — "))
        self._schedule_dashboard_refresh()
        return "\n\n".join(blocks)

    async def cli_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Show verified native CLI slash command buttons, or forward /cli <cmd> directly."""
        if not self._is_authorized(update):
            await self._reject(update)
            return
        topic_id = self._topic_id_from_update(update)
        if topic_id is None:
            await self._reject(update, "Jalankan /cli di dalam tab CLI.")
            return
        topic = await self.state.get_topic(topic_id)
        if topic is None:
            await self._reject(update, "Topic ini belum terdaftar.")
            return
        if topic.topic_closed:
            await self._reject(update, "Topic sedang tertutup. Buka kembali dulu.")
            return
        if not await self.tmux.session_exists(topic.tmux_session):
            await self._reject(update, "Sesi tmux tidak sedang berjalan.")
            return
        if not self.tmux.owns_session(topic.tmux_session):
            await self._reject(update, "Refused: session ownership check failed.")
            return

        args = list(context.args) if context.args else []
        if args:
            raw = self._strip_bot_mention(" ".join(args).strip())
            cmd_text = raw if raw.startswith("/") else f"/{raw}"
            if topic.mode.upper() == "AGY" and cmd_text.lower() in {"/usage", "/quota"}:
                text = await self._send_agy_usage_report(topic)
                await update.effective_message.reply_text(text)
                return
            async with self._lock_for(topic_id):
                self.processor.expect_command(topic_id, cmd_text)
                res = await self.tmux.send_text(topic.tmux_session, cmd_text, enter=True)
                topic.last_activity = utc_now()
                await self.state.upsert_topic(topic)
            if not res.ok:
                await self._reject(update, f"Gagal kirim {cmd_text}: {res.stderr or res.stdout}")
                return
            await update.effective_message.reply_text(f"↪️ {topic.mode}: {cmd_text}")
            self._spawn_capture(topic_id, delay=0.6)
            return

        mode = topic.mode.upper()
        cmds = CLI_SLASH_COMMANDS.get(mode, ())
        if not cmds:
            if mode == "OPENCODE":
                await update.effective_message.reply_text(
                    "<b>OPENCODE</b> · ketik <code>/cli /model</code>\n"
                    "<i>Daftar otomatis belum tersedia.</i>",
                    parse_mode=ParseMode.HTML,
                )
            else:
                await update.effective_message.reply_text(
                    "Mode ini bukan CLI AI. Ganti ke /agy, /codex, atau /opencode dulu."
                )
            return

        nonce = self.remote._new_nonce(topic)
        await self.state.upsert_topic(topic)
        markup = self._build_cli_slash_keyboard(topic_id, nonce, mode)
        await update.effective_message.reply_text(
            f"<b>{html_escape(mode)}</b> · pilih perintah\n<i>Atau ketik /cli /&lt;cmd&gt;</i>",
            parse_mode=ParseMode.HTML,
            reply_markup=markup,
        )

    async def cli_callback_handler(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Handle one-tap native CLI slash command buttons safely."""
        query = update.callback_query
        if query is None:
            return
        if not self.remote._authorized_query(query):
            await query.answer("Unauthorized", show_alert=True)
            return
        parts = (query.data or "").split("|", 3)
        if len(parts) != 4 or parts[0] != "cli":
            await query.answer("Invalid action", show_alert=True)
            return
        try:
            payload_tid = int(parts[1])
        except ValueError:
            await query.answer("Invalid topic", show_alert=True)
            return
        nonce, cmd = parts[2], parts[3]
        thread_id = getattr(query.message, "message_thread_id", None)
        if thread_id is None or thread_id != payload_tid:
            await query.answer("Wrong topic", show_alert=True)
            return

        async with self.remote._cb_lock_for(thread_id):
            topic = await self.state.get_topic(thread_id)
            if topic is None or not topic.ui_nonce or topic.ui_nonce != nonce:
                await query.answer("Tombol sudah kadaluarsa, jalankan /cli", show_alert=True)
                return
            if topic.topic_closed:
                await query.answer("Topic sedang tertutup", show_alert=True)
                return
            if not await self.tmux.session_exists(topic.tmux_session) or not self.tmux.owns_session(topic.tmux_session):
                topic.ui_nonce = ""
                await self.state.upsert_topic(topic)
                await query.answer("Sesi tmux tidak aktif", show_alert=True)
                return

            if cmd == "__cancel__":
                topic.ui_nonce = ""
                await self.state.upsert_topic(topic)
                await query.answer("Dibatalkan")
                try:
                    await query.edit_message_text("Dibatalkan.")
                except TelegramError:
                    pass
                return

            allowed = {c for c, _ in CLI_SLASH_COMMANDS.get(topic.mode.upper(), ())}
            if cmd not in allowed:
                await query.answer("Command tidak valid untuk mode ini", show_alert=True)
                return

            # Clear nonce before sending so double-tap never sends twice.
            topic.ui_nonce = ""
            topic.last_activity = utc_now()
            await self.state.upsert_topic(topic)

            # Use official `agy usage --json` directly for /usage so all buckets appear cleanly
            # without trapping the interactive tmux pane inside a scrollable modal.
            if topic.mode.upper() == "AGY" and cmd in {"/usage", "/quota"}:
                await query.answer("Mengambil kuota AGY...")
                text = await self._send_agy_usage_report(topic)
                try:
                    await query.edit_message_text(text)
                except TelegramError:
                    await self._send_topic_message(thread_id, text)
                return

            async with self._lock_for(thread_id):
                self.processor.expect_command(thread_id, cmd)
                res = await self.tmux.send_text(topic.tmux_session, cmd, enter=True)
            if not res.ok:
                await query.answer("Gagal mengirim command", show_alert=True)
                return
            await query.answer(f"Dikirim: {cmd}")
            try:
                await query.edit_message_text(f"↪️ {html_escape(topic.mode)}: <code>{html_escape(cmd)}</code>", parse_mode=ParseMode.HTML)
            except TelegramError:
                pass
            self._spawn_capture(thread_id, delay=0.6)

    async def error_handler(self, update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
        err = context.error
        if isinstance(err, TelegramError):
            logger.warning("Telegram error while handling update: %s", err)
            return
        logger.error("Unhandled exception while handling update", exc_info=err)

    async def _run_readonly_git(self, workdir: str, *git_args: str, timeout: float = 8.0) -> tuple[int, str, str]:
        proc: asyncio.subprocess.Process | None = None
        try:
            proc = await asyncio.create_subprocess_exec(
                "git",
                "-C",
                workdir,
                *git_args,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
            return proc.returncode or 0, out_b.decode("utf-8", errors="replace"), err_b.decode("utf-8", errors="replace")
        except asyncio.TimeoutError:
            if proc is not None and proc.returncode is None:
                proc.kill()
                try:
                    await proc.communicate()
                except Exception:
                    pass
            return 124, "", "git command timed out"
        except asyncio.CancelledError:
            if proc is not None and proc.returncode is None:
                proc.kill()
                try:
                    await proc.communicate()
                except Exception:
                    pass
            raise
        except Exception as exc:
            return 1, "", str(exc)

    async def cd_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Change working directory in SHELL mode and keep state.json in sync."""
        if not self._is_authorized(update):
            await self._reject(update)
            return
        topic_id = self._topic_id_from_update(update)
        if topic_id is None:
            await self._reject(update, "Jalankan /cd di dalam tab.")
            return
        topic = await self.state.get_topic(topic_id)
        if topic is None:
            await self._reject(update, "Topic ini belum terdaftar.")
            return
        if topic.topic_closed:
            await self._reject(update, "Topic sedang tertutup.")
            return
        raw = " ".join(context.args).strip() if context.args else ""
        if not raw:
            live = await self.tmux.pane_path(topic.tmux_session) if hasattr(self.tmux, "pane_path") else ""
            await update.effective_message.reply_text(f"📁 {live or topic.workdir}")
            return
        if topic.mode in CLI_MODES:
            await self._reject(
                update,
                "Sedang di mode CLI. Kembali ke /shell dulu untuk /cd (agar tidak terkirim sebagai prompt).",
            )
            return
        base_dir = await self.tmux.pane_path(topic.tmux_session) if hasattr(self.tmux, "pane_path") else ""
        base_path = Path(base_dir) if base_dir and Path(base_dir).is_dir() else Path(topic.workdir)
        candidate = Path.home() if raw == "~" else Path(raw).expanduser()
        if not candidate.is_absolute():
            candidate = base_path / candidate
        resolved = candidate.resolve()
        if not resolved.exists() or not resolved.is_dir():
            await self._reject(update, f"Folder tidak ditemukan: {resolved}")
            return
        if not self.config.is_path_allowed(resolved):
            await self._reject(update, f"Folder di luar allowed roots: {resolved}")
            return
        async with self._lock_for(topic_id):
            if not await self.tmux.session_exists(topic.tmux_session):
                await self._reject(update, "Sesi tmux tidak aktif.")
                return
            res = await self.tmux.send_text(topic.tmux_session, f"cd {shlex.quote(str(resolved))}", enter=True)
            if not res.ok:
                await self._reject(update, f"Gagal pindah folder: {res.stderr or res.stdout}")
                return
            topic.workdir = str(resolved)
            topic.last_activity = utc_now()
            await self.state.upsert_topic(topic)
        await update.effective_message.reply_text(f"📁 {resolved}")
        self._schedule_dashboard_refresh()

    async def git_cmd(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Show concise read-only git status and diff summary for the topic directory."""
        if not self._is_authorized(update):
            await self._reject(update)
            return
        topic_id = self._topic_id_from_update(update)
        if topic_id is None:
            await self._reject(update, "Jalankan /git di dalam tab.")
            return
        topic = await self.state.get_topic(topic_id)
        if topic is None:
            await self._reject(update, "Topic ini belum terdaftar.")
            return
        live_dir = await self.tmux.pane_path(topic.tmux_session) if hasattr(self.tmux, "pane_path") else ""
        workdir = live_dir if live_dir and Path(live_dir).is_dir() else topic.workdir
        rc_s, out_s, err_s = await self._run_readonly_git(workdir, "status", "-sb")
        if rc_s != 0:
            await self._reject(update, f"Bukan repo git atau gagal: {(err_s or out_s).strip()[:200]}")
            return
        _, out_d, _ = await self._run_readonly_git(workdir, "diff", "--stat")
        status_lines = [l.rstrip() for l in out_s.splitlines() if l.strip()]
        if len(status_lines) > 15:
            status_lines = status_lines[:15] + [f"… (+{len(status_lines) - 15} file lagi)"]
        diff_lines = [l.rstrip() for l in out_d.splitlines() if l.strip()]
        if len(diff_lines) > 10:
            diff_lines = diff_lines[:10] + [f"… (+{len(diff_lines) - 10} baris lagi)"]
        parts = [f"📌 Git · {Path(workdir).name or workdir}", "\n".join(status_lines) or "clean"]
        if diff_lines:
            parts.append("\n".join(diff_lines))
        await update.effective_message.reply_text("\n\n".join(parts)[:3500])

    async def post_init(self, app: Application) -> None:
        self._app = app
        self.topic_manager = TopicManager(app.bot, self.config.allowed_chat_id)
        if not self.tmux.is_available():
            logger.error("tmux not found in PATH")
        try:
            await app.bot.set_my_commands(
                BOT_MENU_COMMANDS,
                scope=BotCommandScopeChat(chat_id=self.config.allowed_chat_id),
            )
            logger.info("Registered %d bot menu command(s) for chat %s", len(BOT_MENU_COMMANDS), self.config.allowed_chat_id)
        except TelegramError as exc:
            logger.warning("Failed to register bot menu commands: %s", exc)
        await self.reconcile_on_startup()
        self.healthcheck.start()
        await self._refresh_dashboard_safe()
        logger.info("Bot started. Authorized chat=%s user=%s", self.config.allowed_chat_id, self.config.allowed_user_id)

    async def post_shutdown(self, app: Application) -> None:
        self._shutting_down = True
        await self.healthcheck.stop()
        if self._quota_task and not self._quota_task.done():
            self._quota_task.cancel()
            try:
                await self._quota_task
            except asyncio.CancelledError:
                pass
        if self._dashboard_task and not self._dashboard_task.done():
            self._dashboard_task.cancel()
            try:
                await self._dashboard_task
            except asyncio.CancelledError:
                pass
        for topic_id in list(self._watch_tasks.keys()):
            await self._stop_watcher(topic_id)
        for task in list(self._capture_tasks):
            task.cancel()
        if self._capture_tasks:
            await asyncio.gather(*self._capture_tasks, return_exceptions=True)
        if self._state_loaded:
            await self.state.save()
        else:
            logger.warning("Skipping state.save() during shutdown because state.load() never completed")
        logger.info("Bot shut down cleanly")

    def build_application(self) -> Application:
        app = (
            ApplicationBuilder()
            .token(self.config.bot_token)
            .connect_timeout(10.0)
            .read_timeout(15.0)
            .write_timeout(15.0)
            .pool_timeout(10.0)
            .concurrent_updates(True)
            .post_init(self.post_init)
            .post_shutdown(self.post_shutdown)
            .build()
        )

        # Management commands.
        app.add_handler(CommandHandler("start", self.start_cmd))
        app.add_handler(CommandHandler("help", self.help_cmd))
        app.add_handler(CommandHandler("status", self.status_cmd))
        app.add_handler(CommandHandler("tab_new", self.tab_new_cmd))
        app.add_handler(CommandHandler("tab_close", self.tab_close_cmd))
        app.add_handler(CommandHandler("orphans", self.orphans_cmd))
        app.add_handler(CommandHandler("shell", self.shell_cmd))
        app.add_handler(CommandHandler("agy", self.agy_cmd))
        app.add_handler(CommandHandler("codex", self.codex_cmd))
        app.add_handler(CommandHandler("opencode", self.opencode_cmd))
        app.add_handler(CommandHandler("ctrl_c", self.ctrl_c_cmd))

        # Interactive CLI picker & key commands (/remote removed; use /esc, /ctrl_c, /enter, etc.).
        app.add_handler(CommandHandler("cli", self.cli_cmd))
        app.add_handler(CommandHandler("cd", self.cd_cmd))
        app.add_handler(CommandHandler("git", self.git_cmd))
        app.add_handler(CommandHandler("resume", self.remote.resume_cmd))
        app.add_handler(CommandHandler("models", self.remote.models_cmd))
        from .remote_keyboard import KEY_ACTIONS

        for action in KEY_ACTIONS:
            if action == "ctrl_c":
                continue  # registered explicitly above via self.ctrl_c_cmd
            app.add_handler(CommandHandler(action, partial(self.remote.key_command, action=action)))
        app.add_handler(CallbackQueryHandler(self.orphan_callback_handler, pattern=r"^orph\|"))
        app.add_handler(CallbackQueryHandler(self.approval_callback_handler, pattern=r"^appr\|"))
        app.add_handler(CallbackQueryHandler(self.cli_callback_handler, pattern=r"^cli\|"))
        app.add_handler(CallbackQueryHandler(self.remote.callback_handler))

        # Native Telegram forum topic lifecycle service messages.
        app.add_handler(MessageHandler(filters.StatusUpdate.FORUM_TOPIC_CLOSED, self.on_forum_topic_closed))
        app.add_handler(MessageHandler(filters.StatusUpdate.FORUM_TOPIC_REOPENED, self.on_forum_topic_reopened))
        app.add_handler(MessageHandler(filters.StatusUpdate.FORUM_TOPIC_EDITED, self.on_forum_topic_edited))
        app.add_handler(MessageHandler(filters.StatusUpdate.FORUM_TOPIC_CREATED, self.on_forum_topic_created))
        app.add_handler(
            MessageHandler(
                filters.StatusUpdate.GENERAL_FORUM_TOPIC_HIDDEN | filters.StatusUpdate.GENERAL_FORUM_TOPIC_UNHIDDEN,
                self.on_unknown_topic_event,
            )
        )

        # Unknown commands forwarded to terminal.
        app.add_handler(MessageHandler(filters.COMMAND, self.unknown_command))

        # Plain text forwarded to terminal.
        app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, self.handle_plain_text))

        # Safety: ignore non-text updates silently.
        app.add_error_handler(self.error_handler)
        return app


def run() -> None:
    config = Config.from_env()
    BOT_TOKEN_FILTER._token = config.bot_token
    bot = OrchestratorBot(config)
    application = bot.build_application()
    logger.info("Starting polling...")
    application.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=False)


if __name__ == "__main__":
    run()
