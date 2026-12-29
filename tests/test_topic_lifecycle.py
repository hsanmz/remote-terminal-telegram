"""Automated tests for Telegram native forum topic lifecycle sync and orphan detection."""

from __future__ import annotations

import asyncio
import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from telegram import (
    Chat,
    ForumTopicClosed,
    ForumTopicCreated,
    ForumTopicEdited,
    ForumTopicReopened,
    GeneralForumTopicHidden,
    Message,
    User,
)
from telegram.error import BadRequest
from telegram.ext import filters

from tg_orchestrator.bot import OrchestratorBot
from tg_orchestrator.config import Config
from tg_orchestrator.dashboard import publish_dashboard, render_dashboard
from tg_orchestrator.lifecycle import (
    audit_orphans,
    classify_topic_service_event,
    format_orphan_report,
    is_topic_thread_not_found_error,
)
from tg_orchestrator.quota import QuotaManager
from tg_orchestrator.state_manager import TopicState
from tg_orchestrator.tmux_manager import TmuxManager


def make_config(tmp_path: Path) -> Config:
    root = tmp_path / "root"
    root.mkdir(exist_ok=True)
    return Config(
        bot_token="TEST_TOKEN",
        allowed_user_id=111,
        allowed_chat_id=-100222,
        allowed_project_roots=[root],
        state_file=tmp_path / "state.json",
        cli_paths={"agy": "agy", "codex": "codex", "opencode": "opencode"},
    )


class FakeTmux:
    def __init__(self, prefix: str = "tgorch") -> None:
        self.session_prefix = prefix
        self.sessions: set[str] = set()
        self.killed: list[str] = []
        self.sent: list[tuple[str, str, bool]] = []

    def is_available(self) -> bool:
        return True

    def owns_session(self, name: str) -> bool:
        return name.startswith(f"{self.session_prefix}_")

    def make_session_name(self, topic_id: int) -> str:
        return f"{self.session_prefix}_{topic_id}"

    def is_session_for_topic(self, session_name: str, topic_id: int) -> bool:
        return (
            isinstance(topic_id, int)
            and not isinstance(topic_id, bool)
            and topic_id > 0
            and self.owns_session(session_name)
            and session_name == self.make_session_name(topic_id)
        )

    async def session_exists(self, name: str) -> bool:
        return name in self.sessions

    async def kill_session(self, name: str):
        if not self.owns_session(name):
            return SimpleNamespace(ok=False, returncode=1, stdout="", stderr="Refusing to kill non-owned tmux session")
        self.killed.append(name)
        self.sessions.discard(name)
        return SimpleNamespace(ok=True, returncode=0, stdout="", stderr="")

    async def list_owned_sessions(self) -> list[str]:
        return sorted(s for s in self.sessions if self.owns_session(s))

    async def capture_output(self, name: str, lines: int = 200) -> str:
        return ""

    async def pane_command(self, name: str) -> str:
        return "bash"

    async def send_text(self, name: str, text: str, enter: bool = True):
        self.sent.append((name, text, enter))
        return SimpleNamespace(ok=True, returncode=0, stdout="", stderr="")


class FakeTelegramBot:
    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.edits: list[dict] = []
        self.pins: list[int] = []
        self.send_error: Exception | None = None
        self.edit_error: Exception | None = None
        self._mid = 100

    async def send_message(self, **kwargs):
        if self.send_error is not None:
            raise self.send_error
        self.sent.append(kwargs)
        self._mid += 1
        return SimpleNamespace(message_id=self._mid)

    async def edit_message_text(self, **kwargs):
        if self.edit_error is not None:
            raise self.edit_error
        self.edits.append(kwargs)
        return SimpleNamespace(message_id=kwargs["message_id"])

    async def pin_chat_message(self, **kwargs):
        self.pins.append(kwargs["message_id"])


class FakeReplyMsg:
    def __init__(self, thread_id: int | None = None, text: str = "", **extra) -> None:
        self.message_thread_id = thread_id
        self.text = text
        self.replies: list[tuple[str, dict]] = []
        for k, v in extra.items():
            setattr(self, k, v)

    async def reply_text(self, text: str, **kwargs):
        self.replies.append((text, kwargs))


