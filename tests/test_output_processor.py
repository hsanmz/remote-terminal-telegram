"""Comprehensive tests for the 4-layer Intelligent CLI Output Processor:
terminal_observer -> cli_output_parser -> output_processor -> output_formatter
plus workdir validation and delivery/retry/isolation integration."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from telegram.error import TelegramError

from tg_orchestrator.bot import OrchestratorBot
from tg_orchestrator.cli_output_parser import (
    check_workdir_path,
    detect_path_error_in_text,
    parse_agy_output,
    parse_codex_output,
    parse_opencode_output,
    parse_shell_output,
)
from tg_orchestrator.cli_providers import resume_command
from tg_orchestrator.config import Config
from tg_orchestrator.output_formatter import format_report
from tg_orchestrator.output_processor import OutputProcessor
from tg_orchestrator.output_text import split_telegram_text
from tg_orchestrator.quota import QuotaManager
from tg_orchestrator.state_manager import TopicState
from tg_orchestrator.terminal_observer import TerminalObserver, TerminalSnapshot


# ---------- Real / representative fixtures ----------

AGY_REAL_TOPIC56_FIXTURE = """\
user@workstation:~/my-project$ agy

      ▄▀▀▄        Antigravity CLI 1.6.5
/usr/local/bin/agy --conversation 00000000-0000-4000-8000-000000000001
user@workstation:~$ /usr/local/bin/agy --conversation 00000000-0000-4000-8000-000000000001

      ▄▀▀▄        Antigravity CLI 1.6.5
     ▀▀▀▀▀▀       user@example.com (Google AI Pro · Trial)
    ▀▀▀▀▀▀▀▀      Gemini Helium (High)
   ▄▀▀    ▀▀▄     ~
  ▄▀▀      ▀▀▄

────────────────────────────────────────────────────────────
> buat folder test

● Ran (mkdir -p test && ls -ld test) (ctrl+o to expand)

▸ Thought for 8s, 1.4k tokens

  Gagal membuat folder test karena perintah tidak dapat dijalankan: direktori
  kerja default /C:/example-project tidak ditemukan di sistem Linux ini
  (no such directory).

  Mohon konfirmasi path lengkap yang valid untuk membuat folder test
  (misalnya /home/user/test atau /mnt/c/example-project/test).

────────────────────────────────────────────────────────────────────────────────
>
────────────────────────────────────────────────────────────────────────────────
? for shortcuts                                      auto · Gemini Helium · high"""

AGY_SUCCESS_MULTI_TOOL = """\
      ▄▀▀▄        Antigravity CLI 1.6.5
     ▀▀▀▀▀▀       user@example.com (Google AI Pro)
    ▀▀▀▀▀▀▀▀      Gemini Helium (High)
────────────────────────────────────────────────────────────
> perbaiki parser dan jalankan test

● Read (cli_providers.py) (ctrl+o to expand)
● Edited cli_providers.py (ctrl+o to expand)
● Ran (pytest -q) (ctrl+o to expand)

▸ Thought for 4s, 900 tokens

  Parser AGY sudah diperbarui untuk menerima ukuran dua token.
  Edited cli_providers.py
  65 passed in 31.02s

────────────────────────────────────────────────────────────
>
────────────────────────────────────────────────────────────
? for shortcuts                                      auto · Gemini Helium · high"""

CODEX_RUNNING_FIXTURE = """\
OpenAI Codex
› refactor auth.py
Thinking…
⠹ Running command pytest -q
Esc to interrupt
› Ask Codex to do anything
? for shortcuts"""

CODEX_COMPLETED_FIXTURE = """\
OpenAI Codex
› refactor auth.py
• Edited auth.py
• Ran pytest -q

  Refactored token validation cleanly.
  def check(tok):
      return bool(tok)
  12 passed in 0.80s

› Ask Codex to do anything
? for shortcuts"""

OPENCODE_APPROVAL_FIXTURE = """\
Ask anything…
Permission required to run rm -rf build/
Allow once / Allow always / Deny
shift+tab agents  ctrl+p commands"""

OPENCODE_COMPLETED_FIXTURE = """\
> summarize changes
⠋ Processing...
shift+tab agents  ctrl+p commands"""

OPENCODE_FINAL_FIXTURE = """\
> summarize changes
  Updated README.md with lifecycle limitations.
  Created file lifecycle.py
Ask anything…
shift+tab agents  ctrl+p commands"""

SHELL_SUCCESS_FIXTURE = """\
hugo@box:~/proj$ pytest -q
tests/test_app.py ..
2 passed in 0.10s
hugo@box:~/proj$ """

SHELL_ERROR_FIXTURE = """\
hugo@box:~/proj$ python app.py
Traceback (most recent call last):
  File "app.py", line 10, in <module>
