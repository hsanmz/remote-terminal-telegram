"""Layer 4: Unified professional Telegram HTML notification formatter.

All four providers (OpenCode, Agy, Codex, Shell) produce notifications using
this single standard. All dynamic text is HTML-escaped safely. No decorative
TUI borders, banners, internal reasoning, or fabricated claims are emitted.
"""

from __future__ import annotations

import html
import re
import textwrap

from .output_processor import ProcessedReport

PROVIDER_LABELS: dict[str, str] = {
    "OPENCODE": "OpenCode",
    "AGY": "Agy",
    "CODEX": "Codex",
    "SHELL": "Shell",
}

_BACKTICK_SPAN_RE = re.compile(r"`([^`\n]+)`")
_FENCE_BLOCK_RE = re.compile(r"```([a-zA-Z0-9_+-]*)\n(.*?)```", re.DOTALL)


def provider_label(cli: str) -> str:
    return PROVIDER_LABELS.get((cli or "").upper(), (cli or "CLI").capitalize())


def _short_title(title: str, limit: int = 64) -> str:
    clean = " ".join((title or "").split())
    if len(clean) > limit:
        return clean[: limit - 1].rstrip() + "…"
    return clean


def _fmt_duration(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    if seconds > 0 and seconds < 60:
        # Preserve tenths for concise sub-minute CLI durations like 16.6s.
        if abs(seconds - round(seconds)) >= 0.05:
            return f"{seconds:.1f}".replace(".", ",") + " detik"
        return f"{max(1, total)} detik"
    if total < 60:
        return f"{total} detik"
    mins, secs = divmod(total, 60)
    if mins < 60:
        return f"{mins} menit {secs} detik" if secs else f"{mins} menit"
    hrs, rem_mins = divmod(mins, 60)
    return f"{hrs} jam {rem_mins} menit" if rem_mins else f"{hrs} jam"


def _fmt_duration_compact(seconds: float) -> str:
    total = max(0, int(seconds))
    if total < 60:
        return f"{total}s"
    mins, secs = divmod(total, 60)
    if mins < 60:
        return f"{mins}m {secs}s" if secs else f"{mins}m"
    hrs, rem_mins = divmod(mins, 60)
    return f"{hrs}h {rem_mins}m" if rem_mins else f"{hrs}h"


def _escape_with_inline_code(text: str) -> str:
    """Escape HTML safely while converting `inline code` spans to <code>...</code>."""
    parts: list[str] = []
    pos = 0
    for m in _BACKTICK_SPAN_RE.finditer(text):
        parts.append(html.escape(text[pos : m.start()]))
        parts.append(f"<code>{html.escape(m.group(1))}</code>")
        pos = m.end()
    parts.append(html.escape(text[pos:]))
    return "".join(parts)


def _render_body_html(text: str) -> str:
    """Dedent TUI left margin, escape HTML safely, and preserve code fences."""
    raw = (text or "").strip("\n")
    if not raw:
        return ""
    dedented = textwrap.dedent(raw).strip()
    out: list[str] = []
    pos = 0
    for m in _FENCE_BLOCK_RE.finditer(dedented):
        before = dedented[pos : m.start()]
        if before:
            out.append(_escape_with_inline_code(before))
        code = html.escape(m.group(2).rstrip("\n"))
        out.append(f"<pre>{code}</pre>")
        pos = m.end()
    tail = dedented[pos:]
    if tail:
        out.append(_escape_with_inline_code(tail))
    return "".join(out)


def _bullet_lines(header: str, items: list[str], *, limit: int = 8, as_code: bool = False) -> list[str]:
    if not items:
        return []
    lines = [f"<b>{html.escape(header)}</b>"]
    for item in items[:limit]:
        rendered = f"<code>{html.escape(item)}</code>" if as_code else _escape_with_inline_code(item)
        lines.append(f"• {rendered}")
    if len(items) > limit:
        lines.append(f"• <i>+{len(items) - limit} lainnya</i>")
    return lines


def _meta_footer(report: ProcessedReport, *, status: str = "", include_duration: bool = True) -> list[str]:
    lines: list[str] = []
    if status:
        lines.append(f"Status: {html.escape(status)}")
    lines.append(f"Provider: {html.escape(provider_label(report.cli))}")
    if report.project:
        lines.append(f"Project: <code>{html.escape(report.project)}</code>")
    if include_duration and report.duration_seconds >= 0.1:
        lines.append(f"Durasi: {html.escape(_fmt_duration(report.duration_seconds))}")
    return lines


def format_report(report: ProcessedReport) -> str:
    """Format a ProcessedReport into the unified Telegram HTML notification standard."""
    prov = html.escape(provider_label(report.cli))
    title = _short_title(report.title)

    # E. Sedang berjalan (single edited status bubble)
    if report.kind == "running":
        lines = ["<b>⚙️ SEDANG BEKERJA</b>", "", "Memproses permintaan..."]
        if report.tool_count > 0:
            lines.append(f"Aktivitas: {report.tool_count} langkah selesai")
        lines.append("")
        lines.append(f"Provider: {prov}")
        if report.project:
            lines.append(f"Project: <code>{html.escape(report.project)}</code>")
        if report.elapsed_seconds >= 1.0:
            clock = f" · {html.escape(report.updated_at_label)}" if report.updated_at_label else ""
            lines.append(f"Durasi: {html.escape(_fmt_duration(report.elapsed_seconds))}{clock}")
        return "\n".join(lines)

    # Stall warning (separate ping after extended inactivity)
    if report.kind == "stalled":
        dur = html.escape(_fmt_duration(report.stalled_seconds))
        lines = [
            "<b>⚠️ BELUM ADA PROGRES</b>",
            "",
            f"Tidak ada perubahan selama {dur}.",
        ]
        if title:
            lines.append(f"Aktivitas terakhir: {html.escape(title)}")
        lines.append("")
        lines.append(f"Provider: {prov}")
        if report.project:
            lines.append(f"Project: <code>{html.escape(report.project)}</code>")
        lines.append("<i>Cek /status atau hentikan dengan /ctrl_c.</i>")
        return "\n".join(lines)

    # D. Menunggu input pengguna (approval buttons attached by bot.py)
    if report.kind == "waiting":
        lines = [
            "<b>⏳ MEMBUTUHKAN TINDAKAN</b>",
            "",
            "CLI sedang menunggu persetujuan atau input pengguna.",
        ]
        prompt = report.approval_prompt.strip()
        if prompt:
            lines.append("")
            lines.append("<b>Aktivitas:</b>")
            lines.append(_render_body_html(prompt))
        lines.append("")
        lines.append(f"Provider: {prov}")
        if report.project:
            lines.append(f"Project: <code>{html.escape(report.project)}</code>")
        lines.append("<i>Pilih tombol di bawah atau balas langsung.</i>")
        return "\n".join(lines)

    # F. Dihentikan / dibatalkan
    if report.kind == "interrupted":
        lines = [
            "<b>⏹️ PEKERJAAN DIHENTIKAN</b>",
            "",
            "Proses dihentikan sebelum selesai.",
        ]
        if report.last_known:
            lines.append(f"Aktivitas terakhir: {html.escape(_short_title(report.last_known, 100))}")
        lines.append("")
        lines.extend(_meta_footer(report, status="Interrupted", include_duration=False))
        return "\n".join(lines)

    # Sesi keluar
    if report.kind == "exited":
        lines = ["<b>🔌 SESI BERAKHIR</b>", "", "Proses CLI telah keluar dari sesi tmux."]
        if report.errors:
            lines.append("")
            lines.extend(_bullet_lines("Penyebab:", report.errors, limit=3))
        lines.append("")
        lines.extend(_meta_footer(report, status="Exited", include_duration=False))
        return "\n".join(lines)

    # C. Task gagal
    if report.kind == "failed":
        lines = ["<b>❌ PEKERJAAN GAGAL</b>"]
        if title:
            lines.append("")
            lines.append(f"<b>Permintaan:</b> {html.escape(title)}")
        body = _render_body_html(report.final_response)
        if body:
            lines.append("")
            lines.append(body)
        cause = (report.error_summary or "").strip()
        if cause and cause not in (report.final_response or ""):
            lines.append("")
            lines.append("<b>Penyebab:</b>")
            lines.append(_escape_with_inline_code(cause))
        elif not body and report.errors:
            lines.append("")
            lines.append("<b>Penyebab:</b>")
            lines.append(_escape_with_inline_code(report.errors[0]))
        if report.changed_files:
            lines.append("")
            lines.extend(_bullet_lines("File (sebagian):", report.changed_files, limit=8, as_code=True))
        if report.warnings:
            lines.append("")
            lines.extend(_bullet_lines("Warning:", report.warnings, limit=3))
        lines.append("")
        lines.extend(_meta_footer(report, status="Gagal"))
        return "\n".join(lines)

    # Interactive CLI modal panel (/context, /diff, /agents, /help, etc.)
    if report.kind == "success" and report.modal_hint:
        cmd_suffix = f" · <code>{html.escape(title)}</code>" if title else ""
        lines = [f"<b>📋 {prov}{cmd_suffix}</b>"]
        body = _render_body_html(report.final_response)
        if body:
            lines.append("")
            lines.append(body)
        lines.append("")
        lines.append("<i>Tutup panel: /esc</i>")
        return "\n".join(lines)

    # A/B. Task / implementasi berhasil
    header = "<b>✅ IMPLEMENTASI SELESAI</b>" if report.is_implementation else "<b>✅ PEKERJAAN SELESAI</b>"
    lines = [header]
    body = _render_body_html(report.final_response)
    if body:
        lines.append("")
        lines.append(body)
    if report.locations and not report.is_implementation:
        loc_block = "\n".join(f"<code>{html.escape(loc)}</code>" for loc in report.locations[:3])
        lines.append("")
        lines.append(f"📁 Lokasi:\n{loc_block}")
    if report.changed_files:
        lines.append("")
        lines.extend(_bullet_lines("File:", report.changed_files, limit=10, as_code=True))
    verif: list[str] = []
    for t in report.test_results[:4]:
        icon = "❌" if re.search(r"(?i)\b(fail|failed|error)\b", t) else "✅"
        verif.append(f"{icon} Test: {html.escape(t)}")
    for b in report.build_results[:4]:
        icon = "❌" if re.search(r"(?i)\b(fail|failed|error)\b", b) else "✅"
        verif.append(f"{icon} Build: {html.escape(b)}")
    if verif:
        lines.append("")
        lines.append("<b>Verifikasi:</b>")
        lines.extend(verif)
    if report.warnings:
        lines.append("")
        lines.extend(_bullet_lines("Warning:", report.warnings, limit=3))
    lines.append("")
    status_text = "Terverifikasi" if report.verified else "Selesai"
    lines.extend(_meta_footer(report, status=status_text))
    return "\n".join(lines)


def split_telegram_html(text: str, limit: int = 3500) -> list[str]:
    """Split an HTML notification safely on newline boundaries without exceeding limit."""
    if limit < 100:
        limit = 100
    if len(text) <= limit:
        return [text] if text else []
    chunks: list[str] = []
    current: list[str] = []
    size = 0
    in_pre = False
    for line in text.splitlines():
        opens = line.count("<pre>") - line.count("</pre>")
        extra = (len(line) + (1 if current else 0) + (6 if in_pre else 0))
        if current and size + extra > limit:
            if in_pre:
                current.append("</pre>")
                chunks.append("\n".join(current).rstrip())
                current = ["<pre>"]
                size = 5
            else:
                chunks.append("\n".join(current).rstrip())
                current = []
                size = 0
        if len(line) > limit:
            if current:
                chunks.append("\n".join(current).rstrip())
                current = []
                size = 0
            for i in range(0, len(line), limit):
                chunks.append(line[i : i + limit])
            continue
        current.append(line)
        size += (1 if len(current) > 1 else 0) + len(line)
        if opens > 0:
            in_pre = True
        elif opens < 0:
            in_pre = False
    if current:
        chunks.append("\n".join(current).rstrip())
    return [c for c in chunks if c]


def strip_html_tags(text: str) -> str:
    """Fallback plain-text renderer if Telegram rejects HTML entities."""
    return html.unescape(re.sub(r"</?(?:b|i|code|pre)>", "", text))
