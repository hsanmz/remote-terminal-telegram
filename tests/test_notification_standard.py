"""Comprehensive tests for the unified Telegram HTML notification standard
across all four providers: OpenCode, Agy, Codex, and Shell."""

from __future__ import annotations

from tg_orchestrator.cli_output_parser import (
    parse_agy_output,
    parse_codex_output,
    parse_opencode_output,
    parse_shell_output,
)
from tg_orchestrator.output_formatter import format_report, split_telegram_html, strip_html_tags
from tg_orchestrator.output_processor import OutputProcessor
from tg_orchestrator.terminal_observer import TerminalSnapshot


def _snap(tid: int, mode: str, text: str, cmd: str, path: str = "/home/user/my-project") -> TerminalSnapshot:
    return TerminalSnapshot(
        topic_id=tid,
        mode=mode,
        tmux_session=f"tgorch_{tid}",
        pane_command=cmd,
        pane_path=path,
        raw_text=text,
        clean_text=text,
        snapshot_hash=str(hash(text)),
        stable_count=1,
    )


# ---------- 1. OpenCode v2 normal & TUI ----------


def test_opencode_full_lifecycle_one_clean_notification():
    proc = OutputProcessor()

    banner = (
        "Tailscale s   Push peruba   WSL2 Telegr + New session\n"
        "      ▄\n"
        "  /update to install v2.7.0\n"
        "  ┃  Build · Big Pickle OpenCode\n"
        "  2.0.26"
    )
    assert proc.process(_snap(1, "OPENCODE", banner, "opencode"), now=1.0)[1] is None

    thought = (
        "  ┃  buat folder test dong\n"
        "     ┃ Considering folder creation\n"
        "     ┃ The user asked me to create a test folder.\n"
        "     ┃ antislop is active.\n"
        "  ┃  Build · Big Pickle OpenCode"
    )
    _, r_run = proc.process(_snap(1, "OPENCODE", thought, "opencode"), now=2.0)
    assert r_run is not None and r_run.kind == "running"
    h_run = format_report(r_run)
    assert "<b>⚙️ SEDANG BEKERJA</b>" in h_run
    assert "Provider: OpenCode" in h_run
    assert "Project: <code>my-project</code>" in h_run
    assert "Considering" not in h_run
    assert "antislop" not in h_run.lower()

    tool_err = (
        "  ┃  $ ls -la | head -10\n"
        "  ┃  CategoryInfo : ObjectNotFound\n"
        "  ┃  Exited with code 1\n"
        "  ┃  Build · Big Pickle OpenCode"
    )
    _, r_tool = proc.process(_snap(1, "OPENCODE", tool_err, "opencode"), previous_status="running", now=5.0)
    assert r_tool is None or r_tool.kind == "running"  # NO premature completion or false failure!

    final = (
        "Tailscale   Membuat folder test   +\n"
        "     ┃ Reporting the issue\n"
        "     ┃ The folder was created successfully.\n\n"
        "     Folder test berhasil dibuat di ~/test.\n\n"
        "     Build · Big Pickle · 16.6s · 38.9 tok/s\n"
        "  ┃  Build · Big Pickle OpenCode"
    )
    _, r_done = proc.process(_snap(1, "OPENCODE", final, "opencode"), previous_status="running", now=18.6)
    assert r_done is not None and r_done.kind == "success"
    msg = format_report(r_done)
    assert "<b>✅ PEKERJAAN SELESAI</b>" in msg
    assert "Folder test berhasil dibuat" in msg
    assert "📁 Lokasi:" in msg and "<code>~/test</code>" in msg
    assert "Status: Terverifikasi" in msg
    assert "Provider: OpenCode" in msg
    assert "Durasi: 16,6 detik" in msg
    assert "Reporting" not in msg
    assert "┃" not in msg
    assert "tok/s" not in msg

    # Duplicate polling tick must NOT re-emit
    proc.mark_delivered(1, r_done.fingerprint)
    assert proc.process(_snap(1, "OPENCODE", final, "opencode"), previous_status="waiting", now=22.0)[1] is None


# ---------- 2. Agy multi-line reasoning suppression & anti-premature-completion ----------


