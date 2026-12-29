import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from tg_orchestrator.config import Config
from tg_orchestrator.bot import OrchestratorBot
from tg_orchestrator.state_manager import TopicState, utc_now


def make_config(tmp_path: Path) -> Config:
    root = tmp_path / "root"
    root.mkdir(exist_ok=True)
    return Config(
        bot_token="TEST_TOKEN",
        allowed_user_id=111,
        allowed_chat_id=222,
        allowed_project_roots=[root],
        state_file=tmp_path / "state.json",
        cli_paths={"opencode": "opencode", "codex": "codex", "agy": "agy"},
    )


class FakeTmux:
    def __init__(self, exists=True):
        self.exists = exists
        self.sent = []
        self.ctrl_c = []
        self.killed = []
        self.created = []
        self.prefix = "tgorch"

    def is_available(self):
        return True

    def owns_session(self, name):
        return name.startswith(self.prefix + "_")

    def make_session_name(self, topic_id):
        return f"{self.prefix}_{topic_id}"

    async def session_exists(self, name):
        return self.exists

    async def send_text(self, session, text, enter=True):
        self.sent.append((session, text, enter))
        return SimpleNamespace(ok=True, stderr="", stdout="")

    async def send_ctrl_c(self, session):
        self.ctrl_c.append(session)
        return SimpleNamespace(ok=True, stderr="", stdout="")

    async def kill_session(self, session):
        self.killed.append(session)
        return SimpleNamespace(ok=True, stderr="", stdout="")

    async def capture_output(self, session, lines=200):
        return ""

    async def list_owned_sessions(self):
        return []


class FakeMsg:
    def __init__(self, text, thread_id):
        self.text = text
        self.message_thread_id = thread_id
        self.replies = []

    async def reply_text(self, text, **kwargs):
        self.replies.append(text)


def make_update(user_id=111, chat_id=222, thread_id=10, text="hello"):
    msg = FakeMsg(text, thread_id)
    return SimpleNamespace(
        effective_user=SimpleNamespace(id=user_id),
        effective_chat=SimpleNamespace(id=chat_id),
        effective_message=msg,
    )


@pytest.mark.asyncio
async def test_command_routing_and_forwarding(tmp_path: Path):
    bot = OrchestratorBot(make_config(tmp_path))
    bot.tmux = FakeTmux(exists=True)
    await bot.state.load()
    await bot.state.upsert_topic(
        TopicState(topic_id=10, name="p [SHELL]", tmux_session="tgorch_10", workdir=str(tmp_path / "root"))
    )

    # Unknown slash command should be forwarded.
    upd = make_update(text="/resume", thread_id=10)
    await bot.unknown_command(upd, context=SimpleNamespace())
    assert bot.tmux.sent == [("tgorch_10", "/resume", True)]

    # Plain text forwarded.
    upd2 = make_update(text="ls -la", thread_id=10)
    await bot.handle_plain_text(upd2, context=SimpleNamespace())
    assert bot.tmux.sent[-1] == ("tgorch_10", "ls -la", True)


@pytest.mark.asyncio
async def test_ctrl_c_isolated_to_topic(tmp_path: Path):
    bot = OrchestratorBot(make_config(tmp_path))
    bot.tmux = FakeTmux(exists=True)
    await bot.state.load()
    await bot.state.upsert_topic(
        TopicState(topic_id=10, name="p [SHELL]", tmux_session="tgorch_10", workdir=str(tmp_path / "root"))
    )
    await bot.state.upsert_topic(
        TopicState(topic_id=11, name="q [SHELL]", tmux_session="tgorch_11", workdir=str(tmp_path / "root"))
    )

    upd = make_update(thread_id=10, text="/ctrl_c")
    await bot.ctrl_c_cmd(upd, context=SimpleNamespace())
    assert bot.tmux.ctrl_c == ["tgorch_10"]
    for task in list(bot._capture_tasks):
        task.cancel()
    if bot._capture_tasks:
        await asyncio.gather(*bot._capture_tasks, return_exceptions=True)


@pytest.mark.asyncio
async def test_missing_cli_executable(tmp_path: Path, monkeypatch):
    bot = OrchestratorBot(make_config(tmp_path))
    bot.tmux = FakeTmux(exists=True)
    bot.topic_manager = SimpleNamespace(rename_topic=_rename_topic)
    await bot.state.load()
    await bot.state.upsert_topic(
        TopicState(topic_id=10, name="p [SHELL]", tmux_session="tgorch_10", workdir=str(tmp_path / "root"))
    )

    monkeypatch.setattr("tg_orchestrator.bot.shutil.which", lambda x: None)
    upd = make_update(thread_id=10, text="/codex")
    await bot.codex_cmd(upd, context=SimpleNamespace(args=[]))
    # Should not have sent command.
    assert bot.tmux.sent == []
    assert any("not found" in r.lower() for r in upd.effective_message.replies)


async def _rename_topic(topic_id, base_name, mode):
    return f"{base_name} [{mode}]"


@pytest.mark.asyncio
async def test_recovery_after_restart_marks_missing_session_exited(tmp_path: Path):
    bot = OrchestratorBot(make_config(tmp_path))
    bot.tmux = FakeTmux(exists=False)
    await bot.state.load()
    await bot.state.upsert_topic(
        TopicState(topic_id=10, name="p [SHELL]", tmux_session="tgorch_10", workdir=str(tmp_path / "root"), status="idle")
    )

    # Simulate restart: new bot instance loading same state.
    bot2 = OrchestratorBot(make_config(tmp_path))
    bot2.tmux = FakeTmux(exists=False)
    await bot2.reconcile_on_startup()
    topic = await bot2.state.get_topic(10)
    assert topic is not None
    assert topic.status == "exited"
    for task in list(bot2._watch_tasks.values()):
        task.cancel()
    await asyncio.gather(*bot2._watch_tasks.values(), return_exceptions=True)