async def _offline_quota(*args, cwd=None):
    return 1, "", "offline"


async def make_bot(tmp_path: Path, topics: list[TopicState] | None = None, sessions: set[str] | None = None):
    bot = OrchestratorBot(make_config(tmp_path))
    bot.tmux = FakeTmux()
    bot.tmux.sessions = set(sessions or set())
    bot.quota = QuotaManager(runner=_offline_quota)
    bot._app = SimpleNamespace(bot=FakeTelegramBot())
    await bot.state.load()
    for t in topics or []:
        await bot.state.upsert_topic(t)
    await bot.state.set_dashboard_message_id(6)
    return bot


async def stop_bot_tasks(bot: OrchestratorBot) -> None:
    if bot._dashboard_task and not bot._dashboard_task.done():
        bot._dashboard_task.cancel()
        try:
            await bot._dashboard_task
        except asyncio.CancelledError:
            pass
    for tid in list(bot._watch_tasks.keys()):
        await bot._stop_watcher(tid)
    for task in list(bot._capture_tasks):
        task.cancel()
    if bot._capture_tasks:
        await asyncio.gather(*bot._capture_tasks, return_exceptions=True)


def make_topic(
    tid: int,
    *,
    mode: str = "SHELL",
    status: str = "idle",
    tmux_session: str | None = None,
    topic_closed: bool = False,
    topic_missing_suspected: bool = False,
) -> TopicState:
    return TopicState(
        topic_id=tid,
        name=f"proj{tid} [{mode}]",
        tmux_session=tmux_session if tmux_session is not None else f"tgorch_{tid}",
        workdir="/home/u/proj",
        mode=mode,
        status=status,
        ui_nonce="abc123",
        topic_closed=topic_closed,
        topic_missing_suspected=topic_missing_suspected,
    )


def make_tg_message(thread_id: int | None, **kwargs) -> Message:
    chat = Chat(id=-100222, type="supergroup", is_forum=True)
    user = User(id=111, first_name="Owner", is_bot=False)
    now = datetime.datetime.now(datetime.timezone.utc)
    return Message(
        message_id=55,
        date=now,
        chat=chat,
        from_user=user,
        message_thread_id=thread_id,
        is_topic_message=thread_id is not None,
        **kwargs,
    )


def make_update(msg, user_id: int = 111, chat_id: int = -100222):
    return SimpleNamespace(
        effective_user=SimpleNamespace(id=user_id),
        effective_chat=SimpleNamespace(id=chat_id),
        effective_message=msg,
    )


# ---------- PTB / Bot API capability checks ----------


def test_ptb_forum_topic_filter_capabilities():
    assert not hasattr(Message, "forum_topic_deleted")
    assert not hasattr(filters.StatusUpdate, "FORUM_TOPIC_DELETED")

    m_closed = make_tg_message(10, forum_topic_closed=ForumTopicClosed())
    m_reopen = make_tg_message(10, forum_topic_reopened=ForumTopicReopened())
    m_edited = make_tg_message(10, forum_topic_edited=ForumTopicEdited(name="renamed"))
    m_created = make_tg_message(10, forum_topic_created=ForumTopicCreated(name="new", icon_color=0))
    m_general = make_tg_message(None, general_forum_topic_hidden=GeneralForumTopicHidden())

    assert filters.StatusUpdate.FORUM_TOPIC_CLOSED.filter(m_closed)
    assert filters.StatusUpdate.FORUM_TOPIC_REOPENED.filter(m_reopen)
    assert filters.StatusUpdate.FORUM_TOPIC_EDITED.filter(m_edited)
    assert filters.StatusUpdate.FORUM_TOPIC_CREATED.filter(m_created)
    assert filters.StatusUpdate.GENERAL_FORUM_TOPIC_HIDDEN.filter(m_general)

    assert classify_topic_service_event(m_closed) == ("closed", 10)
    assert classify_topic_service_event(m_reopen) == ("reopened", 10)
    assert classify_topic_service_event(m_edited) == ("edited", 10)
    assert classify_topic_service_event(m_created) == ("created", 10)
    assert classify_topic_service_event(m_general) == ("unknown", None)


