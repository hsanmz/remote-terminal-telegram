"""Tests for running heartbeat, automatic stall warning, and external healthcheck pinger."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from tg_orchestrator.config import Config
from tg_orchestrator.healthcheck import HealthcheckPinger, is_valid_healthcheck_url, safe_url_label
from tg_orchestrator.output_formatter import _fmt_duration, format_report
from tg_orchestrator.output_processor import OutputProcessor
from tg_orchestrator.terminal_observer import TerminalSnapshot


def _snap(tid: int, text: str, h: str, mode: str = "AGY", cmd: str = "agy") -> TerminalSnapshot:
    return TerminalSnapshot(
        topic_id=tid,
        mode=mode,
        tmux_session=f"tgorch_{tid}",
        pane_command=cmd,
        pane_path="/tmp",
        raw_text=text,
        clean_text=text,
        snapshot_hash=h,
        stable_count=1,
    )


def test_heartbeat_updates_elapsed_duration_and_stall_fires_once_per_stall():
    proc = OutputProcessor(
        running_interval_seconds=12.0,
        heartbeat_interval_seconds=30.0,
        stall_warning_seconds=120.0,
    )
    running_txt = "> build app\n⠋ Working..."

    # t=0: first running notice
    _, r0 = proc.process(_snap(1, running_txt, "h1"), now=0.0)
    assert r0 is not None and r0.kind == "running" and r0.replace_status is True

    # t=10: within heartbeat & throttle -> silent
    _, r1 = proc.process(_snap(1, running_txt, "h1"), now=10.0)
    assert r1 is None

    # t=31: heartbeat due -> edits running status with elapsed time and clock
    _, r2 = proc.process(_snap(1, running_txt, "h1"), now=31.0)
    assert r2 is not None and r2.kind == "running" and r2.replace_status is True
    msg_hb = format_report(r2)
    assert "31 detik" in msg_hb
    assert r2.updated_at_label in msg_hb
    assert "SEDANG BEKERJA" in msg_hb

    # t=121: unchanged snapshot >= 120s -> EXACTLY ONE stall warning (separate ping!)
    _, r_stall = proc.process(_snap(1, running_txt, "h1"), now=121.0)
    assert r_stall is not None and r_stall.kind == "stalled" and r_stall.replace_status is False
    msg_stall = format_report(r_stall)
    assert msg_stall.startswith("<b>⚠️ BELUM ADA PROGRES</b>")
    assert "2 menit 1 detik" in msg_stall
    assert "build app" in msg_stall
    assert "/ctrl_c" in msg_stall

    # t=130: still unchanged -> must NOT spam second stall warning
    _, r_dup = proc.process(_snap(1, running_txt, "h1"), now=130.0)
    assert r_dup is None

    # t=140: genuine progress resumes -> stall flag resets; new stall after +120s warns once again
    _, r_prog = proc.process(_snap(1, "> build app\n● Ran (step 2)\n⠙ Working step 2", "h2"), now=140.0)
    assert r_prog is not None and r_prog.kind == "running"
    _, r_stall2 = proc.process(_snap(1, "> build app\n● Ran (step 2)\n⠙ Working step 2", "h2"), now=261.0)
    assert r_stall2 is not None and r_stall2.kind == "stalled"


def test_format_duration_human_readable():
    assert _fmt_duration(9) == "9 detik"
    assert _fmt_duration(16.6) == "16,6 detik"
    assert _fmt_duration(60) == "1 menit"
    assert _fmt_duration(130) == "2 menit 10 detik"
    assert _fmt_duration(3900) == "1 jam 5 menit"


def test_healthcheck_url_validation_and_redaction():
    assert is_valid_healthcheck_url("https://hc-ping.com/secret-uuid-1234") is True
    assert is_valid_healthcheck_url("http://uptime.local:3001/api/push/abc") is True
    assert is_valid_healthcheck_url("") is False
    assert is_valid_healthcheck_url("ftp://example.com/x") is False
    assert is_valid_healthcheck_url("not-a-url") is False

    redacted = safe_url_label("https://hc-ping.com/secret-uuid-1234?token=xyz")
    assert "secret-uuid-1234" not in redacted
    assert "token=xyz" not in redacted
    assert redacted == "https://hc-ping.com/[REDACTED]"


@pytest.mark.asyncio
async def test_healthcheck_pinger_lifecycle_and_disabled_mode():
    calls: list[str] = []

    async def fake_send(url: str, timeout: float) -> bool:
        calls.append(url)
        return True

    # Disabled when empty
    off = HealthcheckPinger(url="", sender=fake_send)
    assert off.enabled is False
    assert off.start() is False
    await off.stop()
    assert calls == []

    # Invalid URL rejected
    bad = HealthcheckPinger(url="javascript:alert(1)", sender=fake_send)
    assert bad.start() is False

    # Valid URL pings immediately and stops cleanly
    on = HealthcheckPinger(url="https://hc-ping.com/test-id", interval_seconds=60.0, sender=fake_send)
    assert on.start() is True
    await asyncio.sleep(0.05)
    await on.stop()
    assert calls == ["https://hc-ping.com/test-id"]


def test_config_loads_stall_heartbeat_and_healthcheck(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("BOT_TOKEN", "123:ABC")
    monkeypatch.setenv("ALLOWED_USER_ID", "111")
    monkeypatch.setenv("ALLOWED_CHAT_ID", "-100222")
    monkeypatch.setenv("STALL_WARNING_SECONDS", "180")
    monkeypatch.setenv("HEARTBEAT_INTERVAL_SECONDS", "45")
    monkeypatch.setenv("HEALTHCHECK_URL", "https://hc-ping.com/abc")
    monkeypatch.setenv("HEALTHCHECK_INTERVAL_SECONDS", "5")  # clamped to >= 15
    cfg = Config.from_env(env_file=str(tmp_path / "missing.env"))
    assert cfg.stall_warning_seconds == 180.0
    assert cfg.heartbeat_interval_seconds == 45.0
    assert cfg.healthcheck_url == "https://hc-ping.com/abc"
    assert cfg.healthcheck_interval_seconds == 15.0
