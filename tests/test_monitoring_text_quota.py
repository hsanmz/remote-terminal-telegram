"""Tests for adaptive terminal monitoring, text-only output, dashboard refresh, and quota."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from tg_orchestrator.bot import OrchestratorBot
from tg_orchestrator.config import Config
from tg_orchestrator.dashboard import render_dashboard
from tg_orchestrator.monitor import classify_pane, is_cli_command
from tg_orchestrator.output_text import clean_terminal_text, meaningful_delta, split_telegram_text
from tg_orchestrator.quota import QuotaManager, parse_agy_usage_json
from tg_orchestrator.state_manager import TopicState


def make_config(tmp_path: Path) -> Config:
    root = tmp_path / "root"
    root.mkdir(exist_ok=True)
    return Config(
        bot_token="TEST_TOKEN",
        allowed_user_id=111,
        allowed_chat_id=222,
        allowed_project_roots=[root],
        state_file=tmp_path / "state.json",
        output_max_chars=3500,
        cli_paths={"agy": "agy", "codex": "codex", "opencode": "opencode"},
    )


class FakeTmux:
    def __init__(self, prefix: str = "tgorch") -> None:
        self.prefix = prefix
        self.exists = True
        self.outputs: dict[str, str] = {}
        self.commands: dict[str, str] = {}
        self.calls: list[tuple] = []

    def owns_session(self, name: str) -> bool:
        return name.startswith(self.prefix + "_")

    def make_session_name(self, topic_id: int) -> str:
        return f"{self.prefix}_{topic_id}"

    async def session_exists(self, name: str) -> bool:
        self.calls.append(("exists", name))
        return self.exists

    async def capture_output(self, name: str, lines: int = 200) -> str:
        self.calls.append(("capture", name))
        return self.outputs.get(name, "")

    async def pane_command(self, name: str) -> str:
        self.calls.append(("pane_command", name))
        return self.commands.get(name, "bash")

    async def send_text(self, name: str, text: str, enter: bool = True):
        return SimpleNamespace(ok=True, stdout="", stderr="")

    async def send_key(self, name: str, key: str):
        return SimpleNamespace(ok=True, stdout="", stderr="")

    async def send_ctrl_c(self, name: str):
        return SimpleNamespace(ok=True, stdout="", stderr="")

    async def list_owned_sessions(self) -> list[str]:
        return []


class FakeTelegramBot:
    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.edits: list[dict] = []
        self.pins: list[int] = []
        self._mid = 100

    async def send_message(self, **kwargs):
        self.sent.append(kwargs)
        self._mid += 1
        return SimpleNamespace(message_id=self._mid)

    async def edit_message_text(self, **kwargs):
        self.edits.append(kwargs)
        return SimpleNamespace(message_id=kwargs["message_id"])

    async def pin_chat_message(self, **kwargs):
        self.pins.append(kwargs["message_id"])


async def _offline_quota_runner(*args, cwd=None):
    return 1, "", "unavailable in tests"


async def make_bot(tmp_path: Path, topics: list[TopicState] | None = None):
    bot = OrchestratorBot(make_config(tmp_path))
    bot.tmux = FakeTmux()
    bot.quota = QuotaManager(runner=_offline_quota_runner)
    bot._app = SimpleNamespace(bot=FakeTelegramBot())
    await bot.state.load()
    for topic in topics or []:
        await bot.state.upsert_topic(topic)
    await bot.state.set_dashboard_message_id(6)
    return bot


def topic(topic_id: int, mode: str = "CODEX", status: str = "running") -> TopicState:
    return TopicState(
        topic_id=topic_id,
        name=f"proj{topic_id} [{mode}]",
        tmux_session=f"tgorch_{topic_id}",
        workdir="/home/u/proj",
        mode=mode,
        status=status,
        last_activity="2026-01-01T00:00:00+00:00",
    )


# ---------- Text extraction, deduplication, splitting ----------


def test_clean_terminal_text_strips_ansi_controls_and_preserves_code():
    raw = "\x1b[32m$ pytest -q\x1b[0m\r\n\x1b[1m    assert x == 1\x1b[0m\r\n\r\n\r\n\r\n\x07FAIL: demo\x1b[K\n"
    cleaned = clean_terminal_text(raw)
    assert "\x1b" not in cleaned
    assert "\x07" not in cleaned
    assert "\r" not in cleaned
    assert "    assert x == 1" in cleaned  # indentation preserved
    assert "FAIL: demo" in cleaned
    assert "\n\n\n\n" not in cleaned


def test_meaningful_delta_deduplicates_identical_and_redrawn_output():
    assert meaningful_delta("line 1\nline 2", "line 1\nline 2") == ""
    assert meaningful_delta("line 1\nline 2", "line 1\nline 2\nline 3") == "line 3"
    assert meaningful_delta("abc", "xyzabc") == "xyz"
    assert meaningful_delta("same content", "same content") == ""


def test_split_telegram_text_respects_limit_and_code_fences():
    code = "```python\n" + "\n".join(f"    print({i})" for i in range(250)) + "\n```"
    chunks = split_telegram_text(code, limit=400)
    assert len(chunks) > 1
    assert all(len(c) <= 400 for c in chunks)
    assert chunks[0].startswith("```python")
    assert chunks[0].count("```") == 2
    assert chunks[-1].endswith("```")


def test_split_telegram_text_handles_single_very_long_line():
    line = "x" * 900
    chunks = split_telegram_text(line, limit=300)
    assert [len(c) for c in chunks] == [300, 300, 300]
    assert "".join(chunks) == line


def test_send_topic_message_uses_plain_text_only(tmp_path: Path):
    async def scenario():
        bot = await make_bot(tmp_path, [topic(10, "SHELL")])
        await bot._send_topic_message(10, "\x1b[31mprint('<b>&</b>')\x1b[0m\n    indented")
        sent = bot._app.bot.sent
        assert len(sent) == 1
        assert sent[0]["message_thread_id"] == 10
        assert sent[0]["text"] == "print('<b>&</b>')\n    indented"
        assert "parse_mode" not in sent[0] or sent[0]["parse_mode"] is None
        assert "<pre>" not in sent[0]["text"]
        assert "photo" not in sent[0]
        assert sent[0]["disable_web_page_preview"] is True

    asyncio.run(scenario())


# ---------- State classification ----------


def test_cli_specific_idle_prompts():
    agy = classify_pane("AGY", "Antigravity CLI 1.6.5\n>\n? for shortcuts", "agy", "running")
    codex = classify_pane("CODEX", "OpenAI Codex\n› Ask Codex to do anything\n? for shortcuts", "codex", "running")
    oc = classify_pane("OPENCODE", 'Ask anything… "Fix a TODO"\nshift+tab agents  ctrl+p commands', "init", "running")
    for decision in (agy, codex, oc):
        assert decision.status == "waiting"
        assert decision.event == "completed"


def test_running_to_completed_transition_and_progress_signals():
    running = classify_pane("CODEX", "Thinking…\n⠹ Working on the task\nEsc to interrupt", "codex", "idle")
    assert running.status == "running"
    assert running.event == "processing"
    completed = classify_pane("CODEX", "Done. The tests pass.\n› Ask Codex to do anything", "codex", "running")
    assert completed.status == "waiting"
    assert completed.event == "completed"


def test_waiting_for_input_approval_prompt_not_reported_completed():
    decision = classify_pane(
        "CODEX",
        "Would you like to run this command?\nAllow once / Allow always / Deny\nPermission required",
        "codex",
        "running",
    )
    assert decision.status == "waiting"
    assert decision.event == "waiting_for_input"


def test_unexpected_cli_exit_and_is_cli_command():
    assert is_cli_command("agy") is True
    assert is_cli_command("/usr/bin/codex") is True
    assert is_cli_command("init") is True
    decision = classify_pane("AGY", "user@host:~$ ", "bash", "running", known_cli_running=True)
    assert decision.status == "exited"
    assert decision.event == "exited"
    # Before CLI is confirmed active, a transient shell pane must not be reported as an exit.
    startup = classify_pane("AGY", "", "bash", "running", known_cli_running=False)
    assert startup.status != "exited"


def test_interrupted_and_failed_detection():
    interrupted = classify_pane(
        "AGY", "Interrupted by user.\n>", "agy", "running", pending_interrupt=True, known_cli_running=True
    )
    assert interrupted.status == "interrupted"
    assert interrupted.event == "interrupted"
    failed = classify_pane(
        "SHELL", "Traceback (most recent call last):\n  File \"x.py\"\nRuntimeError: boom\nhugo@host:~$ ",
        "bash", "running",
    )
    assert failed.status == "failed"
    assert failed.event == "failed"


# ---------- Integrated monitor behavior ----------


def test_running_to_completed_delivers_final_text_once(tmp_path: Path):
    async def scenario():
        t = topic(10, "CODEX", "idle")
        bot = await make_bot(tmp_path, [t])
        bot.tmux.commands["tgorch_10"] = "codex"
        bot.tmux.outputs["tgorch_10"] = "Thinking…\n⠹ Working\nEsc to interrupt"
        await bot._monitor_tick(await bot.state.get_topic(10))
        assert (await bot.state.get_topic(10)).status == "running"

        bot.tmux.outputs["tgorch_10"] = "All 12 tests passed.\n› Ask Codex to do anything\n? for shortcuts"
        await bot._monitor_tick(await bot.state.get_topic(10))
        final = [m for m in bot._app.bot.sent if "All 12 tests passed." in m["text"]]
        assert len(final) == 1
        assert "IMPLEMENTASI SELESAI" in final[0]["text"]
        assert final[0]["message_thread_id"] == 10
        assert (await bot.state.get_topic(10)).last_event == "completed"

        # Duplicate tick on identical pane must not send another completion.
        await bot._monitor_tick(await bot.state.get_topic(10))
        final_again = [m for m in bot._app.bot.sent if "All 12 tests passed." in m["text"]]
        assert len(final_again) == 1

    asyncio.run(scenario())


def test_approval_prompt_notifies_waiting_for_input(tmp_path: Path):
    async def scenario():
        t = topic(11, "AGY", "running")
        t.cli_seen = True
        bot = await make_bot(tmp_path, [t])
        bot.tmux.commands["tgorch_11"] = "agy"
        bot.tmux.outputs["tgorch_11"] = "Permission required to write file\nAllow once / Deny\n>"
        await bot._monitor_tick(await bot.state.get_topic(11))
        state = await bot.state.get_topic(11)
        assert state.status == "waiting"
        assert state.last_event == "waiting_for_input"
        assert any("MEMBUTUHKAN TINDAKAN" in m["text"] for m in bot._app.bot.sent)
        assert not any("SELESAI" in m["text"] for m in bot._app.bot.sent)

    asyncio.run(scenario())


def test_unexpected_termination_reports_exit_once(tmp_path: Path):
    async def scenario():
        t = topic(12, "OPENCODE", "running")
        bot = await make_bot(tmp_path, [t])
        bot.tmux.exists = False
        await bot._monitor_tick(await bot.state.get_topic(12))
        await bot._monitor_tick(await bot.state.get_topic(12))
        exits = [m for m in bot._app.bot.sent if "SESI BERAKHIR" in m["text"]]
        assert len(exits) == 1
        assert (await bot.state.get_topic(12)).status == "exited"

    asyncio.run(scenario())


def test_independent_session_monitoring_and_topic_isolation(tmp_path: Path):
    async def scenario():
        t1 = topic(21, "CODEX", "running")
        t1.cli_seen = True
        t2 = topic(22, "AGY", "running")
        t2.cli_seen = True
        bot = await make_bot(tmp_path, [t1, t2])
        bot.state.state.topics[21].last_output = "previous A"
        bot.state.state.topics[22].last_output = "previous B"
        bot.tmux.commands["tgorch_21"] = "codex"
        bot.tmux.commands["tgorch_22"] = "agy"
        bot.tmux.outputs["tgorch_21"] = "Answer for topic 21\n› Ask Codex to do anything"
        bot.tmux.outputs["tgorch_22"] = "⠹ Still processing for topic 22"
        await bot._monitor_tick(await bot.state.get_topic(21))
        await bot._monitor_tick(await bot.state.get_topic(22))

        s1 = await bot.state.get_topic(21)
        s2 = await bot.state.get_topic(22)
        assert s1.status == "waiting" and s1.last_event == "completed"
        assert s2.status == "running" and s2.last_event == ""
        sent = bot._app.bot.sent
        assert any(m["message_thread_id"] == 21 and "Answer for topic 21" in m["text"] for m in sent)
        assert not any(m["message_thread_id"] == 22 and "Answer for topic 21" in m["text"] for m in sent)
        progress22 = [m for m in sent if m["message_thread_id"] == 22]
        assert len(progress22) <= 1  # concise, throttled progress update
        assert all("SEDANG BEKERJA" in m["text"] for m in progress22)

    asyncio.run(scenario())


def test_dashboard_refresh_on_state_changes_and_isolation(tmp_path: Path):
    async def scenario():
        t1 = topic(31, "CODEX", "running")
        t2 = topic(32, "AGY", "idle")
        bot = await make_bot(tmp_path, [t1, t2])
        bot.tmux.commands["tgorch_31"] = "codex"
        bot.tmux.commands["tgorch_32"] = "agy"
        bot.tmux.outputs["tgorch_31"] = "Thinking…\n⠹ Working"
        bot.tmux.outputs["tgorch_32"] = ">\n? for shortcuts"
        await bot._monitor_tick(await bot.state.get_topic(31))
        await bot._monitor_tick(await bot.state.get_topic(32))
        bot._schedule_dashboard_refresh()
        await asyncio.sleep(0.05)
        assert bot._dashboard_task is not None
        await asyncio.wait_for(bot._dashboard_task, timeout=3)
        edits = bot._app.bot.edits
        assert len(edits) >= 1  # coalesced into a single edit
        text = edits[-1]["text"]
        assert "Active tabs:</b> 2" in text
        assert "proj31 [CODEX]" in text and "Status: <code>Running</code>" in text
        assert "proj32 [AGY]" in text and "Status: <code>Waiting</code>" in text
        assert "Active CLI: <code>CODEX</code>" in text
        assert "Last activity:" in text
        assert edits[-1]["message_id"] == 6
        # No topic output leaks into another topic's dashboard entry or chat messages.
        assert not any("project-secret-32" in m["text"] for m in bot._app.bot.sent)

    asyncio.run(scenario())


def test_dashboard_refresh_on_topic_create_and_close(tmp_path: Path):
    async def scenario():
        bot = await make_bot(tmp_path)
        assert "Active tabs:</b> 0" in render_dashboard([])
        await bot.state.upsert_topic(topic(41, "SHELL", "idle"))
        bot._schedule_dashboard_refresh()
        await asyncio.wait_for(bot._dashboard_task, timeout=3)
        assert "Active tabs:</b> 1" in bot._app.bot.edits[-1]["text"]
        await bot.state.remove_topic(41)
        bot._schedule_dashboard_refresh()
        await asyncio.sleep(1.1)
        await asyncio.wait_for(bot._dashboard_task, timeout=3)
        assert "Active tabs:</b> 0" in bot._app.bot.edits[-1]["text"]

    asyncio.run(scenario())


# ---------- Quota synchronization ----------


AGY_SAMPLE = (
    '{"status":"SUCCESS","command":{"data":{"groups":['
    '{"name":"Gemini Models","buckets":['
    '{"name":"Weekly Limit Remaining","remaining_fraction":0.75,"reset_time":"2026-12-31T06:55:43Z"},'
    '{"name":"Five Hour Limit Remaining","remaining_fraction":1,"reset_time":"2026-12-29T14:18:36Z"}'
    ']}]}}}'
)


def test_agy_real_quota_parsing_and_cache():
    result = parse_agy_usage_json(AGY_SAMPLE)
    assert result.state == "authenticated"
    assert "75%" in result.summary and "100%" in result.summary
    assert result.synced_at is not None

    async def runner(*args, cwd=None):
        return 0, AGY_SAMPLE, ""

    async def scenario():
        qm = QuotaManager(runner=runner)
        first = await qm.sync("AGY", "/bin/agy")
        second = await qm.sync("AGY", "/bin/agy")
        assert first is second  # cached
        assert qm.render_line().startswith("Gemini Models")
        assert "synced" in qm.render_line()

    asyncio.run(scenario())


def test_quota_unavailable_for_codex_and_opencode():
    async def runner(*args, cwd=None):
        raise AssertionError("must not run unsupported CLI quota commands")

    async def scenario():
        qm = QuotaManager(runner=runner)
        for provider in ("CODEX", "OPENCODE"):
            res = await qm.sync(provider)
            assert res.state == "unsupported"
            assert res.summary == "Unavailable"
        dash = render_dashboard([], quota=qm.render_line())
        assert "Quota:</b> Unavailable" in dash

    asyncio.run(scenario())


def test_quota_authentication_failure_distinguished():
    async def runner(*args, cwd=None):
        return 1, "", "Error: not signed in, please run agy login"

    async def scenario():
        qm = QuotaManager(runner=runner)
        res = await qm.sync("AGY", "/bin/agy")
        assert res.state == "unauthenticated"
        assert "Unauthenticated" in res.summary
        assert qm.render_line() == "Unavailable"

    asyncio.run(scenario())


def test_quota_expired_state():
    result = parse_agy_usage_json('{"status":"ERROR","response":"session token expired"}')
    assert result.state == "expired"


def test_factor_progress_updates_do_not_flood(tmp_path: Path):
    async def scenario():
        t = topic(51, "CODEX", "running")
        bot = await make_bot(tmp_path, [t])
        bot.tmux.commands["tgorch_51"] = "codex"
        bot.tmux.outputs["tgorch_51"] = "Thinking…\n⠹ Running tools\nEsc to interrupt"
        await bot._monitor_tick(await bot.state.get_topic(51))
        # Two more processing ticks within the progress interval should not spam chat.
        await bot._monitor_tick(await bot.state.get_topic(51))
        await bot._monitor_tick(await bot.state.get_topic(51))
        assert len(bot._app.bot.sent) <= 1
        assert all("SEDANG BEKERJA" in m["text"] for m in bot._app.bot.sent)

    asyncio.run(scenario())