def test_agy_suppresses_multiline_thought_and_prevents_premature_completion():
    # Tool just finished with no assistant prose yet -> MUST stay running!
    only_tool = (
        "      ▄▀▀▄        Antigravity CLI 1.6.5\n"
        "────────────────────────────────────────────────\n"
        "> perbaiki auth\n"
        "● Ran (pytest -q) (ctrl+o to expand)\n"
        "────────────────────────────────────────────────\n"
        ">\n"
        "? for shortcuts"
    )
    t_wait = parse_agy_output(only_tool, "agy", previous_status="running")
    assert t_wait.state == "running"

    # Multi-line thought followed by real final response -> ONLY final response kept!
    with_thought = (
        "> perbaiki auth\n"
        "● Edited src/auth.py (ctrl+o to expand)\n"
        "● Ran (pytest -q) (ctrl+o to expand)\n"
        "▸ Thought for 5s, 800 tokens\n"
        "  Let me analyze the user's request carefully.\n"
        "  Considering edge cases for token expiry.\n\n"
        "  Validasi session berhasil diperbaiki.\n"
        "  12 passed in 0.40s\n"
        ">\n"
        "? for shortcuts"
    )
    proc = OutputProcessor()
    _, rep = proc.process(_snap(2, "AGY", with_thought, "agy"), previous_status="running", now=10.0)
    assert rep is not None and rep.kind == "success" and rep.is_implementation is True
    msg = format_report(rep)
    assert "<b>✅ IMPLEMENTASI SELESAI</b>" in msg
    assert "Validasi session berhasil diperbaiki." in msg
    assert "<code>src/auth.py</code>" in msg
    assert "12 passed in 0.40s" in msg
    assert "Let me analyze" not in msg
    assert "Considering edge cases" not in msg
    assert "▸ Thought" not in msg
    assert "Provider: Agy" in msg


# ---------- 3. Codex implementation with Worked-for duration & tool stdout suppression ----------


def test_codex_implementation_extracts_duration_and_suppresses_tool_stdout():
    raw = (
        "╭────────────────────────────────────╮\n"
        "│ Update available! 0.179 -> 0.180   │\n"
        "╰────────────────────────────────────╯\n"
        "› perbaiki validasi session\n"
        "• Thinking about session expiry checks\n"
        "  Checking middleware order.\n\n"
        "• Edited src/auth/session.ts\n"
        "• Edited tests/auth.test.ts\n"
        "• Ran pytest tests/auth.test.ts\n"
        "  └ noisy intermediate stdout line 1\n"
        "    noisy intermediate stdout line 2\n"
        "  Worked for 2m 14s\n\n"
        "  Perbaikan autentikasi berhasil diterapkan.\n"
        "  24 passed\n"
        "  Build succeeded\n\n"
        "› Ask Codex to do anything\n"
        "? for shortcuts"
    )
    proc = OutputProcessor()
    _, rep = proc.process(_snap(3, "CODEX", raw, "codex"), previous_status="running", now=1.0)
    assert rep is not None and rep.kind == "success" and rep.is_implementation is True
    msg = format_report(rep)
    assert "<b>✅ IMPLEMENTASI SELESAI</b>" in msg
    assert "Perbaikan autentikasi berhasil diterapkan." in msg
    assert "<code>src/auth/session.ts</code>" in msg
    assert "<code>tests/auth.test.ts</code>" in msg
    assert "24 passed" in msg
    assert "Build succeeded" in msg
    assert "Durasi: 2 menit 14 detik" in msg
    assert "Provider: Codex" in msg
    assert "noisy intermediate stdout" not in msg
    assert "Thinking about session" not in msg
    assert "Update available" not in msg


# ---------- 4. Shell success, concise traceback failure, & partial failure ----------


