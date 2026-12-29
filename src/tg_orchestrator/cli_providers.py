"""Real CLI conversation and model discovery for Agy, OpenCode, and Codex."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shlex
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class Conversation:
    cli: str
    id: str
    title: str
    project: str
    activity: str


@dataclass(slots=True)
class ModelOption:
    id: str
    display_name: str


@dataclass(slots=True)
class ModelCatalog:
    models: list[ModelOption]
    current: str | None
    in_place: bool
    note: str


AGY_LIST_RE = re.compile(
    r"^([0-9a-fA-F-]{36})\s+"
    r"(\d+(?:\.\d+)?\s*(?:B|KB|MB|GB|TB|KiB|MiB|GiB)|\S+)\s+"
    r"(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2})\s+"
    r"(\S+)"
    r"(?:\s+(.*))?$"
)


def q(value: str) -> str:
    return shlex.quote(value)


async def _exec(*args: str, cwd: str | None = None, timeout: float = 25.0) -> tuple[int, str, str]:
    proc: asyncio.subprocess.Process | None = None
    try:
        proc = await asyncio.create_subprocess_exec(
            *args,
            cwd=cwd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        return proc.returncode or 0, out_b.decode("utf-8", errors="replace"), err_b.decode("utf-8", errors="replace")
    except asyncio.TimeoutError:
        if proc is not None and proc.returncode is None:
            proc.kill()
            try:
                await proc.communicate()
            except Exception:
                pass
        return 124, "", "command timed out"
    except asyncio.CancelledError:
        if proc is not None and proc.returncode is None:
            proc.kill()
            try:
                await proc.communicate()
            except Exception:
                pass
        raise
    except Exception as exc:
        return 1, "", str(exc)


def _matches(text: str, query: str) -> bool:
    if not query:
        return True
    return query.lower() in text.lower()


def _fmt_epoch_ms(ms: int | float) -> str:
    try:
        return datetime.fromtimestamp(ms / 1000).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return ""


def _fmt_iso(value: str) -> str:
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone().strftime("%Y-%m-%d %H:%M")
    except Exception:
        return value[:16]


def _short_project(path: str) -> str:
    if not path:
        return "unknown"
    normalized = path.replace("\\", "/").strip("/")
    # UNC path from Windows-hosted WSL: wsl.localhost/Ubuntu/home/<user>/...
    parts = normalized.split("/")
    if "home" in parts:
        idx = parts.index("home")
        return "/".join(parts[idx:]) or normalized
    return normalized[-70:]


def _parse_agy_conversations(text: str, query: str) -> list[Conversation]:
    result: list[Conversation] = []
    for line in text.splitlines():
        m = AGY_LIST_RE.match(line.strip())
        if not m:
            continue
        conv_id, _size, modified, _status, title = m.groups()
        title = (title or "").strip() or "(untitled)"
        if not _matches(f"{conv_id} {title}", query):
            continue
        result.append(
            Conversation(cli="AGY", id=conv_id, title=title, project="Agy (global)", activity=modified)
        )
    return result


async def list_agy_conversations(bin_path: str, cwd: str, query: str = "") -> tuple[list[Conversation], str]:
    rc, out, err = await _exec(bin_path, "conversations", "list", "--limit", "0", "--sort", "age", cwd=cwd)
    if rc != 0:
        return [], (err or out).strip()[:200]
    return _parse_agy_conversations(out, query), ""


async def list_opencode_conversations(bin_path: str, cwd: str, query: str = "") -> tuple[list[Conversation], str]:
    rc, out, err = await _exec(bin_path, "session", "list", "--format", "json", cwd=cwd)
    if rc != 0:
        return [], (err or out).strip()[:200]
    try:
        data = json.loads(out)
        if not isinstance(data, list):
            return [], "unexpected session list response"
    except Exception as exc:
        return [], str(exc)[:200]
    result: list[Conversation] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        conv_id = str(item.get("id") or "")
        title = str(item.get("title") or "(untitled)").strip()
        directory = _short_project(str(item.get("directory") or ""))
        activity = _fmt_epoch_ms(item.get("updated") or 0)
        if not conv_id:
            continue
        if not _matches(f"{conv_id} {title} {directory}", query):
            continue
        result.append(Conversation(cli="OPENCODE", id=conv_id, title=title, project=directory, activity=activity))
    return result, ""


def _read_codex_index(codex_home: Path) -> list[dict[str, str]]:
    index_path = codex_home / "session_index.jsonl"
    entries: list[dict[str, str]] = []
    if index_path.exists():
        for line in index_path.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                d = json.loads(line)
            except Exception:
                continue
            if d.get("id"):
                entries.append(
                    {
                        "id": str(d["id"]),
                        "title": str(d.get("thread_name") or "(untitled)"),
                        "updated": str(d.get("updated_at") or ""),
                        "cwd": "",
                    }
                )
    # Enrich with cwd from rollout session_meta headers.
    cwd_by_id: dict[str, str] = {}
    for rollout in (codex_home / "sessions").glob("**/*.jsonl"):
        try:
            with rollout.open(encoding="utf-8", errors="replace") as fh:
                first = fh.readline()
            meta = json.loads(first)
            if meta.get("type") != "session_meta":
                continue
            payload = meta.get("payload") or {}
            sid = str(payload.get("session_id") or payload.get("id") or "")
            if sid:
                cwd_by_id[sid] = str(payload.get("cwd") or "")
        except Exception:
            continue
    for e in entries:
        if not e["cwd"]:
            e["cwd"] = cwd_by_id.get(e["id"], "")
    return entries


async def list_codex_conversations(
    bin_path: str, cwd: str, query: str = "", codex_home: Path | None = None
) -> tuple[list[Conversation], str]:
    home = codex_home or (Path.home() / ".codex")
    entries = await asyncio.to_thread(_read_codex_index, home)
    if not entries:
        return [], "no Codex session index found"
    entries.sort(key=lambda e: e.get("updated", ""), reverse=True)
    result: list[Conversation] = []
    for e in entries:
        project = _short_project(e.get("cwd", ""))
        if not _matches(f"{e['id']} {e['title']} {project}", query):
            continue
        result.append(
            Conversation(
                cli="CODEX",
                id=e["id"],
                title=e["title"] or "(untitled)",
                project=project,
                activity=_fmt_iso(e.get("updated", "")),
            )
        )
    return result, ""


async def list_conversations(
    mode: str, bin_path: str, cwd: str, query: str = "", codex_home: Path | None = None
) -> tuple[list[Conversation], str]:
    mode = mode.upper()
    if mode == "AGY":
        return await list_agy_conversations(bin_path, cwd, query)
    if mode == "OPENCODE":
        return await list_opencode_conversations(bin_path, cwd, query)
    if mode == "CODEX":
        return await list_codex_conversations(bin_path, cwd, query, codex_home)
    return [], "conversation listing is only available in CLI modes"


def resume_command(mode: str, bin_path: str, conversation_id: str, workdir: str | None = None) -> str:
    b = q(bin_path)
    cid = q(conversation_id)
    if mode == "AGY":
        cmd = f"{b} --conversation {cid}"
        if workdir:
            p = Path(workdir)
            if p.is_absolute() and p.is_dir() and not re.match(r"^/?[A-Za-z]:[/\\]", workdir):
                cmd += f" --add-dir {q(str(p.resolve()))}"
        return cmd
    if mode == "OPENCODE":
        return f"{b} --session {cid}"
    if mode == "CODEX":
        return f"{b} resume {cid}"
    raise ValueError(f"Unsupported mode {mode}")


def _read_codex_current_model(codex_home: Path) -> str | None:
    cfg = codex_home / "config.toml"
    if not cfg.exists():
        return None
    m = re.search(r'^\s*model\s*=\s*"([^"]+)"', cfg.read_text(encoding="utf-8", errors="replace"), re.M)
    return m.group(1) if m else None


def _read_opencode_current_model() -> str | None:
    cfg = Path.home() / ".config" / "opencode" / "opencode.json"
    if not cfg.exists():
        return None
    try:
        d = json.loads(cfg.read_text(encoding="utf-8"))
        val = d.get("model")
        return str(val) if isinstance(val, str) else None
    except Exception:
        return None


def _read_codex_models(codex_home: Path) -> list[ModelOption]:
    cache = codex_home / "models_cache.json"
    if not cache.exists():
        return []
    try:
        d = json.loads(cache.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return []
    out: list[ModelOption] = []
    for m in d.get("models") or []:
        if isinstance(m, dict) and m.get("slug"):
            out.append(ModelOption(str(m["slug"]), str(m.get("display_name") or m["slug"])))
    return out


async def list_models(
    mode: str, bin_path: str, cwd: str, codex_home: Path | None = None
) -> tuple[ModelCatalog, str]:
    mode = mode.upper()
    home = codex_home or (Path.home() / ".codex")
    if mode == "AGY":
        rc, out, err = await _exec(bin_path, "models", cwd=cwd)
        if rc != 0:
            return ModelCatalog([], None, False, ""), (err or out).strip()[:200]
        models: list[ModelOption] = []
        for line in out.splitlines():
            line = line.strip()
            if not line or line.lower().startswith("fetching"):
                continue
            parts = line.split("\t", 1)
            mid = parts[0].strip()
            if mid:
                models.append(ModelOption(mid, parts[1].strip() if len(parts) > 1 else mid))
        return ModelCatalog(models, None, False, "Agy applies --model on session start (restart required)."), ""

    if mode == "OPENCODE":
        rc, out, err = await _exec(bin_path, "models", cwd=cwd)
        if rc != 0:
            return ModelCatalog([], None, True, ""), (err or out).strip()[:200]
        models = [ModelOption(line.strip(), line.strip()) for line in out.splitlines() if line.strip()]
        return (
            ModelCatalog(models, _read_opencode_current_model(), True, "OpenCode applies /model in the active session."),
            "",
        )

    if mode == "CODEX":
        models = _read_codex_models(home)
        return (
            ModelCatalog(models, _read_codex_current_model(home), False, "Codex applies -m on session start (restart required)."),
            "" if models else "no Codex model cache found",
        )
    return ModelCatalog([], None, False, ""), "model listing is only available in CLI modes"


def current_codex_session_id(cwd: str, codex_home: Path | None = None) -> str | None:
    home = codex_home or (Path.home() / ".codex")
    entries = _read_codex_index(home)
    if not entries:
        return None
    # Prefer sessions recorded in the topic's working directory.
    for e in sorted(entries, key=lambda x: x.get("updated", ""), reverse=True):
        if e.get("cwd") and Path(e["cwd"]).resolve() == Path(cwd).resolve():
            return e["id"]
    return None