def test_state_backward_compatibility_without_lifecycle_fields():
    t = TopicState.from_dict(
        {
            "topic_id": 15,
            "name": "legacy [SHELL]",
            "tmux_session": "tgorch_15",
            "workdir": "/home/u",
        }
    )
    assert t.topic_closed is False
    assert t.topic_closed_at == ""
    assert t.topic_missing_suspected is False
    assert t.topic_missing_reason == ""


def test_tmux_is_session_for_topic_strict():
    tm = TmuxManager(session_prefix="tgorch")
    assert tm.is_session_for_topic("tgorch_10", 10) is True
    assert tm.is_session_for_topic("tgorch_11", 10) is False
    assert tm.is_session_for_topic("other_10", 10) is False
    assert tm.is_session_for_topic("tgorch_10", 0) is False
    assert tm.is_session_for_topic("tgorch_10", -5) is False
    assert tm.is_session_for_topic("tgorch_10", True) is False  # type: ignore[arg-type]


# ---------- Native close, reopen, edit, delete, unknown, duplicate ----------


@pytest.mark.asyncio
async def test_native_topic_close_preserves_session_and_syncs_dashboard(tmp_path: Path):
    t10 = make_topic(10, status="running")
    t20 = make_topic(20, status="idle")
    bot = await make_bot(tmp_path, [t10, t20], sessions={"tgorch_10", "tgorch_20"})
    await bot._start_watcher(10)
    await bot._start_watcher(20)
    try:
        upd = make_update(make_tg_message(10, forum_topic_closed=ForumTopicClosed()))
        await bot.on_forum_topic_closed(upd, context=SimpleNamespace())
        assert bot._dashboard_task is not None
        await asyncio.wait_for(bot._dashboard_task, timeout=3)

        updated10 = await bot.state.get_topic(10)
        updated20 = await bot.state.get_topic(20)
        assert updated10 is not None and updated10.topic_closed is True
        assert updated10.topic_closed_at != ""
        assert updated10.ui_nonce == ""
        assert 10 not in bot._watch_tasks
        assert "tgorch_10" in bot.tmux.sessions  # policy: reversible close preserves tmux
        assert bot.tmux.killed == []

        # Strict isolation: topic 20 untouched.
        assert updated20 is not None and updated20.topic_closed is False
        assert 20 in bot._watch_tasks
        assert "tgorch_20" in bot.tmux.sessions

        # Dashboard excludes closed topic from active count and cards.
        dash = bot._app.bot.edits[-1]["text"]
        assert "Active tabs:</b> 1" in dash
        assert "Closed topics (paused):</b> 1" in dash
        assert "proj20 [SHELL]" in dash
        assert "proj10 [SHELL]" not in dash
        assert bot._app.bot.sent == []  # no spam sent into closed topic
    finally:
        await stop_bot_tasks(bot)


@pytest.mark.asyncio
async def test_native_topic_reopen_resumes_watcher_and_syncs_dashboard(tmp_path: Path):
    t10 = make_topic(10, status="exited", topic_closed=True)
    bot = await make_bot(tmp_path, [t10], sessions={"tgorch_10"})
    try:
        upd = make_update(make_tg_message(10, forum_topic_reopened=ForumTopicReopened()))
        await bot.on_forum_topic_reopened(upd, context=SimpleNamespace())
        await asyncio.wait_for(bot._dashboard_task, timeout=3)

        updated = await bot.state.get_topic(10)
        assert updated is not None and updated.topic_closed is False
        assert updated.status == "idle"
        assert 10 in bot._watch_tasks
        assert any("resumed" in m["text"].lower() and m["message_thread_id"] == 10 for m in bot._app.bot.sent)
        dash = bot._app.bot.edits[-1]["text"]
        assert "Active tabs:</b> 1" in dash
        assert "Closed topics" not in dash
        assert "proj10 [SHELL]" in dash
    finally:
        await stop_bot_tasks(bot)