def test_shell_success_and_concise_failure_without_raw_stacktrace():
    ok_raw = "user@host:~/proj$ echo ready\nready\nuser@host:~/proj$ "
    proc = OutputProcessor()
    _, rep_ok = proc.process(_snap(4, "SHELL", ok_raw, "bash"), previous_status="running", now=1.0)
    assert rep_ok is not None and rep_ok.kind == "success"
    msg_ok = format_report(rep_ok)
    assert "<b>✅ PEKERJAAN SELESAI</b>" in msg_ok
    assert "Provider: Shell" in msg_ok
    assert "ready" in msg_ok

    fail_raw = (
        "user@host:~/proj$ python app.py\n"
        "Traceback (most recent call last):\n"
        '  File "/a/b/main.py", line 1, in <module>\n'
        "    run()\n"
        '  File "/a/b/db.py", line 42, in connect\n'
        "    raise RuntimeError('db down')\n"
        "RuntimeError: db down\n"
        "user@host:~/proj$ "
    )
    t_fail = parse_shell_output(fail_raw, "bash", previous_status="running")
    assert t_fail.state == "failed"
    assert "RuntimeError: db down (db.py:42)" in t_fail.error_summary
    assert "Traceback" not in t_fail.assistant_final  # concise root cause, not 40-line dump!

    _, rep_fail = proc.process(_snap(5, "SHELL", fail_raw, "bash"), previous_status="running", now=1.0)
    assert rep_fail is not None and rep_fail.kind == "failed"
    msg_fail = format_report(rep_fail)
    assert "<b>❌ PEKERJAAN GAGAL</b>" in msg_fail
    assert "RuntimeError: db down" in msg_fail
    assert "Status: Gagal" in msg_fail
    assert "Provider: Shell" in msg_fail


# ---------- 5. HTML escaping, long splitting, isolation, & no fabricated claims ----------


def test_html_escaping_no_fabricated_claims_and_isolation():
    xss_raw = (
        "> check html\n"
        "  Output berisi <script>alert(1)</script> & \"kutip\" pada `cmd <x>`.\n"
        ">\n"
        "? for shortcuts"
    )
    proc = OutputProcessor()
    _, rep = proc.process(_snap(10, "AGY", xss_raw, "agy"), previous_status="running", now=1.0)
    assert rep is not None
    msg = format_report(rep)
    assert "<script>" not in msg
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in msg
    assert "&amp;" in msg
    assert "<code>cmd &lt;x&gt;</code>" in msg
    # No fabricated sections when no evidence exists
    assert "<b>File:</b>" not in msg
    assert "<b>Verifikasi:</b>" not in msg
    assert "Durasi:" not in msg
    assert "Status: Selesai" in msg  # not falsely marked Terverifikasi without evidence!

    # Plain-text fallback removes only tags
    plain = strip_html_tags(msg)
    assert "<b>" not in plain and "<code>" not in plain
    assert "<script>alert(1)</script>" in plain

    # Long HTML notification splits safely with balanced <pre> tags
    long_block = "```python\n" + "\n".join(f"print({i})" for i in range(180)) + "\n```"
    _, rep_long = proc.process(_snap(11, "CODEX", f"› dump\n{long_block}\n› Ask Codex to do anything", "codex"), previous_status="running", now=1.0)
    assert rep_long is not None
    chunks = split_telegram_html(format_report(rep_long), limit=500)
    assert len(chunks) > 1
    assert all(len(c) <= 500 for c in chunks)
    assert all(c.count("<pre>") == c.count("</pre>") for c in chunks)

    # Strict topic isolation: topic 10 & 11 buffers never leak
    assert proc.buffer_for(10).topic_id == 10
    assert proc.buffer_for(11).topic_id == 11
    assert proc.buffer_for(10) is not proc.buffer_for(11)


def test_partial_work_then_failure_preserves_changed_files_and_error():
    raw = (
        "> update db migration\n"
        "● Edited db/migrate.py (ctrl+o to expand)\n"
        "● Ran (python migrate.py) (ctrl+o to expand)\n"
        "  Gagal menjalankan migrasi: permission denied pada /var/lib/db.\n"
        ">\n"
        "? for shortcuts"
    )
    proc = OutputProcessor()
    _, rep = proc.process(_snap(20, "AGY", raw, "agy"), previous_status="running", now=5.0)
    assert rep is not None and rep.kind == "failed"
    msg = format_report(rep)
    assert "<b>❌ PEKERJAAN GAGAL</b>" in msg
    assert "permission denied" in msg
    assert "<code>db/migrate.py</code>" in msg
    assert "<b>File (sebagian):</b>" in msg
    assert "<b>✅" not in msg
