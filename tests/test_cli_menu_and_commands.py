"""Tests for scoped set_my_commands registration and /cli native command menu/forwarding."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from telegram import BotCommandScopeChat
from telegram.ext import CommandHandler

from tg_orchestrator.bot import BOT_MENU_COMMANDS, CLI_SLASH_COMMANDS, OrchestratorBot
from tg_orchestrator.config import Config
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

    def __init__(self, sessions: set[str] | None = None) -> None:
        self.sessions = set(sessions or {"tgorch_10"})
        self.sent: list[tuple[str, str, bool]] = []

    def is_available(self) -> bool:
        return True

    def owns_session(self, name: str) -> bool:
        return name.startswith("tgorch_")

    def make_session_name(self, tid: int) -> str:
        return f"tgorch_{tid}"

    async def session_exists(self, name: str) -> bool:
        return name in self.sessions

    async def list_owned_sessions(self) -> list[str]:
        return sorted(s for s in self.sessions if self.owns_session(s))

    async def send_text(self, session: str, text: str, enter: bool = True):
        self.sent.append((session, text, enter))
        return SimpleNamespace(ok=True, stdout="", stderr="")


class FakeMsg:
    def __init__(self, thread_id: int | None, text: str = "") -> None:
        self.message_thread_id = thread_id
        self.text = text
        self.chat = SimpleNamespace(id=-100222)
        self.replies: list[tuple[str, dict]] = []

    async def reply_text(self, text: str, **kwargs):
        self.replies.append((text, kwargs))


class FakeQuery:
    def __init__(self, data: str, thread_id: int | None = 10, user_id: int = 111, chat_id: int = -100222) -> None:
        self.data = data
        self.from_user = SimpleNamespace(id=user_id)
        self.message = SimpleNamespace(chat=SimpleNamespace(id=chat_id), message_thread_id=thread_id)
        self.answers: list[tuple[str | None, bool]] = []
        self.edits: list[tuple[str, dict]] = []

    async def answer(self, text: str | None = None, show_alert: bool = False):
        self.answers.append((text, show_alert))

    async def edit_message_text(self, text: str, **kwargs):
        self.edits.append((text, kwargs))


def make_update(msg, user_id: int = 111, chat_id: int = -100222):
    return SimpleNamespace(
        effective_user=SimpleNamespace(id=user_id),
        effective_chat=SimpleNamespace(id=chat_id),
        effective_message=msg,
    )


async def _cleanup(bot: OrchestratorBot) -> None:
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


@pytest.mark.asyncio
async def test_post_init_registers_scoped_bot_menu_commands(tmp_path: Path):
    bot = OrchestratorBot(make_config(tmp_path))
    bot.tmux = FakeTmux(set())
    registered: list[tuple] = []

    class FakeBotApi:
        async def set_my_commands(self, commands, scope=None):
            registered.append((list(commands), scope))

        async def send_message(self, **kw):
            return SimpleNamespace(message_id=1)

        async def pin_chat_message(self, **kw):
            return None

    fake_app = SimpleNamespace(bot=FakeBotApi())
    await bot.post_init(fake_app)
    try:
        assert len(registered) == 1
        cmds, scope = registered[0]
        names = [c.command for c in cmds]
        assert isinstance(scope, BotCommandScopeChat)
        assert scope.chat_id == -100222
        assert "cli" in names and "resume" in names and "models" in names and "esc" in names and "ctrl_c" in names
        assert "remote" not in names
        assert cmds == BOT_MENU_COMMANDS
    finally:
        await _cleanup(bot)


def test_cli_command_registered_once_and_callback_sizes_valid(tmp_path: Path):
    bot = OrchestratorBot(make_config(tmp_path))
    app = bot.build_application()
    names: list[str] = []
    for h in app.handlers.get(0, []):
        if isinstance(h, CommandHandler):
            names.extend(h.commands)
    assert names.count("cli") == 1
    assert len(names) == len(set(names))

    # All callback data strings must fit Telegram's 64-byte limit
    for mode, items in CLI_SLASH_COMMANDS.items():
        for cmd, _ in items:
            cb = f"cli|99999999|abcd1234|{cmd}"
            assert len(cb.encode("utf-8")) <= 64, f"Too long callback for {mode} {cmd}: {cb}"


@pytest.mark.asyncio
async def test_cli_cmd_forwarding_and_mode_specific_menus(tmp_path: Path):
    bot = OrchestratorBot(make_config(tmp_path))
    bot.tmux = FakeTmux({"tgorch_10", "tgorch_11", "tgorch_12", "tgorch_13"})
    await bot.state.load()
    for tid, mode in [(10, "AGY"), (11, "CODEX"), (12, "OPENCODE"), (13, "SHELL")]:
        await bot.state.upsert_topic(
            TopicState(topic_id=tid, name=f"p{tid} [{mode}]", tmux_session=f"tgorch_{tid}", workdir=str(tmp_path), mode=mode)
        )
    try:
        # /cli /help and /cli status forward colliding commands verbatim with leading /
        m1 = FakeMsg(10, "/cli /help")
        await bot.cli_cmd(make_update(m1), context=SimpleNamespace(args=["/help"]))
        assert bot.tmux.sent[-1] == ("tgorch_10", "/help", True)

        m2 = FakeMsg(11, "/cli status")
        await bot.cli_cmd(make_update(m2), context=SimpleNamespace(args=["status"]))
        assert bot.tmux.sent[-1] == ("tgorch_11", "/status", True)

        # /cli menu in AGY & CODEX shows real verified inline buttons
        m_agy = FakeMsg(10, "/cli")
        await bot.cli_cmd(make_update(m_agy), context=SimpleNamespace(args=[]))
        kb_agy = m_agy.replies[0][1]["reply_markup"]
        labels_agy = [b.text for row in kb_agy.inline_keyboard for b in row]
        assert any(l.startswith("/clear") for l in labels_agy)
        assert any(l.startswith("/context") for l in labels_agy)
        assert any(l.startswith("/diff") for l in labels_agy)
        assert "Batal" in labels_agy

        m_cx = FakeMsg(11, "/cli")
        await bot.cli_cmd(make_update(m_cx), context=SimpleNamespace(args=[]))
        kb_cx = m_cx.replies[0][1]["reply_markup"]
        labels_cx = [b.text for row in kb_cx.inline_keyboard for b in row]
        assert any(l.startswith("/status") for l in labels_cx)
        assert any(l.startswith("/permissions") for l in labels_cx)
        assert any(l.startswith("/usage") for l in labels_cx)

        # /cli in OPENCODE & SHELL honestly reports no fabricated list
        m_oc = FakeMsg(12, "/cli")
        await bot.cli_cmd(make_update(m_oc), context=SimpleNamespace(args=[]))
        assert "belum tersedia" in m_oc.replies[0][0].lower()
        assert "reply_markup" not in m_oc.replies[0][1]

        m_sh = FakeMsg(13, "/cli")
        await bot.cli_cmd(make_update(m_sh), context=SimpleNamespace(args=[]))
        assert "bukan cli ai" in m_sh.replies[0][0].lower()
    finally:
        await _cleanup(bot)


@pytest.mark.asyncio
async def test_cli_callback_auth_allowlist_double_tap_and_cancel(tmp_path: Path):
    bot = OrchestratorBot(make_config(tmp_path))
    bot.tmux = FakeTmux({"tgorch_10"})
    await bot.state.load()
    await bot.state.upsert_topic(
        TopicState(topic_id=10, name="p [AGY]", tmux_session="tgorch_10", workdir=str(tmp_path), mode="AGY")
    )
    try:
        m = FakeMsg(10, "/cli")
        await bot.cli_cmd(make_update(m), context=SimpleNamespace(args=[]))
        nonce = (await bot.state.get_topic(10)).ui_nonce

        # Wrong user rejected
        q_auth = FakeQuery(f"cli|10|{nonce}|/diff", user_id=999)
        await bot.cli_callback_handler(SimpleNamespace(callback_query=q_auth), context=SimpleNamespace())
        assert q_auth.answers == [("Unauthorized", True)]

        # Wrong topic rejected
        q_topic = FakeQuery(f"cli|10|{nonce}|/diff", thread_id=99)
        await bot.cli_callback_handler(SimpleNamespace(callback_query=q_topic), context=SimpleNamespace())
        assert q_topic.answers == [("Wrong topic", True)]

        # Forged command not in allowlist rejected
        q_bad = FakeQuery(f"cli|10|{nonce}|rm -rf /")
        await bot.cli_callback_handler(SimpleNamespace(callback_query=q_bad), context=SimpleNamespace())
        assert q_bad.answers == [("Command tidak valid untuk mode ini", True)]
        assert bot.tmux.sent == []

        # Valid tap sends once and clears nonce so double-tap fails
        q_ok = FakeQuery(f"cli|10|{nonce}|/diff")
        q_dup = FakeQuery(f"cli|10|{nonce}|/diff")
        await asyncio.gather(
            bot.cli_callback_handler(SimpleNamespace(callback_query=q_ok), context=SimpleNamespace()),
            bot.cli_callback_handler(SimpleNamespace(callback_query=q_dup), context=SimpleNamespace()),
        )
        assert bot.tmux.sent == [("tgorch_10", "/diff", True)]
        assert any(a[1] is True for a in q_ok.answers + q_dup.answers)

        # Cancel clears nonce
        m2 = FakeMsg(10, "/cli")
        await bot.cli_cmd(make_update(m2), context=SimpleNamespace(args=[]))
        n2 = (await bot.state.get_topic(10)).ui_nonce
        q_cancel = FakeQuery(f"cli|10|{n2}|__cancel__")
        await bot.cli_callback_handler(SimpleNamespace(callback_query=q_cancel), context=SimpleNamespace())
        assert (await bot.state.get_topic(10)).ui_nonce == ""
        assert q_cancel.edits[0][0] == "Dibatalkan."
    finally:
        await _cleanup(bot)


REAL_AGY_USAGE_MODAL = """\
      ▄▀▀▄        Antigravity CLI 1.6.5
  Folder test (my-project/test) sudah dihapus.