RuntimeError: database connection failed
hugo@box:~/proj$ """


# ---------- 1. Parser tests: noise suppression & final extraction ----------


def test_agy_real_topic56_failure_parsed_cleanly_without_tui_noise():
    turn = parse_agy_output(AGY_REAL_TOPIC56_FIXTURE, "agy", previous_status="running")
    assert turn.state == "failed"
    assert turn.user_prompt == "buat folder test"
    assert turn.tool_calls == ["Ran (mkdir -p test && ls -ld test)"]
    # Startup logo, separators, thought indicator, and status bar must be gone.
    assert "▄▀▀▄" not in turn.assistant_final
    assert "▸ Thought" not in turn.assistant_final
    assert "? for shortcuts" not in turn.assistant_final
    assert "● Ran" not in turn.assistant_final
    assert "───" not in turn.assistant_final
    # Actual error explanation MUST be preserved!
    assert "/C:/example-project" in turn.assistant_final
    assert "tidak ditemukan" in turn.assistant_final
    assert detect_path_error_in_text(turn.assistant_final) != ""


def test_agy_success_multi_tool_extracts_final_files_and_tests():
    turn = parse_agy_output(AGY_SUCCESS_MULTI_TOOL, "agy", previous_status="running")
    assert turn.state == "completed"
    assert len(turn.tool_calls) == 3
    assert "cli_providers.py" in turn.changed_files
    assert any("65 passed" in t for t in turn.test_results)
    assert "Parser AGY sudah diperbarui" in turn.assistant_final
    assert "▸ Thought" not in turn.assistant_final
    assert "● Edited" not in turn.assistant_final


def test_agy_structured_stream_json_events():
    stream = "\n".join(
        [
            json.dumps({"type": "tool_use", "name": "read_file"}),
            json.dumps({"type": "tool_result", "content": "ok"}),
            json.dumps({"type": "tool_use", "name": "edit_file"}),
            json.dumps({"type": "result", "result": "Done. 4 passed in 0.2s."}),
        ]
    )
    turn = parse_agy_output(stream, "agy", previous_status="running")
    assert turn.structured_source is True
    assert turn.state == "completed"
    assert turn.tool_calls == ["read_file", "edit_file"]
    assert turn.assistant_final == "Done. 4 passed in 0.2s."
    assert any("4 passed" in t for t in turn.test_results)

    err_stream = json.dumps({"type": "error", "error": "authentication failed"})
    err_turn = parse_agy_output(err_stream, "agy")
    assert err_turn.state == "failed"
    assert err_turn.errors == ["authentication failed"]


def test_codex_running_vs_completed_and_code_indentation():
    running = parse_codex_output(CODEX_RUNNING_FIXTURE, "codex", previous_status="idle")
    assert running.state == "running"
    assert running.assistant_final == ""  # must not emit final answer while running

    done = parse_codex_output(CODEX_COMPLETED_FIXTURE, "codex", previous_status="running")
    assert done.state == "completed"
    assert "def check(tok):" in done.assistant_final
    assert "      return bool(tok)" in done.assistant_final  # indentation preserved
    assert "auth.py" in done.changed_files
    assert any("12 passed" in t for t in done.test_results)
    assert "OpenAI Codex" not in done.assistant_final
    assert "Ask Codex" not in done.assistant_final


def test_opencode_approval_and_final_extraction():
    wait = parse_opencode_output(OPENCODE_APPROVAL_FIXTURE, "opencode", previous_status="running")
    assert wait.state == "waiting_input"
    assert "Permission required" in wait.approval_prompt

    proc = parse_opencode_output(OPENCODE_COMPLETED_FIXTURE, "opencode", previous_status="idle")
    assert proc.state == "running"

    done = parse_opencode_output(OPENCODE_FINAL_FIXTURE, "opencode", previous_status="running")
    assert done.state == "completed"
    assert "Updated README.md" in done.assistant_final
    assert "lifecycle.py" in done.changed_files
    assert "Ask anything" not in done.assistant_final


def test_shell_success_error_empty_and_interrupted():
    ok = parse_shell_output(SHELL_SUCCESS_FIXTURE, "bash", previous_status="running")
    assert ok.state == "completed"
    assert ok.user_prompt == "pytest -q"
    assert any("2 passed" in t for t in ok.test_results)

    err = parse_shell_output(SHELL_ERROR_FIXTURE, "bash", previous_status="running")
    assert err.state == "failed"
    assert "RuntimeError: database connection failed" in err.assistant_final
    assert err.errors

    empty = parse_shell_output("", "bash")
    assert empty.state == "idle"
    assert empty.assistant_final == ""

    inter = parse_shell_output("hugo@box:~$ sleep 99\n^C\nInterrupted by user", "bash", pending_interrupt=True)
    assert inter.state == "interrupted"


def test_no_fabricated_files_or_tests_when_absent():
    turn = parse_agy_output(
        "> halo\n  Halo! Ada yang bisa saya bantu?\n>\n? for shortcuts",
        "agy",
        previous_status="running",
    )
    assert turn.state == "completed"
    assert turn.changed_files == []
    assert turn.test_results == []
    assert turn.build_results == []


# ---------- 2. Processor, deduplication, formatting, long output ----------


def _snap(tid: int, mode: str, text: str, cmd: str = "agy", path: str = "/home/u/proj", stable: int = 1) -> TerminalSnapshot:
    return TerminalSnapshot(
        topic_id=tid,
        mode=mode,
        tmux_session=f"tgorch_{tid}",
        pane_command=cmd,
        pane_path=path,
        raw_text=text,
        clean_text=text,
        snapshot_hash=str(hash(text)),
        stable_count=stable,
    )


def test_processor_suppresses_intermediate_noise_and_emits_one_final_report():
    proc = OutputProcessor(running_interval_seconds=12.0)

    # Startup banner -> silent
    _, r0 = proc.process(_snap(1, "AGY", "      ▄▀▀▄  Antigravity CLI 1.6.5\n>\n? for shortcuts"), now=1.0)
    assert r0 is None

    # Running with spinner -> single concise status update, no raw dump
    _, r1 = proc.process(_snap(1, "AGY", "> run build\n⠋ Working...\n● Ran (npm build)"), now=2.0)
    assert r1 is not None and r1.kind == "running" and r1.replace_status is True
    formatted_r1 = format_report(r1)
    assert "⠋" not in formatted_r1
    assert "● Ran" not in formatted_r1

    # Another running tick within throttle interval -> suppressed!
    _, r2 = proc.process(_snap(1, "AGY", "> run build\n⠙ Working...\n● Ran (npm test)"), now=5.0)
    assert r2 is None

    # Completed turn -> one structured final report with accumulated tool count
    _, r3 = proc.process(
        _snap(1, "AGY", "> run build\n  Build succeeded.\n  2 passed in 0.5s\n>\n? for shortcuts"),
        previous_status="running",
        now=10.0,
    )
    assert r3 is not None and r3.kind == "success"
    proc.mark_delivered(1, r3.fingerprint)
    text = format_report(r3)
    assert text.startswith("✅ AGY selesai · run build")
    assert "Build succeeded." in text
    assert "🧪 Test:" in text
    assert "🔨 Build:" in text

    # Duplicate identical completed snapshot -> suppressed!
    _, r4 = proc.process(
        _snap(1, "AGY", "> run build\n  Build succeeded.\n  2 passed in 0.5s\n>\n? for shortcuts"),
        previous_status="waiting",
        now=15.0,
    )
    assert r4 is None


def test_formatter_all_report_kinds_and_long_output_splitting():
    proc = OutputProcessor()

    # Failed report (real Topic 56)
    _, rep_fail = proc.process(_snap(1, "AGY", AGY_REAL_TOPIC56_FIXTURE), previous_status="running", now=1.0)
    assert rep_fail is not None and rep_fail.kind == "failed"
    f_fail = format_report(rep_fail)
    assert f_fail.startswith("❌ AGY gagal · buat folder test")
    assert "/C:/example-project" in f_fail
    assert "────" not in f_fail

    # Waiting report
    _, rep_wait = proc.process(_snap(2, "OPENCODE", OPENCODE_APPROVAL_FIXTURE, cmd="opencode"), previous_status="running", now=1.0)
    assert rep_wait is not None and rep_wait.kind == "waiting"
    f_wait = format_report(rep_wait)
    assert f_wait.startswith("✋ OPENCODE butuh input")
    assert "/esc" in f_wait
    assert "/remote" not in f_wait

    # Interrupted report must never claim completion
    _, rep_int = proc.process(_snap(3, "AGY", "> big task\n^C", cmd="agy"), pending_interrupt=True, now=1.0)
    assert rep_int is not None and rep_int.kind == "interrupted"
    f_int = format_report(rep_int)
    assert "belum selesai" in f_int.lower()
    assert "selesai" not in f_int.replace("belum selesai", "").lower()

    # Long code output splits safely with balanced fences
    long_code = "```python\n" + "\n".join(f"    print({i})" for i in range(200)) + "\n```"
    _, rep_long = proc.process(
        _snap(4, "CODEX", f"› show code\n{long_code}\n› Ask Codex to do anything", cmd="codex"),
        previous_status="running",
        now=1.0,
    )
    assert rep_long is not None
    chunks = split_telegram_text(format_report(rep_long), limit=600)
    assert len(chunks) > 1
    assert all(len(c) <= 600 for c in chunks)
    assert all(c.count("```") % 2 == 0 for c in chunks)


def test_processor_per_topic_isolation_and_cleanup():
    proc = OutputProcessor()
    obs = TerminalObserver()
    obs.seed(10, "data 10", "/tmp/a")
    obs.seed(20, "data 20", "/tmp/b")

    proc.process(_snap(10, "AGY", "> secret-10\n● Ran (tool-a)\n⠋ Working"), now=1.0)
    proc.process(_snap(20, "CODEX", "› task-20\n• Ran tool-b\n• Ran tool-c\nThinking", cmd="codex"), now=1.0)

    assert proc.buffer_for(10).current_prompt == "secret-10"
    assert proc.buffer_for(20).current_prompt == "task-20"
    assert len(proc.buffer_for(10).tool_calls) == 1
    assert len(proc.buffer_for(20).tool_calls) == 2

    proc.clear_topic(10)
    obs.clear_topic(10)
    assert proc.buffer_for(10).current_prompt == ""
    assert proc.buffer_for(20).current_prompt == "task-20"  # untouched


# ---------- 3. Working directory correctness & resume behavior ----------


def test_workdir_validation_and_agy_resume_add_dir(tmp_path: Path):
    valid_dir = tmp_path / "my-project"
    valid_dir.mkdir()

    assert check_workdir_path(str(valid_dir)).valid is True
    bad_win = check_workdir_path("/C:/example-project")
    assert bad_win.valid is False and "Windows-style" in bad_win.issue
    bad_missing = check_workdir_path(str(tmp_path / "nope"))
    assert bad_missing.valid is False and "does not exist" in bad_missing.issue

    # AGY resume adds --add-dir ONLY for valid existing Linux dir
    cmd_ok = resume_command("AGY", "/bin/agy", "abc-123", workdir=str(valid_dir))
    assert f"--add-dir {valid_dir.resolve()}" in cmd_ok
    cmd_bad = resume_command("AGY", "/bin/agy", "abc-123", workdir="/C:/example-project")
    assert "--add-dir" not in cmd_bad


@pytest.mark.asyncio
async def test_resume_uses_live_tmux_pane_path_over_stale_workdir(tmp_path: Path, monkeypatch):
    from tg_orchestrator import remote_control

    stale = tmp_path / "home"
    live = tmp_path / "my-project"
    stale.mkdir()
    live.mkdir()

    cfg = Config(
        bot_token="TEST_TOKEN",
        allowed_user_id=111,
        allowed_chat_id=-100222,
        allowed_project_roots=[tmp_path],
        state_file=tmp_path / "state.json",
        cli_paths={"agy": "/bin/agy", "codex": "/bin/codex", "opencode": "/bin/opencode"},
    )
    bot = OrchestratorBot(cfg)
    respawns: list[tuple[str, str]] = []
    sent: list[tuple[str, str]] = []

    class LivePathTmux:
        session_prefix = "tgorch"

        def owns_session(self, s): return s.startswith("tgorch_")
        def make_session_name(self, tid): return f"tgorch_{tid}"
        async def session_exists(self, s): return True
        async def pane_command(self, s): return "bash"
        async def pane_path(self, s): return str(live)
        async def respawn_pane(self, s, wd):
            respawns.append((s, wd))
            return SimpleNamespace(ok=True, stdout="", stderr="")
        async def send_text(self, s, txt, enter=True):
            sent.append((s, txt))
            return SimpleNamespace(ok=True, stdout="", stderr="")

    class FakeTg:
        def __init__(self): self.sent = []; self.edits = []
        async def send_message(self, **kw): self.sent.append(kw); return SimpleNamespace(message_id=1)
        async def edit_message_text(self, **kw): self.edits.append(kw); return SimpleNamespace(message_id=1)

    bot.tmux = LivePathTmux()
    bot._app = SimpleNamespace(bot=FakeTg())
    bot._resolve_cli_bin = lambda m: "/bin/agy"
    await bot.state.load()
    t = TopicState(topic_id=56, name="p [AGY]", tmux_session="tgorch_56", workdir=str(stale), mode="AGY")
    await bot.state.upsert_topic(t)

    # Simulate _resume_pick on idle shell pane with live tmux path = live
    cache = remote_control.PickerCache(kind="resume", items=[("a0e3f999", "AGY | Old | proj | now")])
    await bot.remote._resume_pick(t, cache, 0)
    assert respawns == [("tgorch_56", str(live.resolve()))]
    assert f"--add-dir {live.resolve()}" in sent[0][1]
    assert (await bot.state.get_topic(56)).workdir == str(live.resolve())

    for task in list(bot._capture_tasks):
        task.cancel()
    if bot._capture_tasks:
        await asyncio.gather(*bot._capture_tasks, return_exceptions=True)


# ---------- 4. Delivery retry, status message edit, & restart recovery ----------


@pytest.mark.asyncio
async def test_bot_edits_running_status_retries_failed_delivery_and_dedupes_after_restart(tmp_path: Path):
    cfg = Config(
        bot_token="TEST_TOKEN",
        allowed_user_id=111,
        allowed_chat_id=-100222,
        allowed_project_roots=[tmp_path],
        state_file=tmp_path / "state.json",
    )

    class FlakyTg:
        def __init__(self):
            self.sent = []
            self.edits = []
            self.fail_next_send = False
            self._mid = 10

        async def send_message(self, **kw):
            if self.fail_next_send:
                self.fail_next_send = False
                raise TelegramError("transient timeout")
            self.sent.append(kw)
            self._mid += 1
            return SimpleNamespace(message_id=self._mid)

        async def edit_message_text(self, **kw):
            self.edits.append(kw)
            return SimpleNamespace(message_id=kw["message_id"])

    class MockTmux:
        def __init__(self):
            self.text = ""
            self.cmd = "agy"

        def owns_session(self, s): return s.startswith("tgorch_")
        def make_session_name(self, tid): return f"tgorch_{tid}"
        async def session_exists(self, s): return True
        async def capture_output(self, s, lines=200): return self.text
        async def pane_command(self, s): return self.cmd
        async def pane_path(self, s): return str(tmp_path)
        async def list_owned_sessions(self): return ["tgorch_7"]

    bot = OrchestratorBot(cfg)
    bot.tmux = MockTmux()
    bot.quota = QuotaManager(runner=lambda *a, cwd=None: asyncio.sleep(0, result=(1, "", "off")))
    tg = FlakyTg()
    bot._app = SimpleNamespace(bot=tg)
    await bot.state.load()
    t = TopicState(topic_id=7, name="p [AGY]", tmux_session="tgorch_7", workdir=str(tmp_path), mode="AGY")
    await bot.state.upsert_topic(t)

    # 1. Running status sends once, then edits in place (no spam!)
    bot.tmux.text = "> task\n⠋ Working...\n● Ran (step 1)"
    await bot._monitor_tick(await bot.state.get_topic(7))
    assert len(tg.sent) == 1 and tg.sent[0]["text"].startswith("⏳ AGY lagi jalan")
    status_mid = bot.processor.buffer_for(7).status_message_id

    bot.processor.running_interval_seconds = 0.0
    bot.tmux.text = "> task\n⠙ Working...\n● Ran (step 1)\n● Ran (step 2)"
    await bot._monitor_tick(await bot.state.get_topic(7))
    assert len(tg.sent) == 1  # NO second message created!
    assert len(tg.edits) == 1 and tg.edits[0]["message_id"] == status_mid
    assert "2 langkah" in tg.edits[0]["text"]

    # 2. Final delivery transient failure -> backs off, then retries cleanly without losing report
    bot.tmux.text = "> task\n  All done.\n>\n? for shortcuts"
    tg.fail_next_send = True
    await bot._monitor_tick(await bot.state.get_topic(7))
    assert len(tg.sent) == 1  # failed attempt not counted
    # Immediate tick during backoff must NOT hammer Telegram API!
    await bot._monitor_tick(await bot.state.get_topic(7))
    assert len(tg.sent) == 1
    # Once backoff expires, next tick succeeds and marks delivered
    bot.processor.buffer_for(7).retry_after = 0.0
    await bot._monitor_tick(await bot.state.get_topic(7))
    assert len(tg.sent) == 2 and tg.sent[1]["text"].startswith("✅ AGY selesai")
    assert "All done." in tg.sent[1]["text"]

    # 3. Simulated bot restart: persisted fingerprint seeded into processor prevents duplicate re-send!
    bot2 = OrchestratorBot(cfg)
    bot2.tmux = bot.tmux
    bot2._app = SimpleNamespace(bot=tg)
    await bot2.reconcile_on_startup()
    await bot2._monitor_tick(await bot2.state.get_topic(7))
    assert len(tg.sent) == 2  # NO duplicate after restart!

    for task in list(bot2._watch_tasks.values()):
        task.cancel()
    if bot2._watch_tasks:
        await asyncio.gather(*bot2._watch_tasks.values(), return_exceptions=True)
    if bot._dashboard_task and not bot._dashboard_task.done():
        bot._dashboard_task.cancel()
        try:
            await bot._dashboard_task
        except asyncio.CancelledError:
            pass


def test_auto_mode_banner_does_not_trigger_waiting_for_input():
    banner = (
        "      ▄▀▀▄        Antigravity CLI 1.6.5\n"
        "────────────────────────────────────────────────────────────────────────────────\n"
        "> Auto mode: edits & safe commands auto-approved (shift+tab to cycle)\n"
        "────────────────────────────────────────────────────────────────────────────────\n"
        ">\n"
        "? for shortcuts"
    )
    from tg_orchestrator.monitor import APPROVAL_RE
    assert APPROVAL_RE.search("Auto mode: edits & safe commands auto-approved (shift+tab to cycle)") is None
    turn = parse_agy_output(banner, "agy", previous_status="idle")
    assert turn.state != "waiting_input"
    assert "Auto mode:" not in turn.assistant_final
    assert "────" not in turn.assistant_final


def test_codex_update_menu_detected_as_waiting_not_running():
    codex_update = (
        "  Update available · 0.179.0 → 0.180.0\n"
        "  Release notes: https://github.com/openai/codex/releases/latest\n\n"
        "› 1. Update now (runs `sh -c 'curl ...'`)\n"
        "  2. Skip\n"
        "  3. Skip until next version\n\n"
        "  enter continue · esc skip"
    )
    turn = parse_codex_output(codex_update, "codex", previous_status="running")
    assert turn.state == "waiting_input"
    assert "Update available" in turn.approval_prompt
    assert turn.user_prompt == ""


@pytest.mark.asyncio
async def test_tab_close_notifies_general_and_orphan_buttons_work_safely(tmp_path: Path):
    cfg = Config(
        bot_token="TEST_TOKEN",
        allowed_user_id=111,
        allowed_chat_id=-100222,
        allowed_project_roots=[tmp_path],
        state_file=tmp_path / "state.json",
    )

    class MockTmux:
        session_prefix = "tgorch"
        def __init__(self): self.sessions = {"tgorch_10", "tgorch_15", "personal"}
        def owns_session(self, s): return s.startswith("tgorch_")
        def make_session_name(self, tid): return f"tgorch_{tid}"
        def is_session_for_topic(self, s, tid): return s == f"tgorch_{tid}"
        async def list_owned_sessions(self): return sorted(s for s in self.sessions if self.owns_session(s))
        async def kill_session(self, s):
            if not self.owns_session(s): return SimpleNamespace(ok=False, stderr="non-owned")
            self.sessions.discard(s)
            return SimpleNamespace(ok=True, stdout="", stderr="")

    class FakeTg:
        def __init__(self): self.sent = []; self.edits = []
        async def send_message(self, **kw): self.sent.append(kw); return SimpleNamespace(message_id=1)
        async def edit_message_text(self, **kw): self.edits.append(kw); return SimpleNamespace(message_id=1)

    async def _noop_del(tid): return None

    bot = OrchestratorBot(cfg)
    bot.tmux = MockTmux()
    bot.topic_manager = SimpleNamespace(delete_topic=_noop_del)
    tg = FakeTg()
    bot._app = SimpleNamespace(bot=tg)
    await bot.state.load()
    await bot.state.upsert_topic(TopicState(topic_id=10, name="proj [AGY]", tmux_session="tgorch_10", workdir=str(tmp_path), mode="AGY"))

    # /tab_close sends concise notice to General (no message_thread_id)
    upd_close = SimpleNamespace(
        effective_user=SimpleNamespace(id=111),
        effective_chat=SimpleNamespace(id=-100222),
        effective_message=SimpleNamespace(message_thread_id=10),
    )
    await bot.tab_close_cmd(upd_close, context=SimpleNamespace(args=[]))
    general_msgs = [m for m in tg.sent if "message_thread_id" not in m]
    assert len(general_msgs) == 1
    assert "Tab ditutup" in general_msgs[0]["text"]
    assert "proj [AGY]" in general_msgs[0]["text"]

    # /orphans one-tap button refuses unauthorized & non-owned, kills only tgorch_15
    answers = []
    class FakeQ:
        def __init__(self, data, uid=111):
            self.data = data
            self.from_user = SimpleNamespace(id=uid)
            self.message = SimpleNamespace(chat=SimpleNamespace(id=-100222), message_thread_id=None)
        async def answer(self, txt=None, show_alert=False): answers.append((txt, show_alert))
        async def edit_message_text(self, text, **kw): tg.edits.append({"text": text, **kw})

    await bot.orphan_callback_handler(SimpleNamespace(callback_query=FakeQ("orph|kill|tgorch_15", uid=999)), context=SimpleNamespace())
    assert "tgorch_15" in bot.tmux.sessions
    await bot.orphan_callback_handler(SimpleNamespace(callback_query=FakeQ("orph|kill|personal")), context=SimpleNamespace())
    assert "personal" in bot.tmux.sessions
    await bot.orphan_callback_handler(SimpleNamespace(callback_query=FakeQ("orph|kill|tgorch_15")), context=SimpleNamespace())
    assert "tgorch_15" not in bot.tmux.sessions
    assert "personal" in bot.tmux.sessions

    if bot._dashboard_task and not bot._dashboard_task.done():
        bot._dashboard_task.cancel()
        try:
            await bot._dashboard_task
        except asyncio.CancelledError:
            pass

def test_opencode_v2_real_captures_suppress_noise_and_emit_one_clean_bubble():
    cap1_banner = """\
