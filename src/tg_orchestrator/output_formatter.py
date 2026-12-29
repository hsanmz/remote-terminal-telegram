"""Layer 4: Mobile-first plain-text Telegram notification formatter."""

from __future__ import annotations

import textwrap

from .output_processor import ProcessedReport


def _clean_bubble_body(text: str) -> str:
    """Remove uniform leading TUI margin while preserving relative/code indentation."""
    raw = (text or "").strip("\n")
    if not raw:
        return ""
    dedented = textwrap.dedent(raw).strip()
    return dedented


def _short_title(title: str, limit: int = 64) -> str:
    clean = " ".join((title or "").split())
    if len(clean) > limit:
        return clean[: limit - 1].rstrip() + "…"
    return clean


def _fmt_duration(seconds: float) -> str:
    total = max(0, int(seconds))
    if total < 60:
        return f"{total}s"
    mins, secs = divmod(total, 60)
    if mins < 60:
        return f"{mins}m {secs}s" if secs else f"{mins}m"
    hrs, rem_mins = divmod(mins, 60)
    return f"{hrs}h {rem_mins}m" if rem_mins else f"{hrs}h"


def _compact_list(label: str, items: list[str], limit: int = 6) -> list[str]:
    if not items:
        return []
    if len(items) == 1:
        return [f"{label}: {items[0]}"]
    lines = [f"{label}:"]
    for item in items[:limit]:
        lines.append(f"• {item}")
    if len(items) > limit:
        lines.append(f"• +{len(items) - limit} lainnya")
    return lines


def format_report(report: ProcessedReport) -> str:
    """Format a ProcessedReport as a short, clean, mobile-friendly Telegram notification.

    Plain text is intentional: code indentation, errors, and fenced blocks stay intact
    with zero HTML parse errors. No decorative borders or CLI chrome are included.
    """
    title = _short_title(report.title)
    head_suffix = f" · {title}" if title else ""

    if report.kind == "running":
        parts = [f"⏳ {report.cli} lagi jalan"]
        if report.tool_count > 0:
            parts.append(f"{report.tool_count} langkah")
        if report.elapsed_seconds >= 1.0:
            parts.append(_fmt_duration(report.elapsed_seconds))
        if report.updated_at_label:
            parts.append(report.updated_at_label)
        header = " · ".join(parts)
        return f"{header}\n{title}" if title else header

    if report.kind == "stalled":
        dur = _fmt_duration(report.stalled_seconds)
        lines = [f"⚠️ {report.cli} belum ada progres {dur}"]
        if title:
            lines.append(f"Terakhir: {title}")
        lines.append("Cek /status atau hentikan dengan /ctrl_c.")
        return "\n".join(lines)

    if report.kind == "waiting":
        lines = [f"✋ {report.cli} butuh input"]
        prompt = report.approval_prompt.strip()
        if prompt:
            lines.append(prompt)
        lines.append("")
        lines.append("Balas langsung · /esc · /ctrl_c")
        return "\n".join(lines).strip()

    if report.kind == "interrupted":
        lines = [f"⏹️ {report.cli} dihentikan"]
        if report.last_known:
            lines.append(f"Terakhir: {_short_title(report.last_known, 100)} (belum selesai)")
        else:
            lines.append("Belum selesai.")
        return "\n".join(lines).strip()

    if report.kind == "exited":
        lines = [f"🔌 Sesi {report.cli} berakhir"]
        if report.last_known:
            lines.append(f"Terakhir: {_short_title(report.last_known, 100)}")
        if report.errors:
            lines.extend(_compact_list("Error", report.errors, limit=4))
        return "\n".join(lines).strip()

    if report.kind == "failed":
        lines = [f"❌ {report.cli} gagal{head_suffix}"]
        if report.final_response.strip():
            lines.append("")
            lines.append(_clean_bubble_body(report.final_response))
        if report.errors:
            extra_errors = [e for e in report.errors if e not in report.final_response]
            if extra_errors:
                lines.append("")
                lines.extend(_compact_list("Error", extra_errors, limit=5))
        if report.warnings:
            lines.append("")
            lines.extend(_compact_list("Warning", report.warnings, limit=3))
        if report.changed_files:
            lines.append("")
            lines.extend(_compact_list("File berubah", report.changed_files, limit=8))
        return "\n".join(lines).strip()

    # Modal panel output from interactive CLI slash commands (e.g. /context, /diff, /help).
    if report.kind == "success" and report.modal_hint:
        lines = [f"📋 {report.cli}{head_suffix}"]
        if report.final_response.strip():
            lines.append("")
            lines.append(_clean_bubble_body(report.final_response))
        lines.append("")
        lines.append("Tutup panel: /esc")
        return "\n".join(lines).strip()

    # kind == "success"
    lines = [f"✅ {report.cli} selesai{head_suffix}"]
    if report.final_response.strip():
        lines.append("")
        lines.append(report.final_response.strip())
    meta: list[str] = []
    meta.extend(_compact_list("📄 File", report.changed_files, limit=8))
    meta.extend(_compact_list("🧪 Test", report.test_results, limit=4))
    meta.extend(_compact_list("🔨 Build", report.build_results, limit=4))
    meta.extend(_compact_list("⚠️ Warning", report.warnings, limit=3))
    meta.extend(_compact_list("Error", report.errors, limit=3))
    if meta:
        lines.append("")
        lines.extend(meta)
    if report.modal_hint:
        lines.append("")
        lines.append("Tutup panel: /esc")
    return "\n".join(lines).strip()
