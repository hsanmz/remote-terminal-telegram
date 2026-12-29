from pathlib import Path
from types import SimpleNamespace

import pytest

from tg_orchestrator.config import Config
from tg_orchestrator.bot import OrchestratorBot, diff_output
from tg_orchestrator.dashboard import render_dashboard
from tg_orchestrator.state_manager import TopicState


def make_config(tmp_path: Path) -> Config:
    root = tmp_path / "root"
    root.mkdir()
    return Config(
        bot_token="TEST_TOKEN",
        allowed_user_id=111,
        allowed_chat_id=222,
        allowed_project_roots=[root],
        state_file=tmp_path / "state.json",
        cli_paths={"opencode": "opencode", "codex": "codex", "agy": "agy"},
    )


def make_update(user_id: int, chat_id: int, thread_id=None, text="hi"):
    msg = SimpleNamespace(
        text=text,
        message_thread_id=thread_id,
        reply_text=_async_noop,
    )
    return SimpleNamespace(
        effective_user=SimpleNamespace(id=user_id),
        effective_chat=SimpleNamespace(id=chat_id),
        effective_message=msg,
    )


async def _async_noop(*args, **kwargs):
    return None


def test_user_authorization(tmp_path: Path):
    bot = OrchestratorBot(make_config(tmp_path))
    assert bot._is_authorized(make_update(111, 222)) is True
    assert bot._is_authorized(make_update(999, 222)) is False


def test_chat_authorization(tmp_path: Path):
    bot = OrchestratorBot(make_config(tmp_path))
    assert bot._is_authorized(make_update(111, 222)) is True
    assert bot._is_authorized(make_update(111, 333)) is False


def test_invalid_working_directory_rejected(tmp_path: Path):
    bot = OrchestratorBot(make_config(tmp_path))
    bad = bot._resolve_workdir("nope")
    assert not bad.exists()
    # also outside root
    outside = bot._resolve_workdir("/etc")
    assert bot.config.is_path_allowed(outside) is False


def test_dashboard_formatting():
    topics = [
        TopicState(
            topic_id=10,
            name="proj [SHELL]",
            tmux_session="tgorch_10",
            workdir="/home/u/proj",
            mode="SHELL",
            status="idle",
            last_activity="2026-01-01T00:00:00+00:00",
        )
    ]
    text = render_dashboard(topics, quota="Unavailable")
    assert "Telegram Terminal Orchestrator" in text
    assert "proj [SHELL]" in text
    assert "Topic ID: <code>10</code>" in text
    assert "Quota:" in text
    assert "Unavailable" in text


def test_diff_output():
    assert diff_output("", "hello") == "hello"
    assert diff_output("hello", "hello") == ""
    assert diff_output("hello", "hello world") == " world"
    assert diff_output("abc", "xyz") == "xyz"

def test_topic_to_session_mapping(tmp_path: Path):
    bot = OrchestratorBot(make_config(tmp_path))
    assert bot.tmux.make_session_name(12345) == "tgorch_12345"
    assert bot.tmux.make_session_name(0) == "tgorch_0"
