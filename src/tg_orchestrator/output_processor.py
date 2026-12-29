"""Layer 3: Per-topic output buffering, turn accumulation, and deduplication."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import datetime

from .cli_output_parser import ParsedTurn, parse_cli_output
from .terminal_observer import TerminalSnapshot


def _clock_label() -> str:
    return datetime.now().strftime("%H:%M")


def _fp(kind: str, cli: str, prompt: str, body: str, errors: list[str]) -> str:
    # Fingerprint on semantic outcome (kind/cli/body/errors) so a prompt scrolling
    # off-screen after reset_turn() never causes duplicate final delivery.
    key_body = body.strip() or prompt.strip()
    payload = "|".join([kind, cli, key_body, "\n".join(errors)])
    return hashlib.sha256(payload.encode("utf-8", errors="replace")).hexdigest()[:16]


def _modal_key(body: str) -> str:
    """Stable identifier for an open modal panel (ignores ticking countdown lines)."""
    for line in body.splitlines():
        s = line.strip()
        if s:
            return s[:80].lower()
    return ""


def _merge_unique(target: list[str], incoming: list[str]) -> None:
    seen = set(target)
    for item in incoming:
        if item and item not in seen:
            seen.add(item)
            target.append(item)


@dataclass(slots=True)
class ProcessedReport:
    kind: str  # success | failed | waiting | running | stalled | interrupted | exited
    cli: str
    title: str = ""
    final_response: str = ""
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    approval_prompt: str = ""
    changed_files: list[str] = field(default_factory=list)
    test_results: list[str] = field(default_factory=list)
    build_results: list[str] = field(default_factory=list)
    tool_count: int = 0
    last_known: str = ""
    fingerprint: str = ""
    workdir: str = ""
    replace_status: bool = False
    modal_hint: bool = False
    elapsed_seconds: float = 0.0
    stalled_seconds: float = 0.0
    updated_at_label: str = ""
    project: str = ""
    locations: list[str] = field(default_factory=list)
    error_summary: str = ""
    duration_seconds: float = 0.0
    is_implementation: bool = False
    verified: bool = False


@dataclass(slots=True)
class TopicOutputBuffer:
    topic_id: int
    in_flight: bool = False
    current_prompt: str = ""
    awaiting_command: str = ""
    tool_calls: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    changed_files: list[str] = field(default_factory=list)
    test_results: list[str] = field(default_factory=list)
    build_results: list[str] = field(default_factory=list)
    last_delivered_fingerprint: str = ""
    last_modal_key: str = ""
    last_running_fingerprint: str = ""
    last_running_sent_at: float = -1.0
    running_started_at: float = -1.0
    last_progress_hash: str = ""
    last_progress_at: float = -1.0
    last_heartbeat_at: float = -1.0
    stall_warned: bool = False
    status_message_id: int | None = None
    last_status: str = "idle"
    retry_failures: int = 0
    retry_after: float = 0.0
    abandoned_fingerprint: str = ""

    def reset_turn(self) -> None:
        self.in_flight = False
        self.current_prompt = ""
        self.tool_calls.clear()
        self.errors.clear()
        self.warnings.clear()
        self.changed_files.clear()
        self.test_results.clear()
        self.build_results.clear()
        self.last_running_fingerprint = ""
        self.running_started_at = -1.0
        self.last_progress_hash = ""
        self.last_progress_at = -1.0
        self.last_heartbeat_at = -1.0
        self.stall_warned = False


class OutputProcessor:
    """Processes internal TerminalSnapshots into deduplicated user-facing reports."""

    def __init__(
        self,
        running_interval_seconds: float = 12.0,
        heartbeat_interval_seconds: float = 30.0,
        stall_warning_seconds: float = 300.0,
    ) -> None:
        self._buffers: dict[int, TopicOutputBuffer] = {}
        self.running_interval_seconds = running_interval_seconds
        self.heartbeat_interval_seconds = heartbeat_interval_seconds
        self.stall_warning_seconds = stall_warning_seconds

    def buffer_for(self, topic_id: int) -> TopicOutputBuffer:
        buf = self._buffers.get(topic_id)
        if buf is None:
            buf = TopicOutputBuffer(topic_id=topic_id)
            self._buffers[topic_id] = buf
        return buf

    def clear_topic(self, topic_id: int) -> None:
        self._buffers.pop(topic_id, None)

    def expect_command(self, topic_id: int, command: str) -> None:
        """Mark that the user explicitly invoked a CLI slash command and expects its output."""
        buf = self.buffer_for(topic_id)
        buf.awaiting_command = command.strip()
        buf.in_flight = True
        buf.last_delivered_fingerprint = ""
        buf.last_modal_key = ""
        buf.retry_failures = 0
        buf.retry_after = 0.0
        buf.abandoned_fingerprint = ""

    def record_delivery_failure(self, topic_id: int, fingerprint: str, now: float, max_retries: int = 2) -> None:
        """Exponential backoff on transient Telegram delivery failures to avoid flooding API."""
        buf = self.buffer_for(topic_id)
        buf.retry_failures += 1
        if buf.retry_failures >= max_retries:
            buf.abandoned_fingerprint = fingerprint
            buf.retry_after = now + 60.0
        else:
            buf.retry_after = now + 10.0 * buf.retry_failures

    def seed_delivered(self, topic_id: int, fingerprint: str, status: str = "idle") -> None:
        buf = self.buffer_for(topic_id)
        if fingerprint:
            buf.last_delivered_fingerprint = fingerprint
        buf.last_status = status

    def _accumulate(self, buf: TopicOutputBuffer, turn: ParsedTurn) -> None:
        if turn.user_prompt and turn.user_prompt != buf.current_prompt:
            if not buf.in_flight and buf.last_status in {"idle", "waiting", "completed", "failed", "interrupted"}:
                buf.reset_turn()
            buf.current_prompt = turn.user_prompt
        _merge_unique(buf.tool_calls, turn.tool_calls)
        _merge_unique(buf.errors, turn.errors)
        _merge_unique(buf.warnings, turn.warnings)
        _merge_unique(buf.changed_files, turn.changed_files)
        _merge_unique(buf.test_results, turn.test_results)
        _merge_unique(buf.build_results, turn.build_results)

    def process(
        self,
        snapshot: TerminalSnapshot,
        *,
        previous_status: str = "idle",
        pending_interrupt: bool = False,
        known_cli_running: bool = True,
        now: float = 0.0,
        stable_required: int = 1,
        project: str = "",
    ) -> tuple[ParsedTurn, ProcessedReport | None]:
        """Interpret a snapshot and return (parsed_turn, optional_report_to_send)."""
        buf = self.buffer_for(snapshot.topic_id)
        if not project and snapshot.pane_path:
            project = snapshot.pane_path.rstrip("/").rsplit("/", 1)[-1]
        turn = parse_cli_output(
            snapshot.mode,
            snapshot.clean_text,
            snapshot.pane_command,
            previous_status=previous_status,
            pending_interrupt=pending_interrupt,
            known_cli_running=known_cli_running,
        )
        self._accumulate(buf, turn)

        if turn.state == "exited":
            fp = _fp("exited", turn.cli, buf.current_prompt, turn.note, buf.errors)
            buf.last_status = "exited"
            if fp == buf.last_delivered_fingerprint:
                return turn, None
            report = ProcessedReport(
                kind="exited",
                cli=turn.cli,
                title=buf.current_prompt,
                errors=list(buf.errors),
                last_known=buf.current_prompt,
                fingerprint=fp,
                workdir=snapshot.pane_path,
            )
            buf.reset_turn()
            return turn, report

        if turn.state == "waiting_input":
            body = turn.approval_prompt or turn.assistant_final or "Input atau konfirmasi diperlukan."
            fp = _fp("waiting", turn.cli, buf.current_prompt, body, [])
            buf.last_status = "waiting"
            if fp == buf.last_delivered_fingerprint:
                return turn, None
            return turn, ProcessedReport(
                kind="waiting",
                cli=turn.cli,
                title=buf.current_prompt,
                approval_prompt=body,
                fingerprint=fp,
                workdir=snapshot.pane_path,
                project=project,
            )

        if turn.state == "running":
            buf.in_flight = True
            buf.last_status = "running"
            if buf.running_started_at < 0.0:
                buf.running_started_at = now
                buf.last_progress_at = now
                buf.last_progress_hash = snapshot.snapshot_hash
                buf.stall_warned = False
            elif snapshot.snapshot_hash != buf.last_progress_hash:
                buf.last_progress_hash = snapshot.snapshot_hash
                buf.last_progress_at = now
                buf.stall_warned = False

            elapsed = max(0.0, now - buf.running_started_at)
            stalled_for = max(0.0, now - buf.last_progress_at)
            if (
                not buf.stall_warned
                and self.stall_warning_seconds > 0
                and stalled_for >= self.stall_warning_seconds
            ):
                buf.stall_warned = True
                buf.last_heartbeat_at = now
                sfp = _fp("stalled", turn.cli, buf.current_prompt, f"{int(stalled_for // 60)}m", [])
                return turn, ProcessedReport(
                    kind="stalled",
                    cli=turn.cli,
                    title=buf.current_prompt,
                    tool_count=len(buf.tool_calls),
                    fingerprint=sfp,
                    workdir=snapshot.pane_path,
                    elapsed_seconds=elapsed,
                    stalled_seconds=stalled_for,
                    updated_at_label=_clock_label(),
                    project=project,
                )

            rfp = _fp("running", turn.cli, buf.current_prompt, str(len(buf.tool_calls)), [])
            first_running = buf.last_running_sent_at < 0.0
            progress_due = rfp != buf.last_running_fingerprint and (
                now - buf.last_running_sent_at >= self.running_interval_seconds
            )
            heartbeat_due = (
                self.heartbeat_interval_seconds > 0
                and buf.last_heartbeat_at >= 0.0
                and now - buf.last_heartbeat_at >= self.heartbeat_interval_seconds
            )
            if not (first_running or progress_due or heartbeat_due):
                return turn, None
            buf.last_running_fingerprint = rfp
            buf.last_running_sent_at = now
            buf.last_heartbeat_at = now
            return turn, ProcessedReport(
                kind="running",
                cli=turn.cli,
                title=buf.current_prompt,
                tool_count=len(buf.tool_calls),
                fingerprint=rfp,
                workdir=snapshot.pane_path,
                replace_status=True,
                elapsed_seconds=elapsed,
                updated_at_label=_clock_label(),
                project=project,
            )

        if turn.state == "interrupted":
            last_known = buf.current_prompt or turn.user_prompt
            fp = _fp("interrupted", turn.cli, last_known, turn.assistant_final, [])
            buf.last_status = "interrupted"
            if fp == buf.last_delivered_fingerprint:
                buf.reset_turn()
                return turn, None
            report = ProcessedReport(
                kind="interrupted",
                cli=turn.cli,
                title=last_known,
                last_known=last_known,
                final_response=turn.assistant_final,
                fingerprint=fp,
                workdir=snapshot.pane_path,
            )
            buf.reset_turn()
            return turn, report

        if turn.state == "failed":
            if snapshot.stable_count < stable_required and not turn.errors:
                return turn, None
            body = turn.assistant_final
            fp = _fp("failed", turn.cli, buf.current_prompt, body, buf.errors)
            buf.last_status = "failed"
            if fp == buf.last_delivered_fingerprint:
                buf.reset_turn()
                return turn, None
            eff_duration = turn.duration_seconds or (
                max(0.0, now - buf.running_started_at) if buf.running_started_at >= 0.0 else 0.0
            )
            report = ProcessedReport(
                kind="failed",
                cli=turn.cli,
                title=buf.current_prompt,
                final_response=body,
                errors=list(buf.errors),
                warnings=list(buf.warnings),
                changed_files=list(buf.changed_files),
                test_results=list(buf.test_results),
                build_results=list(buf.build_results),
                tool_count=len(buf.tool_calls),
                fingerprint=fp,
                workdir=snapshot.pane_path,
                project=project,
                locations=list(turn.locations),
                error_summary=turn.error_summary,
                duration_seconds=eff_duration,
            )
            buf.reset_turn()
            return turn, report

        if turn.state == "completed":
            if snapshot.stable_count < stable_required:
                return turn, None
            body = turn.assistant_final
            if not body and not buf.errors and not buf.test_results and not buf.build_results and not buf.changed_files:
                buf.last_status = "waiting" if turn.cli != "SHELL" else "idle"
                buf.last_modal_key = ""
                buf.reset_turn()
                return turn, None

            is_modal = turn.note == "modal_panel"
            if is_modal:
                mkey = _modal_key(body)
                # Suppress repeated emissions while the same modal panel stays open
                # (even when countdown timers inside it tick every minute!).
                if mkey and mkey == buf.last_modal_key and not buf.awaiting_command:
                    buf.last_status = "waiting" if turn.cli != "SHELL" else "idle"
                    return turn, None
                buf.last_modal_key = mkey
            else:
                buf.last_modal_key = ""

            effective_title = buf.current_prompt or buf.awaiting_command
            fp = _fp("success", turn.cli, effective_title, body, buf.errors)
            buf.last_status = "waiting" if turn.cli != "SHELL" else "idle"
            if fp == buf.last_delivered_fingerprint or fp == buf.abandoned_fingerprint:
                buf.awaiting_command = ""
                buf.reset_turn()
                return turn, None
            if buf.retry_after > now:
                return turn, None
            eff_duration = turn.duration_seconds or (
                max(0.0, now - buf.running_started_at) if buf.running_started_at >= 0.0 else 0.0
            )
            is_impl = bool(buf.changed_files or buf.test_results or buf.build_results)
            is_verified = bool(
                buf.test_results
                or buf.build_results
                or re.search(r"(?i)(berhasil|sudah dibuat|sudah dihapus|terverifikasi|passed|succeeded)", body)
            )
            report = ProcessedReport(
                kind="success",
                cli=turn.cli,
                title=effective_title,
                final_response=body,
                errors=list(buf.errors),
                warnings=list(buf.warnings),
                changed_files=list(buf.changed_files),
                test_results=list(buf.test_results),
                build_results=list(buf.build_results),
                tool_count=len(buf.tool_calls),
                fingerprint=fp,
                workdir=snapshot.pane_path,
                modal_hint=is_modal,
                project=project,
                locations=list(turn.locations),
                duration_seconds=eff_duration,
                is_implementation=is_impl,
                verified=is_verified,
            )
            buf.awaiting_command = ""
            buf.reset_turn()
            return turn, report

        # initializing / idle: suppress completely (no raw startup banners or bare prompts).
        buf.last_modal_key = ""
        buf.last_status = "idle" if turn.cli == "SHELL" else "waiting"
        return turn, None

    def mark_delivered(self, topic_id: int, fingerprint: str) -> None:
        buf = self.buffer_for(topic_id)
        if fingerprint:
            buf.last_delivered_fingerprint = fingerprint
        buf.retry_failures = 0
        buf.retry_after = 0.0
        buf.abandoned_fingerprint = ""