@pytest.mark.asyncio
async def test_native_topic_reopen_with_missing_tmux_marks_exited(tmp_path: Path):
    t10 = make_topic(10, status="running", topic_closed=True)
    bot = await make_bot(tmp_path, [t10], sessions=set())
    try:
        upd = make_update(make_tg_message(10, forum_topic_reopened=ForumTopicReopened()))
        await bot.on_forum_topic_reopened(upd, context=SimpleNamespace())
        await asyncio.wait_for(bot._dashboard_task, timeout=3)

        updated = await bot.state.get_topic(10)
        assert updated is not None and updated.topic_closed is False
        assert updated.status == "exited"
        assert 10 not in bot._watch_tasks
        assert any("no longer running" in m["text"].lower() for m in bot._app.bot.sent)
    finally:
        await stop_bot_tasks(bot)


@pytest.mark.asyncio
async def test_verified_delete_requires_evidence_and_ownership(tmp_path: Path):
    t10 = make_topic(10)
    t_tampered = make_topic(11, tmux_session="tgorch_10")  # cross-topic mismatch
    t_foreign = make_topic(12, tmux_session="user_personal")  # outside prefix
    bot = await make_bot(tmp_path, [t10, t_tampered, t_foreign], sessions={"tgorch_10", "user_personal"})
    try:
        # Unverified call must refuse.
        ok, _ = await bot.handle_topic_deleted_event(10, verified=False, source="guess")
        assert ok is False
        assert "tgorch_10" in bot.tmux.sessions
        assert await bot.state.get_topic(10) is not None

        # Invalid bindings must refuse even when verified=True.
        ok_t, _ = await bot.handle_topic_deleted_event(11, verified=True, source="test")
        assert ok_t is False
        assert "tgorch_10" in bot.tmux.sessions  # topic 10 protected!

        ok_f, _ = await bot.handle_topic_deleted_event(12, verified=True, source="test")
        assert ok_f is False
        assert "user_personal" in bot.tmux.sessions

        # Valid verified delete cleans up only topic 10.
        ok_v, _ = await bot.handle_topic_deleted_event(10, verified=True, source="test")
        assert ok_v is True
        assert await bot.state.get_topic(10) is None
        assert "tgorch_10" not in bot.tmux.sessions
        assert "user_personal" in bot.tmux.sessions
        assert bot.tmux.killed == ["tgorch_10"]
    finally:
        await stop_bot_tasks(bot)


@pytest.mark.asyncio
async def test_unknown_and_unregistered_and_unauthorized_events_ignored(tmp_path: Path):
    t10 = make_topic(10)
    bot = await make_bot(tmp_path, [t10], sessions={"tgorch_10"})
    try:
        # Unknown/general event.
        await bot.on_unknown_topic_event(
            make_update(make_tg_message(None, general_forum_topic_hidden=GeneralForumTopicHidden())),
            context=SimpleNamespace(),
        )
        # Missing message_thread_id.
        await bot.on_forum_topic_closed(
            make_update(make_tg_message(None, forum_topic_closed=ForumTopicClosed())),
            context=SimpleNamespace(),
        )
        # Topic not in state.json.
        await bot.on_forum_topic_closed(
            make_update(make_tg_message(999, forum_topic_closed=ForumTopicClosed())),
            context=SimpleNamespace(),
        )
        await bot.on_forum_topic_reopened(
            make_update(make_tg_message(999, forum_topic_reopened=ForumTopicReopened())),
            context=SimpleNamespace(),
        )
        # Created event must not auto-create tmux session.
        await bot.on_forum_topic_created(
            make_update(make_tg_message(888, forum_topic_created=ForumTopicCreated(name="manual", icon_color=0))),
            context=SimpleNamespace(),
        )
        # Unauthorized close event ignored.
        await bot.on_forum_topic_closed(
            make_update(make_tg_message(10, forum_topic_closed=ForumTopicClosed()), user_id=99999),
            context=SimpleNamespace(),
        )
        await bot.on_forum_topic_closed(
            make_update(make_tg_message(10, forum_topic_closed=ForumTopicClosed()), chat_id=-100999),
            context=SimpleNamespace(),
        )

        assert (await bot.state.get_topic(10)).topic_closed is False
        assert await bot.state.get_topic(888) is None
        assert bot.tmux.killed == []
        assert bot._app.bot.edits == []
        assert bot._dashboard_task is None
    finally:
        await stop_bot_tasks(bot)