Tailscale s   Push peruba   Hapus proje   WSL2 Telegr + New session

                                                      ▄

                            /update to install v2.7.0

   ┃
   ┃  Build · Big Pickle OpenCode

                                                                        2.0.26"""
    t1 = parse_opencode_output(cap1_banner, "opencode", previous_status="idle")
    assert t1.state == "idle"
    assert t1.assistant_final == ""

    cap2_thought = """\
┃
  ┃  buat folder test dong
  ┃

     ┃ Considering folder creation
     ┃
     ┃ The user asked me to create a test folder, which seems straightforward.
     ┃ I’ll make sure to announce that antislop is active, just to be safe.

  ┃
  ┃  Build · Big Pickle OpenCode"""
    t2 = parse_opencode_output(cap2_thought, "opencode", previous_status="idle")
    assert t2.state == "running"
    assert t2.user_prompt == "buat folder test dong"
    assert "Considering folder creation" not in t2.assistant_final

    cap3_tool = """\
┃

  ┃
  ┃  $ ls -la | head -10
  ┃
  ┃  (3 earlier lines)
  ┃  + ls -la | head -10
  ┃  +          ~~~~
  ┃      + CategoryInfo          : ObjectNotFound: (head:String) [],
  ┃  CommandNotFoundException
  ┃      + FullyQualifiedErrorId : CommandNotFoundException
  ┃
  ┃  Exited with code 1
  ┃

  ┃
  ┃  Build · Big Pickle OpenCode"""
    t3 = parse_opencode_output(cap3_tool, "opencode", previous_status="running")
    assert t3.state == "running"
    assert t3.tool_calls == ["$ ls -la | head -10"]
    assert "CommandNotFoundException" not in t3.assistant_final

    cap4_final = """\
