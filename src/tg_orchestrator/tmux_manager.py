"""Tmux session lifecycle and terminal operations."""

from __future__ import annotations

import asyncio
import re
import shutil
from dataclasses import dataclass


ANSI_RE = re.compile(
    r"""
    \x1B  # ESC
    (?:
        [@-Z\\-_]
    |
        \[
        [0-?]*  # Parameter bytes
        [ -/]*  # Intermediate bytes
        [@-~]   # Final byte
    |
        \]
        .*?
        (?:\x07|\x1B\\)
    |
        P.*?(?:\x07|\x1B\\)
    )
    """,
    re.VERBOSE | re.DOTALL,
)


def strip_ansi(text: str) -> str:
    cleaned = ANSI_RE.sub("", text)
    # Also remove carriage returns that clutter Telegram output.
    cleaned = cleaned.replace("\r\n", "\n").replace("\r", "\n")
    # Trim excessive trailing blank lines.
    return cleaned.rstrip()


@dataclass(slots=True)
class CommandResult:
    returncode: int
    stdout: str
    stderr: str

    @property
    def ok(self) -> bool:
        return self.returncode == 0


class TmuxManager:
    def __init__(self, tmux_bin: str = "tmux", session_prefix: str = "tgorch") -> None:
        self.tmux_bin = tmux_bin
        self.session_prefix = session_prefix

    async def _run(self, *args: str, timeout: float = 10.0) -> CommandResult:
        proc = await asyncio.create_subprocess_exec(
            self.tmux_bin,
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            if proc.returncode is None:
                proc.kill()
                await proc.communicate()
            return CommandResult(returncode=124, stdout="", stderr=f"tmux command timed out: {' '.join(args)}")
        except asyncio.CancelledError:
            if proc.returncode is None:
                proc.kill()
                try:
                    await proc.communicate()
                except Exception:
                    pass
            raise
        return CommandResult(
            returncode=proc.returncode or 0,
            stdout=(stdout_b or b"").decode("utf-8", errors="replace"),
            stderr=(stderr_b or b"").decode("utf-8", errors="replace"),
        )

    def is_available(self) -> bool:
        return shutil.which(self.tmux_bin) is not None

    def owns_session(self, session_name: str) -> bool:
        return session_name.startswith(f"{self.session_prefix}_")

    def make_session_name(self, topic_id: int) -> str:
        # Topic IDs are unique within a chat; prefix prevents collisions with unrelated sessions.
        return f"{self.session_prefix}_{topic_id}"

    def is_session_for_topic(self, session_name: str, topic_id: int) -> bool:
        """Strictly verify ownership and exact 1:1 binding between topic_id and session_name."""
        return (
            isinstance(topic_id, int)
            and not isinstance(topic_id, bool)
            and topic_id > 0
            and self.owns_session(session_name)
            and session_name == self.make_session_name(topic_id)
        )

    async def session_exists(self, session_name: str) -> bool:
        res = await self._run("has-session", "-t", session_name)
        return res.ok

    async def create_session(self, session_name: str, workdir: str) -> CommandResult:
        if not self.owns_session(session_name):
            return CommandResult(1, "", "Refusing to create non-owned session name")
        # Start detached session in requested directory.
        return await self._run("new-session", "-d", "-s", session_name, "-c", workdir)

    async def kill_session(self, session_name: str) -> CommandResult:
        if not self.owns_session(session_name):
            return CommandResult(1, "", "Refusing to kill non-owned tmux session")
        return await self._run("kill-session", "-t", session_name)

    async def send_text(self, session_name: str, text: str, enter: bool = True) -> CommandResult:
        if not self.owns_session(session_name):
            return CommandResult(1, "", "Refusing to send text to non-owned tmux session")
        # Use -l to send literal text. Then optionally send Enter.
        # For multiline input, send each line? tmux send-keys -l preserves newlines poorly;
        # we send the text as-is and then Enter. For multiline we split and send.
        if "\n" in text:
            # Send lines one by one with literal newlines via Enter between them.
            lines = text.split("\n")
            for i, line in enumerate(lines):
                res = await self._run("send-keys", "-t", session_name, "-l", "--", line)
                if not res.ok:
                    return res
                # Send Enter between lines and after the last line when requested.
                if i < len(lines) - 1 or enter:
                    res2 = await self._run("send-keys", "-t", session_name, "Enter")
                    if not res2.ok:
                        return res2
            return CommandResult(0, "", "")
        res = await self._run("send-keys", "-t", session_name, "-l", "--", text)
        if not res.ok:
            return res
        if enter:
            return await self._run("send-keys", "-t", session_name, "Enter")
        return res

    async def send_ctrl_c(self, session_name: str) -> CommandResult:
        if not self.owns_session(session_name):
            return CommandResult(1, "", "Refusing to send Ctrl+C to non-owned tmux session")
        return await self._run("send-keys", "-t", session_name, "C-c")

    async def send_key(self, session_name: str, key: str) -> CommandResult:
        if not self.owns_session(session_name):
            return CommandResult(1, "", "Refusing to send key to non-owned tmux session")
        return await self._run("send-keys", "-t", session_name, key)

    async def capture_output(self, session_name: str, lines: int = 200) -> str:
        if not self.owns_session(session_name):
            return ""
        # Capture visible pane plus scrollback.
        start = f"-{max(10, lines)}"
        res = await self._run("capture-pane", "-t", session_name, "-p", "-S", start)
        if not res.ok:
            return ""
        return strip_ansi(res.stdout)

    async def list_sessions(self) -> list[str]:
        res = await self._run("list-sessions", "-F", "#{session_name}")
        if not res.ok:
            return []
        return [line.strip() for line in res.stdout.splitlines() if line.strip()]

    async def list_owned_sessions(self) -> list[str]:
        return [s for s in await self.list_sessions() if self.owns_session(s)]

    async def pane_command(self, session_name: str) -> str:
        if not self.owns_session(session_name):
            return ""
        res = await self._run("list-panes", "-t", session_name, "-F", "#{pane_current_command}")
        if not res.ok:
            return ""
        return res.stdout.splitlines()[0].strip() if res.stdout.splitlines() else ""

    async def pane_path(self, session_name: str) -> str:
        """Return the active pane's current working directory inside an owned tmux session."""
        if not self.owns_session(session_name):
            return ""
        res = await self._run("list-panes", "-t", session_name, "-F", "#{pane_current_path}")
        if not res.ok:
            return ""
        return res.stdout.splitlines()[0].strip() if res.stdout.splitlines() else ""

    async def respawn_pane(self, session_name: str, workdir: str) -> CommandResult:
        if not self.owns_session(session_name):
            return CommandResult(1, "", "Refusing to respawn non-owned tmux pane")
        return await self._run("respawn-pane", "-k", "-t", session_name, "-c", workdir)
