import asyncio

import pytest

from tg_orchestrator.tmux_manager import TmuxManager, CommandResult


class FakeProc:
    def __init__(self, returncode=0, stdout=b"", stderr=b""):
        self.returncode = returncode
        self._stdout = stdout
        self._stderr = stderr
        self.killed = False

    async def communicate(self):
        return self._stdout, self._stderr

    def kill(self):
        self.killed = True


@pytest.mark.asyncio
async def test_session_creation_and_deletion(monkeypatch):
    calls = []

    async def fake_exec(*args, **kwargs):
        calls.append(args)
        # args[0] is tmux, args[1] is command
        if args[1] == "has-session":
            return FakeProc(returncode=1)
        return FakeProc(returncode=0, stdout=b"")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    mgr = TmuxManager(tmux_bin="tmux", session_prefix="tgorch")

    name = mgr.make_session_name(42)
    assert name == "tgorch_42"
    assert mgr.owns_session(name) is True
    assert mgr.owns_session("other_42") is False

    res = await mgr.create_session(name, "/tmp")
    assert res.ok
    assert calls[-1][1:5] == ("new-session", "-d", "-s", "tgorch_42")

    res2 = await mgr.kill_session(name)
    assert res2.ok
    assert calls[-1][1:4] == ("kill-session", "-t", "tgorch_42")


@pytest.mark.asyncio
async def test_refuses_to_kill_non_owned_session(monkeypatch):
    async def fake_exec(*args, **kwargs):
        raise AssertionError("should not be called")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    mgr = TmuxManager(tmux_bin="tmux", session_prefix="tgorch")
    res = await mgr.kill_session("random_session")
    assert not res.ok
    assert "non-owned" in res.stderr.lower()


@pytest.mark.asyncio
async def test_send_ctrl_c_targets_session(monkeypatch):
    calls = []

    async def fake_exec(*args, **kwargs):
        calls.append(args)
        return FakeProc(returncode=0)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    mgr = TmuxManager(tmux_bin="tmux", session_prefix="tgorch")
    res = await mgr.send_ctrl_c("tgorch_7")
    assert res.ok
    assert calls[0][1:] == ("send-keys", "-t", "tgorch_7", "C-c")