────────────────────────────────────────────────────────────────────────────────
>
────────────────────────────────────────────────────────────────────────────────
└ Models & Quota

  Account: user@example.com

GEMINI MODELS
  Models within this group: Gemini Helium, Gemini Hydrogen

  Weekly Limit Remaining
    [███████████████████████████████████████████████░░░] 93.69%
    Refreshes in 1d 19h 4m

  Five Hour Limit Remaining
    [██████████████████████████████████████░░░░░░░░░░░░] 76.80%
    Refreshes in 2h 55m

  (1–11 of 23 lines)

  ↑/↓ Scroll · pgup/pgdown Page · ctrl+end Bottom · ctrl+home Top · esc Close
                                                     auto · Gemini Helium · high"""


def test_real_agy_usage_modal_panel_extracted_cleanly():
    from tg_orchestrator.cli_output_parser import parse_agy_output
    from tg_orchestrator.output_formatter import format_report
    from tg_orchestrator.output_processor import OutputProcessor
    from tg_orchestrator.terminal_observer import TerminalSnapshot

    turn = parse_agy_output(REAL_AGY_USAGE_MODAL, "agy", previous_status="waiting")
    assert turn.state == "completed"
    assert turn.note == "modal_panel"
    assert "Models & Quota" in turn.assistant_final
    assert "93.69%" in turn.assistant_final
    assert "76.80%" in turn.assistant_final
    assert "esc Close" not in turn.assistant_final
    assert "───" not in turn.assistant_final

    proc = OutputProcessor()
    proc.expect_command(94, "/context")
    snap = TerminalSnapshot(
        topic_id=94,
        mode="AGY",
        tmux_session="tgorch_94",
        pane_command="agy",
        pane_path="/home/u",
        raw_text=REAL_AGY_USAGE_MODAL,
        clean_text=REAL_AGY_USAGE_MODAL,
        snapshot_hash="h1",
        stable_count=1,
    )
    _, report = proc.process(snap, previous_status="waiting", now=1.0)
    assert report is not None and report.modal_hint is True
    formatted = format_report(report)
    assert formatted.startswith("<b>📋 Agy · <code>/context</code></b>")
    assert "93.69%" in formatted
    assert "███" not in formatted
    assert "Account:" not in formatted
    assert "1–11 of 23" not in formatted
    assert "Tutup panel: /esc" in formatted

    # Modal panel staying open with ticking countdown must NOT loop/re-emit!
    ticking = REAL_AGY_USAGE_MODAL.replace("1d 19h 4m", "1d 19h 3m").replace("2h 55m", "2h 54m")
    snap2 = TerminalSnapshot(
        topic_id=94,
        mode="AGY",
        tmux_session="tgorch_94",
        pane_command="agy",
        pane_path="/home/u",
        raw_text=ticking,
        clean_text=ticking,
        snapshot_hash="h2",
        stable_count=1,
    )
    _, repeat_report = proc.process(snap2, previous_status="waiting", now=61.0)
    assert repeat_report is None


@pytest.mark.asyncio
async def test_key_command_gives_feedback_and_delivery_backoff_stops_retry_storm(tmp_path: Path):
    from tg_orchestrator.output_processor import OutputProcessor
    from tg_orchestrator.terminal_observer import TerminalSnapshot

    bot = OrchestratorBot(make_config(tmp_path))
    bot.tmux = FakeTmux({"tgorch_10"})
    bot.tmux.send_key = lambda s, k: asyncio.sleep(0, result=SimpleNamespace(ok=True, stdout="", stderr=""))
    await bot.state.load()
    await bot.state.upsert_topic(
        TopicState(topic_id=10, name="p [AGY]", tmux_session="tgorch_10", workdir=str(tmp_path), mode="AGY")
    )
    try:
        # /esc in General gives clear instruction instead of silent ignore
        m_gen = FakeMsg(None, "/esc")
        await bot.remote.key_command(make_update(m_gen), action="esc")
        assert "di dalam tab" in m_gen.replies[0][0].lower()

        # /esc inside valid topic confirms action immediately (including PTB partial(update, context) signature!)
        from functools import partial
        m_tab = FakeMsg(10, "/esc")
        await partial(bot.remote.key_command, action="esc")(make_update(m_tab), SimpleNamespace())
        assert "Escape" in m_tab.replies[0][0]

        # Delivery failure backoff abandons after max_retries=2
        proc = OutputProcessor()
        snap = TerminalSnapshot(10, "AGY", "tgorch_10", "agy", str(tmp_path), "> hi\n  OK\n>\n? for shortcuts", "> hi\n  OK\n>\n? for shortcuts", "h1", 1)
        _, r1 = proc.process(snap, previous_status="running", now=1.0)
        assert r1 is not None
        proc.record_delivery_failure(10, r1.fingerprint, now=1.0, max_retries=2)
        _, r_wait = proc.process(snap, previous_status="waiting", now=5.0)
        assert r_wait is None  # inside backoff window
        proc.record_delivery_failure(10, r1.fingerprint, now=20.0, max_retries=2)
        _, r_abandoned = proc.process(snap, previous_status="waiting", now=999.0)
        assert r_abandoned is None  # abandoned permanently for this fingerprint
    finally:
        await _cleanup(bot)


@pytest.mark.asyncio
async def test_agy_usage_command_and_button_use_official_json_without_tmux_modal(tmp_path: Path):
    from tg_orchestrator.quota import QuotaManager

    sample_json = (
        '{"status":"SUCCESS","command":{"data":{"groups":['
        '{"name":"GEMINI MODELS","buckets":['
        '{"name":"Weekly Limit Remaining","remaining_fraction":0.9369,"reset_time":"2026-12-31T10:00:00Z"},'
        '{"name":"Five Hour Limit Remaining","remaining_fraction":0.768,"reset_time":"2026-12-29T15:00:00Z"}'
        ']}]}}}'
    )

    async def fake_runner(*args, cwd=None):
        return 0, sample_json, ""

    bot = OrchestratorBot(make_config(tmp_path))
    bot.tmux = FakeTmux({"tgorch_10"})
    bot.quota = QuotaManager(runner=fake_runner)
    bot._resolve_cli_bin = lambda m: "/bin/agy"
    await bot.state.load()
    await bot.state.upsert_topic(
        TopicState(topic_id=10, name="p [AGY]", tmux_session="tgorch_10", workdir=str(tmp_path), mode="AGY")
    )
    try:
        # Direct /usage and /usage@botname in AGY reply with clean JSON quota, do NOT open tmux modal
        m_direct = FakeMsg(10, "/usage")
        await bot.unknown_command(make_update(m_direct), context=SimpleNamespace())
        assert "📊 Kuota AGY" in m_direct.replies[0][0]
        assert "94%" in m_direct.replies[0][0] and "77%" in m_direct.replies[0][0]
        assert bot.tmux.sent == []

        m_mention = FakeMsg(10, "/usage@example_terminal_bot")
        await bot.unknown_command(make_update(m_mention), context=SimpleNamespace())
        assert "📊 Kuota AGY" in m_mention.replies[0][0]
        assert bot.tmux.sent == []

        # Unknown /diff@botname strips @botname before forwarding into tmux
        m_diff = FakeMsg(10, "/diff@example_terminal_bot")
        await bot.unknown_command(make_update(m_diff), context=SimpleNamespace())
        assert bot.tmux.sent[-1] == ("tgorch_10", "/diff", True)
        bot.tmux.sent.clear()

        # Tapping /usage button in /cli also replies with real JSON quota directly
        m_menu = FakeMsg(10, "/cli")
        await bot.cli_cmd(make_update(m_menu), context=SimpleNamespace(args=[]))
        nonce = (await bot.state.get_topic(10)).ui_nonce
        q_usage = FakeQuery(f"cli|10|{nonce}|/usage")
        await bot.cli_callback_handler(SimpleNamespace(callback_query=q_usage), context=SimpleNamespace())
        assert "📊 Kuota AGY" in q_usage.edits[0][0]
        assert bot.tmux.sent == []
    finally:
        await _cleanup(bot)