@pytest.mark.asyncio
async def test_duplicate_close_and_reopen_events_are_deduplicated(tmp_path: Path):
    t10 = make_topic(10)
    bot = await make_bot(tmp_path, [t10], sessions={"tgorch_10"})
    try:
        close_upd = make_update(make_tg_message(10, forum_topic_closed=ForumTopicClosed()))
        await bot.on_forum_topic_closed(close_upd, context=SimpleNamespace())
        await asyncio.wait_for(bot._dashboard_task, timeout=3)
        edits_after_first_close = len(bot._app.bot.edits)

        # Duplicate close event must not trigger another dashboard refresh.
        await bot.on_forum_topic_closed(close_upd, context=SimpleNamespace())
        assert len(bot._app.bot.edits) == edits_after_first_close

        reopen_upd = make_update(make_tg_message(10, forum_topic_reopened=ForumTopicReopened()))
        await bot.on_forum_topic_reopened(reopen_upd, context=SimpleNamespace())
        await asyncio.sleep(1.1)
        await asyncio.wait_for(bot._dashboard_task, timeout=3)
        sent_after_first_reopen = len(bot._app.bot.sent)
        edits_after_first_reopen = len(bot._app.bot.edits)

        # Duplicate reopen event must not send another notice or edit dashboard.
        await bot.on_forum_topic_reopened(reopen_upd, context=SimpleNamespace())
        assert len(bot._app.bot.sent) == sent_after_first_reopen
        assert len(bot._app.bot.edits) == edits_after_first_reopen
    finally:
        await stop_bot_tasks(bot)


# ---------- Orphan detection and safe recovery ----------


def test_audit_orphans_categorizes_and_ignores_unrelated_sessions():
    tm = TmuxManager(session_prefix="tgorch")
    topics = [
        make_topic(10),  # healthy
        make_topic(11),  # missing tmux
        make_topic(12, topic_closed=True),  # closed, tmux preserved
        make_topic(13, topic_missing_suspected=True),  # suspected missing
        make_topic(14, tmux_session="external_app"),  # invalid binding
    ]
    owned = ["tgorch_10", "tgorch_12", "tgorch_13", "tgorch_99", "external_app", "tg-orchestrator"]
    report = audit_orphans(topics, owned, tm.owns_session, tm.make_session_name)

    assert report.orphan_tmux_sessions == ["tgorch_99"]
    assert [t.topic_id for t in report.missing_tmux_topics] == [11]
    assert [t.topic_id for t in report.closed_topics] == [12]
    assert [t.topic_id for t in report.suspected_missing_topics] == [13]
    assert [t.topic_id for t in report.invalid_bindings] == [14]

    rendered = format_orphan_report(report, prefix="tgorch")
    assert "tgorch_99" in rendered
    assert "tg-orchestrator" not in rendered
    assert "forum_topic_deleted" in rendered


