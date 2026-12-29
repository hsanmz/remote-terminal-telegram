"""Final integration hardening tests for cli_providers, remote_keyboard,
remote_control, handler registration, security, and native topic lifecycle."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest
from telegram import ForumTopicClosed, ForumTopicReopened
from telegram.ext import CommandHandler

from tg_orchestrator import cli_providers
from tg_orchestrator.bot import OrchestratorBot, TokenRedactingFilter
from tg_orchestrator.cli_providers import (
    _exec,
    _parse_agy_conversations,
    current_codex_session_id,
    list_codex_conversations,
    list_models,
    list_opencode_conversations,
    resume_command,
)
from tg_orchestrator.config import Config
from tg_orchestrator.quota import QuotaManager
from tg_orchestrator.remote_keyboard import (
    KEY_MAP,
    build_confirm_keyboard,
    build_picker_keyboard,
    build_remote_keyboard,
    encode_callback,
    parse_callback,
    remote_header,
)
from tg_orchestrator.state_manager import TopicState
from tg_orchestrator.tmux_manager import TmuxManager


def make_config(tmp_path: Path) -> Config:
    root = tmp_path / "root"
    root.mkdir(exist_ok=True)
    return Config(
        bot_token="123456789:SECRET_TEST_TOKEN_VALUE",
        allowed_user_id=111,
        allowed_chat_id=-100222,
        allowed_project_roots=[root],
        state_file=tmp_path / "state.json",
        cli_paths={"agy": "/bin/agy", "codex": "/bin/codex", "opencode": "/bin/opencode"},
    )


class FakeTmux:
    def __init__(self, prefix: str = "tgorch") -> None:
        self.session_prefix = prefix
        self.sessions: set[str] = set()
        self.pane_cmds: dict[str, str] = {}
        self.keys: list[tuple[str, str]] = []
        self.sent: list[tuple[str, str, bool]] = []
        self.respawns: list[tuple[str, str]] = []
        self.killed: list[str] = []
        self.exists_delay: float = 0.0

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
        if self.exists_delay > 0:
            await asyncio.sleep(self.exists_delay)
        return name in self.sessions

    async def pane_command(self, name: str) -> str:
        return self.pane_cmds.get(name, "bash")

    async def send_key(self, name: str, key: str):
        self.keys.append((name, key))
        return SimpleNamespace(ok=True, returncode=0, stdout="", stderr="")

    async def send_ctrl_c(self, name: str):
        self.keys.append((name, "C-c"))
        return SimpleNamespace(ok=True, returncode=0, stdout="", stderr="")

    async def send_text(self, name: str, text: str, enter: bool = True):
        self.sent.append((name, text, enter))
        return SimpleNamespace(ok=True, returncode=0, stdout="", stderr="")

    async def respawn_pane(self, name: str, workdir: str):
        self.respawns.append((name, workdir))
        return SimpleNamespace(ok=True, returncode=0, stdout="", stderr="")

    async def kill_session(self, name: str):
        if not self.owns_session(name):
            return SimpleNamespace(ok=False, returncode=1, stdout="", stderr="Refusing to kill non-owned tmux session")
        self.killed.append(name)
        self.sessions.discard(name)
        return SimpleNamespace(ok=True, returncode=0, stdout="", stderr="")

    async def capture_output(self, name: str, lines: int = 200) -> str:
        return ""

    async def list_owned_sessions(self) -> list[str]:
        return sorted(s for s in self.sessions if self.owns_session(s))


class FakeTelegramBot:
    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.edits: list[dict] = []
        self.deleted: list[dict] = []
        self.pins: list[int] = []
        self._mid = 500

    async def send_message(self, **kwargs):
        self.sent.append(kwargs)
        self._mid += 1
        return SimpleNamespace(message_id=self._mid)

    async def edit_message_text(self, **kwargs):
        self.edits.append(kwargs)
        return SimpleNamespace(message_id=kwargs["message_id"])

    async def delete_message(self, **kwargs):
        self.deleted.append(kwargs)

    async def pin_chat_message(self, **kwargs):
        self.pins.append(kwargs["message_id"])


class FakeMsg:
    def __init__(self, thread_id: int | None, text: str = "", chat_id: int = -100222, **extra) -> None:
        self.message_thread_id = thread_id
        self.text = text
        self.chat = SimpleNamespace(id=chat_id)
        self.replies: list[tuple[str, dict]] = []
        for k, v in extra.items():
            setattr(self, k, v)

    async def reply_text(self, text: str, **kwargs):
        self.replies.append((text, kwargs))


class FakeCallbackQuery:
    def __init__(self, data: str, thread_id: int | None, user_id: int = 111, chat_id: int = -100222) -> None:
        self.data = data
        self.from_user = SimpleNamespace(id=user_id)
        self.message = FakeMsg(thread_id=thread_id, chat_id=chat_id)
        self.answers: list[tuple[str | None, bool]] = []

    async def answer(self, text: str | None = None, show_alert: bool = False):
        self.answers.append((text, show_alert))


async def _offline_quota(*args, cwd=None):
    return 1, "", "offline"


async def make_bot(tmp_path: Path, topics: list[TopicState] | None = None, sessions: set[str] | None = None):
    bot = OrchestratorBot(make_config(tmp_path))
    bot.tmux = FakeTmux()
    bot.tmux.sessions = set(sessions or set())
    bot.quota = QuotaManager(runner=_offline_quota)
    bot._app = SimpleNamespace(bot=FakeTelegramBot())
    bot.topic_manager = SimpleNamespace(rename_topic=_fake_rename, delete_topic=_fake_delete)
    await bot.state.load()
    for t in topics or []:
        await bot.state.upsert_topic(t)
    await bot.state.set_dashboard_message_id(6)
    return bot


async def _fake_rename(topic_id: int, base_name: str, mode: str) -> str:
    return f"{base_name} [{mode}]"


async def _fake_delete(topic_id: int) -> None:
    return None


async def cleanup_bot(bot: OrchestratorBot) -> None:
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


def make_topic(tid: int, mode: str = "AGY", name: str | None = None, workdir: str = "/home/u/proj", **kw) -> TopicState:
    return TopicState(
        topic_id=tid,
        name=name or f"proj{tid} [{mode}]",
        tmux_session=f"tgorch_{tid}",
        workdir=workdir,
        mode=mode,
        status=kw.pop("status", "idle"),
        **kw,
    )


def make_update(msg, user_id: int = 111, chat_id: int = -100222):
    return SimpleNamespace(
        effective_user=SimpleNamespace(id=user_id),
        effective_chat=SimpleNamespace(id=chat_id),
        effective_message=msg,
    )


def make_cb_update(query: FakeCallbackQuery):
    return SimpleNamespace(
        callback_query=query,
        effective_user=query.from_user,
        effective_chat=query.message.chat,
        effective_message=query.message,
    )


# ---------- 1. cli_providers.py tests ----------


REAL_AGY_OUTPUT = """\
ID                                    SIZE      MODIFIED          STATUS   TITLE
------------------------------------  --------  ----------------  -------  ------------------------------
06dcf7eb-1234-5678-9abc-def012345678  156.0 KB  2026-07-04 20:57  idle     Initiating A Friendly Greeting
a1b2c3d4-0000-1111-2222-333344445555  2.5 MB    2026-12-28 09:15  running  Refactor auth middleware
b2c3d4e5-aaaa-bbbb-cccc-ddddeeeeffff  512 B     2026-12-20 14:00  idle     Quick test
c3d4e5f6-1111-2222-3333-444455556666  48KB      2026-12-19 10:30  idle     Single token size
d4e5f6a7-2222-3333-4444-555566667777  12.3 KB   2026-12-18 08:00  idle
"""


def test_agy_conversation_parser_real_format():
    convs = _parse_agy_conversations(REAL_AGY_OUTPUT, "")
    assert len(convs) == 5
    assert convs[0].id == "06dcf7eb-1234-5678-9abc-def012345678"
    assert convs[0].title == "Initiating A Friendly Greeting"
    assert convs[0].activity == "2026-07-04 20:57"
    assert convs[1].title == "Refactor auth middleware"
    assert convs[2].title == "Quick test"
    assert convs[3].title == "Single token size"
    assert convs[4].title == "(untitled)"

    filtered = _parse_agy_conversations(REAL_AGY_OUTPUT, "auth")
    assert [c.id for c in filtered] == ["a1b2c3d4-0000-1111-2222-333344445555"]


@pytest.mark.asyncio
async def test_opencode_and_codex_conversation_and_model_discovery(tmp_path: Path, monkeypatch):
    # OpenCode JSON listing + models
    oc_sessions = json.dumps(
        [
            {"id": "ses_1", "title": "Fix bug", "directory": "/home/u/app", "updated": 1700000000000},
            {"id": "ses_2", "title": "Docs", "directory": "/home/u/docs", "updated": 1700000100000},
        ]
    )

    async def fake_exec(*args, cwd=None, timeout=25.0):
        if args[0] == "/bin/opencode" and args[1] == "session":
            return 0, oc_sessions, ""
        if args[0] == "/bin/opencode" and args[1] == "models":
            return 0, "provider/model-a\nprovider/model-b\n", ""
        if args[0] == "/bin/agy" and args[1] == "models":
            return 0, "Fetching models...\ngemini-pro\tGemini Pro\ngemini-flash\tGemini Flash\n", ""
        return 1, "", "unexpected"

    monkeypatch.setattr(cli_providers, "_exec", fake_exec)
    oc, err = await list_opencode_conversations("/bin/opencode", "/home/u/app", query="bug")
    assert err == ""
    assert len(oc) == 1 and oc[0].id == "ses_1"

    oc_models, err = await list_models("OPENCODE", "/bin/opencode", "/home/u/app")
    assert err == "" and [m.id for m in oc_models.models] == ["provider/model-a", "provider/model-b"]
    assert oc_models.in_place is True

    agy_models, err = await list_models("AGY", "/bin/agy", "/home/u/app")
    assert err == "" and [m.id for m in agy_models.models] == ["gemini-pro", "gemini-flash"]
    assert agy_models.in_place is False

    # Codex index + rollout cwd + models_cache + config.toml
    codex_home = tmp_path / "codex"
    (codex_home / "sessions").mkdir(parents=True)
    proj = tmp_path / "myproj"
    proj.mkdir()
    (codex_home / "session_index.jsonl").write_text(
        json.dumps({"id": "cid-1", "thread_name": "First", "updated_at": "2026-12-20T10:00:00Z"}) + "\n"
        + json.dumps({"id": "cid-2", "thread_name": "Latest", "updated_at": "2026-12-25T10:00:00Z"}) + "\n",
        encoding="utf-8",
    )
    (codex_home / "sessions" / "r2.jsonl").write_text(
        json.dumps({"type": "session_meta", "payload": {"session_id": "cid-2", "cwd": str(proj)}}) + "\n",
        encoding="utf-8",
    )
    (codex_home / "models_cache.json").write_text(
        json.dumps({"models": [{"slug": "gpt-5-codex", "display_name": "GPT-5 Codex"}]}),
        encoding="utf-8",
    )
    (codex_home / "config.toml").write_text('model = "gpt-5-codex"\n', encoding="utf-8")

    codex_convs, err = await list_codex_conversations("/bin/codex", str(proj), codex_home=codex_home)
    assert err == "" and [c.id for c in codex_convs] == ["cid-2", "cid-1"]
    assert current_codex_session_id(str(proj), codex_home=codex_home) == "cid-2"
    assert current_codex_session_id(str(tmp_path / "other"), codex_home=codex_home) is None

    codex_models, err = await list_models("CODEX", "/bin/codex", str(proj), codex_home=codex_home)
    assert err == "" and codex_models.current == "gpt-5-codex"
    assert [m.id for m in codex_models.models] == ["gpt-5-codex"]

    assert resume_command("AGY", "/bin/agy", "id-1") == "/bin/agy --conversation id-1"
    assert resume_command("OPENCODE", "/bin/opencode", "ses_1") == "/bin/opencode --session ses_1"
    assert resume_command("CODEX", "/bin/codex", "cid-2") == "/bin/codex resume cid-2"
    with pytest.raises(ValueError):
        resume_command("SHELL", "/bin/sh", "x")


@pytest.mark.asyncio
async def test_cli_exec_kills_process_on_timeout_and_cancel(monkeypatch):
    class HangingProc:
        def __init__(self) -> None:
            self.returncode = None
            self.killed = False
            self.comm_calls = 0

        def kill(self):
            self.killed = True
            self.returncode = -9

        async def communicate(self):
            self.comm_calls += 1
            if self.killed:
                return b"", b""
            await asyncio.sleep(60)
            return b"done", b""

    # Timeout case
    proc_t = HangingProc()

    async def spawn_t(*args, **kwargs):
        return proc_t

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn_t)
    rc, _, err = await _exec("slow-cmd", timeout=0.02)
    assert rc == 124 and "timed out" in err
    assert proc_t.killed is True
    assert proc_t.comm_calls >= 2

    # Cancellation case
    proc_c = HangingProc()

    async def spawn_c(*args, **kwargs):
        return proc_c

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn_c)
    task = asyncio.create_task(_exec("slow-cmd", timeout=10.0))
    await asyncio.sleep(0.02)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert proc_c.killed is True
    assert proc_c.comm_calls >= 2


# ---------- 2. remote_keyboard.py tests ----------


def test_remote_keyboard_escaping_encoding_and_keyboards():
    assert len(KEY_MAP) == 15
    data = encode_callback("resume_pick", 42, "ab12cd34", "7")
    assert len(data.encode("utf-8")) <= 64
    parsed = parse_callback(data)
    assert parsed is not None
    assert (parsed.action, parsed.topic_id, parsed.nonce, parsed.extra) == ("resume_pick", 42, "ab12cd34", "7")
    assert parse_callback("bad|data") is None
    assert parse_callback("rc|up|notint|nonce") is None

    # HTML safety for topic name and mode
    hdr = remote_header("my<proj>&1 [SHELL]", "AGY<b>")
    assert "<proj>" not in hdr
    assert "&lt;proj&gt;&amp;1" in hdr
    assert "&lt;b&gt;" in hdr

    kb = build_remote_keyboard(10, "n1", "SHELL", "proj")
    assert len(kb.inline_keyboard) == 5

    items = [(f"id{i}", f"Item {i}") for i in range(10)]
    p0 = build_picker_keyboard(10, "n1", items, page=0, page_size=8, kind="resume", query="item")
    labels_p0 = [b.text for row in p0.inline_keyboard for b in row]
    assert "Next ▶" in labels_p0 and "◀ Prev" not in labels_p0
    assert "Cancel" in labels_p0 and "Clear filter" in labels_p0

    p1 = build_picker_keyboard(10, "n1", items, page=1, page_size=8, kind="resume", query="")
    labels_p1 = [b.text for row in p1.inline_keyboard for b in row]
    assert "◀ Prev" in labels_p1 and "Next ▶" not in labels_p1 and "Clear filter" not in labels_p1

    ckb = build_confirm_keyboard(10, "n1", "model_confirm")
    assert len(ckb.inline_keyboard) == 1 and len(ckb.inline_keyboard[0]) == 2


# ---------- 3. remote_control.py tests ----------


@pytest.mark.asyncio
async def test_callback_auth_wrong_topic_stale_nonce_and_html_escape(tmp_path: Path):
    t10 = make_topic(10, name="proj<10>&x [AGY]", ui_nonce="good1234")
    t20 = make_topic(20, name="proj20 [AGY]", ui_nonce="other567")
    bot = await make_bot(tmp_path, [t10, t20], sessions={"tgorch_10", "tgorch_20"})
    try:
        # Wrong user
        q1 = FakeCallbackQuery(encode_callback("up", 10, "good1234"), thread_id=10, user_id=999)
        await bot.remote.callback_handler(make_cb_update(q1), context=SimpleNamespace(args=None))
        assert q1.answers == [("Unauthorized", True)]

        # Wrong chat
        q2 = FakeCallbackQuery(encode_callback("up", 10, "good1234"), thread_id=10, chat_id=-100999)
        await bot.remote.callback_handler(make_cb_update(q2), context=SimpleNamespace(args=None))
        assert q2.answers == [("Unauthorized", True)]

        # Wrong topic thread ID
        q3 = FakeCallbackQuery(encode_callback("up", 10, "good1234"), thread_id=20)
        await bot.remote.callback_handler(make_cb_update(q3), context=SimpleNamespace(args=None))
        assert q3.answers == [("Wrong topic", True)]

        # Stale nonce
        q4 = FakeCallbackQuery(encode_callback("up", 10, "stale000"), thread_id=10)
        await bot.remote.callback_handler(make_cb_update(q4), context=SimpleNamespace(args=None))
        assert q4.answers == [("Stale control, run /resume or /models", True)]

        # Invalid payload
        q5 = FakeCallbackQuery("garbage", thread_id=10)
        await bot.remote.callback_handler(make_cb_update(q5), context=SimpleNamespace(args=None))
        assert q5.answers == [("Invalid control", True)]

        # Valid control message escapes topic.name and isolates keys to topic 10
        await bot.remote._show_remote(await bot.state.get_topic(10), "ready")
        assert "&lt;10&gt;&amp;x" in bot._app.bot.sent[-1]["text"]
        assert "<10>" not in bot._app.bot.sent[-1]["text"]
        t10_now = await bot.state.get_topic(10)
        t10_now.ui_nonce = "fresh999"
        await bot.state.upsert_topic(t10_now)
        q6 = FakeCallbackQuery(encode_callback("enter", 10, "fresh999"), thread_id=10)
        await bot.remote.callback_handler(make_cb_update(q6), context=SimpleNamespace(args=None))
        assert bot.tmux.keys == [("tgorch_10", "Enter")]
        assert q6.answers == [(None, False)]
    finally:
        await cleanup_bot(bot)


@pytest.mark.asyncio
async def test_resume_pagination_cancel_confirmation_and_double_click_race(tmp_path: Path, monkeypatch):
    proj = tmp_path / "root"
    proj.mkdir(exist_ok=True)
    t10 = make_topic(10, mode="AGY", workdir=str(proj))
    bot = await make_bot(tmp_path, [t10], sessions={"tgorch_10"})
    bot.tmux.pane_cmds["tgorch_10"] = "agy"
    bot.tmux.exists_delay = 0.02  # widen window to prove callback lock prevents double-launch

    async def fake_exec(*args, cwd=None, timeout=25.0):
        if args[1] == "conversations":
            lines = [
                f"00000000-0000-0000-0000-{i:012d}  12.0 KB  2026-12-29 10:00  idle  Conv {i}"
                for i in range(10)
            ]
            return 0, "\n".join(lines), ""
        return 1, "", "unexpected"

    bot._resolve_cli_bin = lambda mode: f"/bin/{mode.lower()}"
    monkeypatch.setattr(cli_providers, "_exec", fake_exec)
    try:
        # Open resume picker (10 items -> 2 pages)
        await bot.remote.resume_cmd(make_update(FakeMsg(10, "/resume")), context=SimpleNamespace(args=[]))
        nonce = (await bot.state.get_topic(10)).ui_nonce
        assert "Page 1/2" in bot._app.bot.sent[-1]["text"]
        assert f"Dir: <code>{proj.resolve()}</code>" in bot._app.bot.sent[-1]["text"]
        assert "1. Conv 0" in bot._app.bot.sent[-1]["text"]
        assert "Agy tidak mengekspos folder per chat" in bot._app.bot.sent[-1]["text"]

        # Next page
        q_next = FakeCallbackQuery(encode_callback("resume_next", 10, nonce, "1"), thread_id=10)
        await bot.remote.callback_handler(make_cb_update(q_next), context=SimpleNamespace(args=None))
        assert "Page 2/2" in bot._app.bot.edits[-1]["text"]
        assert f"Dir: <code>{proj.resolve()}</code>" in bot._app.bot.edits[-1]["text"]

        # Pick item 0 -> active CLI requires confirmation
        q_pick = FakeCallbackQuery(encode_callback("resume_pick", 10, nonce, "0"), thread_id=10)
        await bot.remote.callback_handler(make_cb_update(q_pick), context=SimpleNamespace(args=None))
        confirm_nonce = (await bot.state.get_topic(10)).ui_nonce
        assert confirm_nonce != nonce
        assert "Restart it to resume" in bot._app.bot.edits[-1]["text"]
        assert bot.tmux.respawns == []

        # Concurrent double-click on confirm -> ONLY ONE launch!
        qc1 = FakeCallbackQuery(encode_callback("resume_confirm", 10, confirm_nonce), thread_id=10)
        qc2 = FakeCallbackQuery(encode_callback("resume_confirm", 10, confirm_nonce), thread_id=10)
        await asyncio.gather(
            bot.remote.callback_handler(make_cb_update(qc1), context=SimpleNamespace(args=None)),
            bot.remote.callback_handler(make_cb_update(qc2), context=SimpleNamespace(args=None)),
        )
        assert len(bot.tmux.respawns) == 1
        assert len(bot.tmux.sent) == 1
        assert "--conversation 00000000-0000-0000-0000-000000000000" in bot.tmux.sent[0][1]
        answers = sorted([qc1.answers[0], qc2.answers[0]], key=lambda x: x[1])
        assert answers == [(None, False), ("Stale control, run /resume or /models", True)]

        # Cancel flow clears nonce and posts concise cancelled status (no 17-button keyboard)
        await bot.remote.resume_cmd(make_update(FakeMsg(10, "/resume")), context=SimpleNamespace(args=[]))
        n2 = (await bot.state.get_topic(10)).ui_nonce
        q_cancel = FakeCallbackQuery(encode_callback("cancel", 10, n2), thread_id=10)
        await bot.remote.callback_handler(make_cb_update(q_cancel), context=SimpleNamespace(args=None))
        assert (await bot.state.get_topic(10)).ui_nonce == ""
        assert "Cancelled." in bot._app.bot.edits[-1]["text"]
    finally:
        await cleanup_bot(bot)


@pytest.mark.asyncio
async def test_model_switching_agy_opencode_and_codex_context_preservation(tmp_path: Path, monkeypatch):
    from tg_orchestrator import remote_control

    proj = tmp_path / "root"
    proj.mkdir(exist_ok=True)
    # OpenCode in-place /model
    t_oc = make_topic(10, mode="OPENCODE", workdir=str(proj))
    # Agy restart confirmation
    t_agy = make_topic(11, mode="AGY", workdir=str(proj))
    # Codex resume context preservation
    t_cx = make_topic(12, mode="CODEX", workdir=str(proj))
    bot = await make_bot(tmp_path, [t_oc, t_agy, t_cx], sessions={"tgorch_10", "tgorch_11", "tgorch_12"})
    bot.tmux.pane_cmds = {"tgorch_10": "opencode", "tgorch_11": "agy", "tgorch_12": "codex"}

    async def fake_list_models(mode, bin_path, cwd, codex_home=None):
        if mode == "OPENCODE":
            return cli_providers.ModelCatalog([cli_providers.ModelOption("m/oc-1", "OC 1")], None, True, ""), ""
        if mode == "AGY":
            return cli_providers.ModelCatalog([cli_providers.ModelOption("agy-pro", "Agy Pro")], None, False, ""), ""
        return cli_providers.ModelCatalog([cli_providers.ModelOption("gpt-5", "GPT-5")], "gpt-4", False, ""), ""

    bot._resolve_cli_bin = lambda mode: f"/bin/{mode.lower()}"
    monkeypatch.setattr(remote_control, "list_models", fake_list_models)
    monkeypatch.setattr(remote_control, "current_codex_session_id", lambda cwd: "cx-session-99")
    try:
        # OpenCode: in-place, no respawn
        await bot.remote.models_cmd(make_update(FakeMsg(10, "/models")), context=SimpleNamespace(args=[]))
        n_oc = (await bot.state.get_topic(10)).ui_nonce
        await bot.remote.callback_handler(
            make_cb_update(FakeCallbackQuery(encode_callback("model_pick", 10, n_oc, "0"), thread_id=10)),
            context=SimpleNamespace(args=None),
        )
        assert bot.tmux.respawns == []
        assert bot.tmux.sent == [("tgorch_10", "/model m/oc-1", True)]

        # Agy: confirmation required before respawn
        await bot.remote.models_cmd(make_update(FakeMsg(11, "/models")), context=SimpleNamespace(args=[]))
        n_agy = (await bot.state.get_topic(11)).ui_nonce
        await bot.remote.callback_handler(
            make_cb_update(FakeCallbackQuery(encode_callback("model_pick", 11, n_agy, "0"), thread_id=11)),
            context=SimpleNamespace(args=None),
        )
        assert bot.tmux.respawns == []
        n_agy_c = (await bot.state.get_topic(11)).ui_nonce
        await bot.remote.callback_handler(
            make_cb_update(FakeCallbackQuery(encode_callback("model_confirm", 11, n_agy_c), thread_id=11)),
            context=SimpleNamespace(args=None),
        )
        assert bot.tmux.respawns == [("tgorch_11", str(proj.resolve()))]
        assert bot.tmux.sent[-1] == ("tgorch_11", "/bin/agy --model agy-pro", True)

        # Codex: preserves session context via `resume cx-session-99 -m gpt-5`
        await bot.remote.models_cmd(make_update(FakeMsg(12, "/models")), context=SimpleNamespace(args=[]))
        n_cx = (await bot.state.get_topic(12)).ui_nonce
        await bot.remote.callback_handler(
            make_cb_update(FakeCallbackQuery(encode_callback("model_pick", 12, n_cx, "0"), thread_id=12)),
            context=SimpleNamespace(args=None),
        )
        n_cx_c = (await bot.state.get_topic(12)).ui_nonce
        await bot.remote.callback_handler(
            make_cb_update(FakeCallbackQuery(encode_callback("model_confirm", 12, n_cx_c), thread_id=12)),
            context=SimpleNamespace(args=None),
        )
        assert bot.tmux.sent[-1] == ("tgorch_12", "/bin/codex resume cx-session-99 -m gpt-5", True)
    finally:
        await cleanup_bot(bot)


# ---------- 4. Native Topic Lifecycle + Remote + Recovery Integration ----------


@pytest.mark.asyncio
async def test_native_close_reopen_integrates_with_remote_and_watcher(tmp_path: Path):
    proj = tmp_path / "root"
    proj.mkdir(exist_ok=True)
    t10 = make_topic(10, mode="AGY", workdir=str(proj), ui_nonce="old123")
    bot = await make_bot(tmp_path, [t10], sessions={"tgorch_10"})
    await bot._start_watcher(10)
    try:
        old_nonce = (await bot.state.get_topic(10)).ui_nonce

        # Native close invalidates nonce and stops watcher
        await bot.on_forum_topic_closed(
            make_update(FakeMsg(10, forum_topic_closed=ForumTopicClosed())),
            context=SimpleNamespace(),
        )
        assert 10 not in bot._watch_tasks
        assert (await bot.state.get_topic(10)).ui_nonce == ""

        # Stale button and /models refused while closed
        q_old = FakeCallbackQuery(encode_callback("enter", 10, old_nonce), thread_id=10)
        await bot.remote.callback_handler(make_cb_update(q_old), context=SimpleNamespace(args=None))
        assert q_old.answers == [("Stale control, run /resume or /models", True)]

        m_mod = FakeMsg(10, "/models")
        await bot.remote.models_cmd(make_update(m_mod), context=SimpleNamespace(args=[]))
        assert "closed" in m_mod.replies[0][0].lower()

        # Reopen restores watcher cleanly and allows direct key command /esc
        await bot.on_forum_topic_reopened(
            make_update(FakeMsg(10, forum_topic_reopened=ForumTopicReopened())),
            context=SimpleNamespace(),
        )
        assert 10 in bot._watch_tasks
        await bot.remote.key_command(make_update(FakeMsg(10, "/esc")), action="esc")
        assert bot.tmux.keys == [("tgorch_10", "Escape")]
    finally:
        await cleanup_bot(bot)


@pytest.mark.asyncio
async def test_tab_close_and_orphans_close_are_non_conflicting_and_preserve_active(tmp_path: Path):
    t10 = make_topic(10, mode="SHELL")
    t20 = make_topic(20, mode="SHELL")
    bot = await make_bot(tmp_path, [t10, t20], sessions={"tgorch_10", "tgorch_20", "tgorch_99", "personal"})
    try:
        # /tab_close on 10, then /orphans close 10 (idempotent, no conflict)
        await bot.tab_close_cmd(make_update(FakeMsg(10, "/tab_close")), context=SimpleNamespace(args=[]))
        assert await bot.state.get_topic(10) is None
        assert "tgorch_10" not in bot.tmux.sessions

        m_repeat = FakeMsg(None, "/orphans close 10")
        await bot.orphans_cmd(make_update(m_repeat), context=SimpleNamespace(args=["close", "10"]))
        assert "not registered" in m_repeat.replies[0][0].lower()

        # Orphan kill removes only tgorch_99, preserves active tgorch_20 and non-owned personal
        m_kill = FakeMsg(None, "/orphans kill tgorch_99")
        await bot.orphans_cmd(make_update(m_kill), context=SimpleNamespace(args=["kill", "tgorch_99"]))
        assert "tgorch_99" not in bot.tmux.sessions
        assert "tgorch_20" in bot.tmux.sessions
        assert "personal" in bot.tmux.sessions
    finally:
        await cleanup_bot(bot)


@pytest.mark.asyncio
async def test_switch_mode_refreshes_dashboard_and_deduplicates_unchanged_render(tmp_path: Path):
    t10 = make_topic(10, mode="SHELL")
    bot = await make_bot(tmp_path, [t10], sessions={"tgorch_10"})
    bot._resolve_cli_bin = lambda mode: f"/bin/{mode.lower()}"
    try:
        await bot._switch_mode(make_update(FakeMsg(10, "/agy")), "AGY")
        assert bot._dashboard_task is not None
        await asyncio.wait_for(bot._dashboard_task, timeout=3)
        assert len(bot._app.bot.edits) == 1
        assert "Active CLI: <code>AGY</code>" in bot._app.bot.edits[0]["text"]

        # Re-running _ensure_dashboard with identical state must not send a duplicate edit
        await bot._ensure_dashboard()
        assert len(bot._app.bot.edits) == 1
    finally:
        await cleanup_bot(bot)


@pytest.mark.asyncio
async def test_restart_recovery_respects_closed_topic_and_clears_stale_nonce(tmp_path: Path):
    t_live = make_topic(10, mode="SHELL", status="exited", ui_nonce="stale1", last_event_fingerprint="fp1")
    t_gone = make_topic(11, mode="SHELL", status="running", ui_nonce="stale2")
    t_closed = make_topic(12, mode="SHELL", status="idle", topic_closed=True, ui_nonce="stale3")
    bot = await make_bot(tmp_path, [t_live, t_gone, t_closed], sessions={"tgorch_10", "tgorch_12"})
    try:
        await bot.reconcile_on_startup()
        s10 = await bot.state.get_topic(10)
        s11 = await bot.state.get_topic(11)
        s12 = await bot.state.get_topic(12)
        assert s10.status == "idle" and s10.ui_nonce == "" and s10.last_event_fingerprint == ""
        assert s11.status == "exited" and s11.ui_nonce == ""
        assert s12.topic_closed is True and s12.ui_nonce == ""
        assert 10 in bot._watch_tasks
        assert 11 in bot._watch_tasks
        assert 12 not in bot._watch_tasks  # closed topic stays paused
    finally:
        await cleanup_bot(bot)


# ---------- 5. Architecture & Security Regression Tests ----------


def test_no_duplicate_command_handlers(tmp_path: Path):
    bot = OrchestratorBot(make_config(tmp_path))
    app = bot.build_application()
    cmd_names: list[str] = []
    for handler in app.handlers.get(0, []):
        if isinstance(handler, CommandHandler):
            cmd_names.extend(handler.commands)
    assert cmd_names.count("ctrl_c") == 1
    assert len(cmd_names) == len(set(cmd_names)), f"Duplicate commands found: {cmd_names}"
    assert "remote" not in cmd_names
    assert "esc" in cmd_names
    assert "resume" in cmd_names
    assert "models" in cmd_names
    assert "orphans" in cmd_names


@pytest.mark.asyncio
async def test_post_shutdown_does_not_overwrite_state_before_load(tmp_path: Path):
    cfg = make_config(tmp_path)
    original = {"dashboard_message_id": 42, "topics": {"56": {"topic_id": 56, "name": "p [AGY]", "tmux_session": "tgorch_56", "workdir": str(tmp_path)}}}
    cfg.state_file.write_text(json.dumps(original), encoding="utf-8")

    # Simulate startup failing before reconcile_on_startup / state.load() completes
    bot = OrchestratorBot(cfg)
    assert bot._state_loaded is False
    await bot.post_shutdown(SimpleNamespace())

    saved = json.loads(cfg.state_file.read_text(encoding="utf-8"))
    assert saved == original


def test_token_redacting_filter():
    raw_token = "987654321:AAFakeSecretTokenValue_123"
    filt = TokenRedactingFilter(token=raw_token)
    rec = logging.LogRecord(
        name="test",
        level=logging.ERROR,
        pathname="x.py",
        lineno=1,
        msg=f"POST https://api.telegram.org/bot{raw_token}/sendMessage failed with {raw_token}",
        args=(),
        exc_info=None,
    )
    assert filt.filter(rec) is True
    assert raw_token not in str(rec.msg)
    assert "[REDACTED_TOKEN]" in str(rec.msg)

    rec2 = logging.LogRecord(
        name="test",
        level=logging.INFO,
        pathname="x.py",
        lineno=1,
        msg="url=%s",
        args=("https://api.telegram.org/bot111222333:OtherSecret_xyz/getUpdates",),
        exc_info=None,
    )
    assert filt.filter(rec2) is True
    assert "OtherSecret_xyz" not in str(rec2.args)


@pytest.mark.asyncio
async def test_tmux_manager_ownership_and_cancel_cleanup(monkeypatch):
    mgr = TmuxManager(tmux_bin="tmux", session_prefix="tgorch")

    async def fail_if_called(*args, **kwargs):
        raise AssertionError(f"subprocess should not be called: {args}")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fail_if_called)
    assert not (await mgr.send_text("other_1", "ls")).ok
    assert not (await mgr.send_key("other_1", "Enter")).ok
    assert not (await mgr.send_ctrl_c("other_1")).ok
    assert await mgr.capture_output("other_1") == ""
    assert await mgr.pane_command("other_1") == ""

    class HangProc:
        def __init__(self) -> None:
            self.returncode = None
            self.killed = False

        def kill(self):
            self.killed = True
            self.returncode = -9

        async def communicate(self):
            if self.killed:
                return b"", b""
            await asyncio.sleep(60)
            return b"", b""

    hp = HangProc()

    async def spawn_hang(*args, **kwargs):
        return hp

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn_hang)
    task = asyncio.create_task(mgr.send_key("tgorch_1", "Enter"))
    await asyncio.sleep(0.02)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert hp.killed is True
