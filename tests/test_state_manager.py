import json
from pathlib import Path

import pytest

from tg_orchestrator.state_manager import StateManager, TopicState


@pytest.mark.asyncio
async def test_state_persistence_round_trip(tmp_path: Path):
    state_file = tmp_path / "state.json"
    mgr = StateManager(state_file)
    await mgr.load()
    topic = TopicState(
        topic_id=123,
        name="proj [SHELL]",
        tmux_session="tgorch_123",
        workdir="/home/user/proj",
        mode="SHELL",
        status="idle",
    )
    await mgr.upsert_topic(topic)
    await mgr.set_dashboard_message_id(999)

    mgr2 = StateManager(state_file)
    loaded = await mgr2.load()
    assert loaded.dashboard_message_id == 999
    assert 123 in loaded.topics
    assert loaded.topics[123].tmux_session == "tgorch_123"
    assert loaded.topics[123].workdir == "/home/user/proj"


@pytest.mark.asyncio
async def test_atomic_write_leaves_valid_json(tmp_path: Path):
    state_file = tmp_path / "state.json"
    mgr = StateManager(state_file)
    await mgr.load()
    await mgr.upsert_topic(
        TopicState(topic_id=1, name="a [SHELL]", tmux_session="tgorch_1", workdir="/tmp/a")
    )
    data = json.loads(state_file.read_text(encoding="utf-8"))
    assert "topics" in data
    assert "1" in data["topics"]


@pytest.mark.asyncio
async def test_remove_topic(tmp_path: Path):
    state_file = tmp_path / "state.json"
    mgr = StateManager(state_file)
    await mgr.load()
    await mgr.upsert_topic(
        TopicState(topic_id=5, name="x [SHELL]", tmux_session="tgorch_5", workdir="/tmp/x")
    )
    removed = await mgr.remove_topic(5)
    assert removed is not None
    assert await mgr.get_topic(5) is None
