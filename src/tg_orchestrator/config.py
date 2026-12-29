"""Configuration loaded from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv


def _parse_int(name: str, raw: str | None, required: bool = True) -> int | None:
    if raw is None or raw.strip() == "":
        if required:
            raise ValueError(f"{name} is required")
        return None
    try:
        return int(raw.strip())
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc


def _parse_roots(raw: str | None, default: str) -> list[Path]:
    value = (raw or default).strip()
    parts = [p.strip() for p in value.replace(";", ":").split(":") if p.strip()]
    roots: list[Path] = []
    for part in parts:
        path = Path(part).expanduser().resolve()
        roots.append(path)
    if not roots:
        roots = [Path(default).expanduser().resolve()]
    return roots


@dataclass(slots=True)
class Config:
    bot_token: str
    allowed_user_id: int
    allowed_chat_id: int
    allowed_project_roots: list[Path]
    state_file: Path
    poll_interval: float = 1.5
    output_max_chars: int = 3500
    capture_lines: int = 200
    tmux_prefix: str = "tgorch"
    cli_paths: dict[str, str] = field(default_factory=dict)
    stall_warning_seconds: float = 300.0
    heartbeat_interval_seconds: float = 30.0
    healthcheck_url: str = ""
    healthcheck_interval_seconds: float = 60.0

    @classmethod
    def from_env(cls, env_file: str | None = None) -> "Config":
        load_dotenv(env_file)
        bot_token = (os.getenv("BOT_TOKEN") or "").strip()
        if not bot_token:
            raise ValueError("BOT_TOKEN is required")
        allowed_user_id = _parse_int("ALLOWED_USER_ID", os.getenv("ALLOWED_USER_ID"))
        allowed_chat_id = _parse_int("ALLOWED_CHAT_ID", os.getenv("ALLOWED_CHAT_ID"))
        default_root = str(Path.home())
        roots = _parse_roots(os.getenv("ALLOWED_PROJECT_ROOTS"), default_root)
        state_file = Path(
            os.getenv("STATE_FILE", str(Path(__file__).resolve().parent / "state.json"))
        ).expanduser().resolve()
        poll_interval = float(os.getenv("POLL_INTERVAL", "1.5"))
        output_max_chars = int(os.getenv("OUTPUT_MAX_CHARS", "3500"))
        capture_lines = int(os.getenv("CAPTURE_LINES", "200"))
        tmux_prefix = os.getenv("TMUX_PREFIX", "tgorch").strip() or "tgorch"
        stall_warning_seconds = max(0.0, float(os.getenv("STALL_WARNING_SECONDS", "300")))
        heartbeat_interval_seconds = max(0.0, float(os.getenv("HEARTBEAT_INTERVAL_SECONDS", "30")))
        healthcheck_url = os.getenv("HEALTHCHECK_URL", "").strip()
        healthcheck_interval_seconds = max(15.0, float(os.getenv("HEALTHCHECK_INTERVAL_SECONDS", "60")))
        cli_paths = {
            "opencode": os.getenv("OPENCODE_BIN", "opencode").strip() or "opencode",
            "codex": os.getenv("CODEX_BIN", "codex").strip() or "codex",
            "agy": os.getenv("AGY_BIN", "agy").strip() or "agy",
        }
        return cls(
            bot_token=bot_token,
            allowed_user_id=int(allowed_user_id),
            allowed_chat_id=int(allowed_chat_id),
            allowed_project_roots=roots,
            state_file=state_file,
            poll_interval=poll_interval,
            output_max_chars=output_max_chars,
            capture_lines=capture_lines,
            tmux_prefix=tmux_prefix,
            cli_paths=cli_paths,
            stall_warning_seconds=stall_warning_seconds,
            heartbeat_interval_seconds=heartbeat_interval_seconds,
            healthcheck_url=healthcheck_url,
            healthcheck_interval_seconds=healthcheck_interval_seconds,
        )

    def is_path_allowed(self, path: Path) -> bool:
        resolved = path.expanduser().resolve()
        for root in self.allowed_project_roots:
            try:
                resolved.relative_to(root)
                return True
            except ValueError:
                continue
        return False