@pytest.mark.asyncio
async def test_orphans_command_audit_and_safe_recovery(tmp_path: Path):
    t10 = make_topic(10)
    t12 = make_topic(12, topic_closed=True)
    bot = await make_bot(
        tmp_path,
        [t10, t12],
        sessions={"tgorch_10", "tgorch_12", "tgorch_99", "personal_work"},
    )
    try:
        # Read-only audit must not kill anything.
        audit_msg = FakeReplyMsg(thread_id=None, text="/orphans")
        await bot.orphans_cmd(make_update(audit_msg), context=SimpleNamespace(args=[]))
        assert "tgorch_99" in audit_msg.replies[0][0]
        assert bot.tmux.killed == []

        # Refuse killing non-owned session.
        refuse_foreign = FakeReplyMsg(thread_id=None)
        await bot.orphans_cmd(make_update(refuse_foreign), context=SimpleNamespace(args=["kill", "personal_work"]))
        assert "refused" in refuse_foreign.replies[0][0].lower()
        assert "personal_work" in bot.tmux.sessions

        # Refuse killing actively tracked session via kill subcommand.
        refuse_tracked = FakeReplyMsg(thread_id=None)
        await bot.orphans_cmd(make_update(refuse_tracked), context=SimpleNamespace(args=["kill", "tgorch_10"]))
        assert "refused" in refuse_tracked.replies[0][0].lower()
        assert "tgorch_10" in bot.tmux.sessions

        # Allow killing verified untracked orphan session.
        kill_ok = FakeReplyMsg(thread_id=None)
        await bot.orphans_cmd(make_update(kill_ok), context=SimpleNamespace(args=["kill", "tgorch_99"]))
        assert "tgorch_99" not in bot.tmux.sessions
        assert "tgorch_10" in bot.tmux.sessions
        assert "personal_work" in bot.tmux.sessions

        # Explicit close recovery removes closed topic 12 without affecting topic 10.
        close_ok = FakeReplyMsg(thread_id=None)
        await bot.orphans_cmd(make_update(close_ok), context=SimpleNamespace(args=["close", "12"]))
        assert await bot.state.get_topic(12) is None
        assert "tgorch_12" not in bot.tmux.sessions
        assert await bot.state.get_topic(10) is not None
        assert "tgorch_10" in bot.tmux.sessions
    finally:
        await stop_bot_tasks(bot)


# ---------- Passive missing-thread detection and dashboard guard ----------


@pytest.mark.asyncio
async def test_thread_not_found_flags_without_killing_and_recovers_on_message(tmp_path: Path):
    assert is_topic_thread_not_found_error(BadRequest("Message thread not found")) is True
    assert is_topic_thread_not_found_error(BadRequest("Timed out")) is False

    t10 = make_topic(10)
    bot = await make_bot(tmp_path, [t10], sessions={"tgorch_10"})
    bot._app.bot.send_error = BadRequest("Message thread not found")
    try:
        await bot._send_topic_message(10, "output 1")
        await bot._send_topic_message(10, "output 2")
        await asyncio.wait_for(bot._dashboard_task, timeout=3)

        flagged = await bot.state.get_topic(10)
        assert flagged is not None and flagged.topic_missing_suspected is True
        assert "tgorch_10" in bot.tmux.sessions  # NEVER auto-killed
        assert bot.tmux.killed == []
        dash = bot._app.bot.edits[-1]["text"]
        assert "Active tabs:</b> 0" in dash
        assert "Unverified/missing topics:</b> 1" in dash

        # Incoming real message in topic 10 clears suspected flag.
        bot._app.bot.send_error = None
        msg = FakeReplyMsg(thread_id=10, text="ls")
        await bot.handle_plain_text(make_update(msg), context=SimpleNamespace())
        recovered = await bot.state.get_topic(10)
        assert recovered is not None and recovered.topic_missing_suspected is False
        assert bot.tmux.sent == [("tgorch_10", "ls", True)]
    finally:
        await stop_bot_tasks(bot)


@pytest.mark.asyncio
async def test_dashboard_not_modified_does_not_recreate_or_pin():
    fb = FakeTelegramBot()
    fb.edit_error = BadRequest("Message is not modified")
    new_id = await publish_dashboard(fb, -100222, [], 6)
    assert new_id == 6
    assert fb.sent == []
    assert fb.pins == []


def test_dashboard_render_excludes_closed_and_suspected_topics():
    topics = [
        make_topic(1),
        make_topic(2, topic_closed=True),
        make_topic(3, topic_missing_suspected=True),
    ]
    text = render_dashboard(topics)
    assert "Active tabs:</b> 1" in text
    assert "Closed topics (paused):</b> 1" in text
    assert "Unverified/missing topics:</b> 1" in text
    assert "proj1 [SHELL]" in text
    assert "proj2 [SHELL]" not in text
    assert "proj3 [SHELL]" not in text