Tailscale    Push perub   Hapus proj   WSL2 Teleg   Membuat folder test    +
     ┃ Reporting the issue
     ┃
     ┃ The folder was created successfully with the first command.
     ┃ I’ll keep the report clear and concise.

     Folder test sudah dibuat di \\\\wsl.localhost\\Ubuntu\\home\\user\\
     test.

     Build · Big Pickle · 16.6s · 38.9 tok/s

  ┃
  ┃  Build · Big Pickle OpenCode"""
    t4 = parse_opencode_output(cap4_final, "opencode", previous_status="running")
    assert t4.state == "completed"
    assert "Reporting the issue" not in t4.assistant_final
    assert "┃" not in t4.assistant_final
    assert "Tailscale" not in t4.assistant_final
    assert "tok/s" not in t4.assistant_final
    assert "Folder test sudah dibuat" in t4.assistant_final

    proc = OutputProcessor()
    _, rep = proc.process(_snap(5, "OPENCODE", cap4_final, cmd="opencode"), previous_status="running", now=1.0)
    assert rep is not None and rep.kind == "success"
    formatted = format_report(rep)
    assert formatted.startswith("✅ OPENCODE selesai")
    assert "\nFolder test sudah dibuat" in formatted  # dedented cleanly!


def test_codex_update_box_and_shell_motd_suppressed():
    codex_box = (
        "╭────────────────────────────────────╮\n"
        "│ ✨ Update available! 0.179 -> 0.180 │\n"
        "│ See full release notes: https://x  │\n"
        "╰────────────────────────────────────╯\n"
        "  >_ OpenAI Codex (v0.179.0)\n"
        "› Ask Codex to do anything"
    )
    tc = parse_codex_output(codex_box, "codex", previous_status="idle")
    assert tc.state == "idle"
    assert tc.assistant_final == ""

    motd = (
        "Welcome to Ubuntu 24.04.4 LTS\n"
        " * Documentation: https://help.ubuntu.com\n"
        "System information as of Wed Dec 30\n"
        "Memory usage: 44%\n"
        "This message is shown once a day. To disable it please create the /home/u/.hushlogin file.\n"
        "user@host:~$ "
    )
    ts = parse_shell_output(motd, "bash", previous_status="idle")
    assert ts.state == "idle"
    assert ts.assistant_final == ""


@pytest.mark.asyncio
async def test_tab_close_notifies_general_and_orphan_buttons_work_safely(tmp_path: Path):
    cfg = Config(
        bot_token="TEST_TOKEN",
        allowed_user_id=111,
        allowed_chat_id=-100222,
        allowed_project_roots=[tmp_path],
        state_file=tmp_path / "state.json",
    )

    class MockTmux:
        session_prefix = "tgorch"
        def __init__(self): self.sessions = {"tgorch_10", "tgorch_15", "personal"}
        def owns_session(self, s): return s.startswith("tgorch_")
        def make_session_name(self, tid): return f"tgorch_{tid}"
        def is_session_for_topic(self, s, tid): return s == f"tgorch_{tid}"
        async def list_owned_sessions(self): return sorted(s for s in self.sessions if self.owns_session(s))
        async def kill_session(self, s):
            if not self.owns_session(s): return SimpleNamespace(ok=False, stderr="non-owned")
            self.sessions.discard(s)
            return SimpleNamespace(ok=True, stdout="", stderr="")

    class FakeTg:
        def __init__(self): self.sent = []; self.edits = []
        async def send_message(self, **kw): self.sent.append(kw); return SimpleNamespace(message_id=1)
        async def edit_message_text(self, **kw): self.edits.append(kw); return SimpleNamespace(message_id=1)

    async def _noop_del(tid): return None

    bot = OrchestratorBot(cfg)
    bot.tmux = MockTmux()
    bot.topic_manager = SimpleNamespace(delete_topic=_noop_del)
    tg = FakeTg()
    bot._app = SimpleNamespace(bot=tg)
    await bot.state.load()
    await bot.state.upsert_topic(TopicState(topic_id=10, name="proj [AGY]", tmux_session="tgorch_10", workdir=str(tmp_path), mode="AGY"))

    # /tab_close sends concise notice to General (no message_thread_id)
    upd_close = SimpleNamespace(
        effective_user=SimpleNamespace(id=111),
        effective_chat=SimpleNamespace(id=-100222),
        effective_message=SimpleNamespace(message_thread_id=10),
    )
    await bot.tab_close_cmd(upd_close, context=SimpleNamespace(args=[]))
    general_msgs = [m for m in tg.sent if "message_thread_id" not in m]
    assert len(general_msgs) == 1
    assert "Tab ditutup" in general_msgs[0]["text"]
    assert "proj [AGY]" in general_msgs[0]["text"]

    # /orphans one-tap button refuses unauthorized & non-owned, kills only tgorch_15
    answers = []
    class FakeQ:
        def __init__(self, data, uid=111):
            self.data = data
            self.from_user = SimpleNamespace(id=uid)
            self.message = SimpleNamespace(chat=SimpleNamespace(id=-100222), message_thread_id=None)
        async def answer(self, txt=None, show_alert=False): answers.append((txt, show_alert))
        async def edit_message_text(self, text, **kw): tg.edits.append({"text": text, **kw})

    await bot.orphan_callback_handler(SimpleNamespace(callback_query=FakeQ("orph|kill|tgorch_15", uid=999)), context=SimpleNamespace())
    assert "tgorch_15" in bot.tmux.sessions
    await bot.orphan_callback_handler(SimpleNamespace(callback_query=FakeQ("orph|kill|personal")), context=SimpleNamespace())
    assert "personal" in bot.tmux.sessions
    await bot.orphan_callback_handler(SimpleNamespace(callback_query=FakeQ("orph|kill|tgorch_15")), context=SimpleNamespace())
    assert "tgorch_15" not in bot.tmux.sessions
    assert "personal" in bot.tmux.sessions

    if bot._dashboard_task and not bot._dashboard_task.done():
        bot._dashboard_task.cancel()
        try:
            await bot._dashboard_task
        except asyncio.CancelledError:
            pass
