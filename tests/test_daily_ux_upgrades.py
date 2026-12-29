"""Tests for auto-deleting running bubble, Allow/Deny approval buttons, /cd, and /git."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from tg_orchestrator.bot import BOT_MENU_COMMANDS, OrchestratorBot
from tg_orchestrator.config import Config
from tg_orchestrator.output_processor import ProcessedReport
from tg_orchestrator.state_manager import TopicState


def make_config(tmp_path: Path) -> Config:
    root = tmp_path / "root"
    root.mkdir(exist_ok=True)
    return Config(
        bot_token="TEST_TOKEN",
        allowed_user_id=111,
        allowed_chat_id=-100222,
        allowed_project_roots=[root],
        state_file=tmp_path / "state.json",
    )


class FakeTmux:
    session_prefix = "tgorch"

    def __init__(self, sessions: set[str], pane_dir: str = "") -> None:
        self.sessions = set(sessions)
        self.pane_dir = pane_dir
        self.sent: list[tuple[str, str, bool]] = []
        self.keys: list[tuple[str, str]] = []

    def owns_session(self, name: str) -> bool:
        return name.startswith("tgorch_")

    def make_session_name(self, tid: int) -> str:
        return f"tgorch_{tid}"

    async def session_exists(self, name: str) -> bool:
        return name in self.sessions

    async def pane_path(self, name: str) -> str:
        return self.pane_dir

    async def send_text(self, name: str, text: str, enter: bool = True):
        self.sent.append((name, text, enter))
        return SimpleNamespace(ok=True, stdout="", stderr="")

    async def send_key(self, name: str, key: str):
        self.keys.append((name, key))
        return SimpleNamespace(ok=True, stdout="", stderr="")


class FakeTg:
    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.deleted: list[int] = []
        self._mid = 10

    async def send_message(self, **kw):
        self.sent.append(kw)
        self._mid += 1
        return SimpleNamespace(message_id=self._mid)

    async def edit_message_text(self, **kw):
        return SimpleNamespace(message_id=kw["message_id"])

    async def delete_message(self, **kw):
        self.deleted.append(kw["message_id"])


class FakeMsg:
    def __init__(self, thread_id: int | None, text: str = "") -> None:
        self.message_thread_id = thread_id
        self.text = text
        self.chat = SimpleNamespace(id=-100222)
        self.replies: list[tuple[str, dict]] = []

    async def reply_text(self, text: str, **kw):
        self.replies.append((text, kw))


class FakeQuery:
    def __init__(self, data: str, text: str = "Allow once?", thread_id: int = 10, user_id: int = 111) -> None:
        self.data = data
        self.from_user = SimpleNamespace(id=user_id)
        self.message = SimpleNamespace(chat=SimpleNamespace(id=-100222), message_thread_id=thread_id, text=text)
        self.answers: list[tuple[str | None, bool]] = []
        self.edits: list[str] = []

    async def answer(self, text: str | None = None, show_alert: bool = False):
        self.answers.append((text, show_alert))

    async def edit_message_text(self, text: str, **kw):
        self.edits.append(text)


def make_update(msg):
    return SimpleNamespace(
        effective_user=SimpleNamespace(id=111),
        effective_chat=SimpleNamespace(id=-100222),
        effective_message=msg,
    )


async def _cleanup(bot: OrchestratorBot) -> None:
    if bot._dashboard_task and not bot._dashboard_task.done():
        bot._dashboard_task.cancel()
        try:
            await bot._dashboard_task
        except asyncio.CancelledError:
            pass
    for task in list(bot._capture_tasks):
        task.cancel()
    if bot._capture_tasks:
        await asyncio.gather(*bot._capture_tasks, return_exceptions=True)


@pytest.mark.asyncio
async def test_running_status_bubble_deleted_on_final_delivery(tmp_path: Path):
    cfg = make_config(tmp_path)
    bot = OrchestratorBot(cfg)
    tg = FakeTg()
    bot._app = SimpleNamespace(bot=tg)
    await bot.state.load()
    t = TopicState(topic_id=10, name="p [AGY]", tmux_session="tgorch_10", workdir=str(cfg.allowed_project_roots[0]), mode="AGY")
    await bot.state.upsert_topic(t)

    # Create transient running bubble
    await bot._deliver_report(t, ProcessedReport(kind="running", cli="AGY", fingerprint="r1"))
    mid = bot.processor.buffer_for(10).status_message_id
    assert mid is not None

    # Deliver completed report -> old running bubble deleted!
    ok = await bot._deliver_report(t, ProcessedReport(kind="success", cli="AGY", final_response="Done", fingerprint="s1"))
    assert ok is True
    assert tg.deleted == [mid]
    assert bot.processor.buffer_for(10).status_message_id is None


@pytest.mark.asyncio
async def test_approval_buttons_sent_and_validated_for_tui_and_yn(tmp_path: Path):
    cfg = make_config(tmp_path)
    bot = OrchestratorBot(cfg)
    bot.tmux = FakeTmux({"tgorch_10"}, pane_dir=str(cfg.allowed_project_roots[0]))
    tg = FakeTg()
    bot._app = SimpleNamespace(bot=tg)
    await bot.state.load()
    t = TopicState(topic_id=10, name="p [CODEX]", tmux_session="tgorch_10", workdir=str(cfg.allowed_project_roots[0]), mode="CODEX")
    await bot.state.upsert_topic(t)

    # Delivering waiting report attaches Allow/Deny/Esc buttons
    ok = await bot._deliver_report(
        t,
        ProcessedReport(kind="waiting", cli="CODEX", approval_prompt="Allow once?", fingerprint="w1"),
    )
    assert ok is True
    kb = tg.sent[-1]["reply_markup"]
    labels = [b.text for row in kb.inline_keyboard for b in row]
    assert labels == ["✅ Allow", "❌ Deny", "Esc"]

    nonce = (await bot.state.get_topic(10)).ui_nonce
    # Reject wrong user
    q_bad = FakeQuery(f"appr|10|{nonce}|allow", user_id=999)
    await bot.approval_callback_handler(SimpleNamespace(callback_query=q_bad), context=SimpleNamespace())
    assert q_bad.answers == [("Unauthorized", True)]
    assert bot.tmux.keys == []

    # Allow on TUI prompt sends Enter once; double-tap rejected
    q1 = FakeQuery(f"appr|10|{nonce}|allow", text="Allow once?")
    q2 = FakeQuery(f"appr|10|{nonce}|allow", text="Allow once?")
    await asyncio.gather(
        bot.approval_callback_handler(SimpleNamespace(callback_query=q1), context=SimpleNamespace()),
        bot.approval_callback_handler(SimpleNamespace(callback_query=q2), context=SimpleNamespace()),
    )
    assert bot.tmux.keys == [("tgorch_10", "Enter")]
    assert any(a[1] is True for a in q1.answers + q2.answers)

    # Deny on [y/n] prompt sends "n" + Enter
    t.ui_nonce = "yn1234"
    await bot.state.upsert_topic(t)
    q_yn = FakeQuery("appr|10|yn1234|deny", text="Continue? [y/n]")
    await bot.approval_callback_handler(SimpleNamespace(callback_query=q_yn), context=SimpleNamespace())
    assert bot.tmux.sent == [("tgorch_10", "n", True)]


@pytest.mark.asyncio
async def test_cd_and_git_commands_and_menu_registration(tmp_path: Path):
    cfg = make_config(tmp_path)
    root = cfg.allowed_project_roots[0]
    sub = root / "app"
    sub.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()

    bot = OrchestratorBot(cfg)
    bot.tmux = FakeTmux({"tgorch_10", "tgorch_11"}, pane_dir=str(root))
    await bot.state.load()
    await bot.state.upsert_topic(TopicState(topic_id=10, name="p [SHELL]", tmux_session="tgorch_10", workdir=str(root), mode="SHELL"))
    await bot.state.upsert_topic(TopicState(topic_id=11, name="p [AGY]", tmux_session="tgorch_11", workdir=str(root), mode="AGY"))

    try:
        # Menu includes cd and git
        names = [c.command for c in BOT_MENU_COMMANDS]
        assert "cd" in names and "git" in names

        # /cd relative works in SHELL and syncs state
        m_cd = FakeMsg(10, "/cd app")
        await bot.cd_cmd(make_update(m_cd), context=SimpleNamespace(args=["app"]))
        assert (await bot.state.get_topic(10)).workdir == str(sub.resolve())
        assert "cd " in bot.tmux.sent[-1][1]

        # /cd outside allowed roots refused
        m_out = FakeMsg(10, "/cd")
        await bot.cd_cmd(make_update(m_out), context=SimpleNamespace(args=[str(outside)]))
        assert "di luar allowed roots" in m_out.replies[0][0].lower()

        # /cd refused in active CLI mode
        m_cli = FakeMsg(11, "/cd app")
        await bot.cd_cmd(make_update(m_cli), context=SimpleNamespace(args=["app"]))
        assert "mode cli" in m_cli.replies[0][0].lower()

        # /git reports clean status or non-repo cleanly without shell injection
        async def fake_git(wd, *args, timeout=8.0):
            if args[0] == "status":
                return 0, "## main...origin/main\n M README.md\n", ""
            return 0, " README.md | 4 ++--\n 1 file changed", ""

        bot._run_readonly_git = fake_git
        m_git = FakeMsg(10, "/git")
        await bot.git_cmd(make_update(m_git), context=SimpleNamespace(args=[]))
        assert "📌 Git" in m_git.replies[0][0]
        assert "README.md" in m_git.replies[0][0]
    finally:
        await _cleanup(bot)
