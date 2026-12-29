"""Real quota/usage synchronization per provider, with caching and no fabricated values."""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable

from .cli_providers import _exec

logger = logging.getLogger(__name__)

CACHE_TTL_SECONDS = 600


@dataclass(slots=True)
class QuotaResult:
    provider: str
    state: str  # authenticated | unauthenticated | expired | unsupported | unavailable | error
    summary: str
    details: list[str] = field(default_factory=list)
    synced_at: str | None = None

    def render(self) -> str:
        return self.summary


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")


def _auth_state(text: str) -> str:
    low = text.lower()
    if any(k in low for k in ("expired", "token has expired", "session expired")):
        return "expired"
    if any(k in low for k in ("unauthorized", "not signed in", "login", "authentication", "auth", "401", "403")):
        return "unauthenticated"
    return "error"


def parse_agy_usage_json(raw: str) -> QuotaResult:
    try:
        payload = json.loads(raw)
    except Exception:
        state = _auth_state(raw)
        return QuotaResult("AGY", state, state.replace("_", " ").capitalize(), [raw.strip()[:200]])
    if payload.get("status") != "SUCCESS":
        state = _auth_state(json.dumps(payload))
        return QuotaResult("AGY", state, state.replace("_", " ").capitalize())
    groups = (((payload.get("command") or {}).get("data") or {}).get("groups")) or []
    details: list[str] = []
    for group in groups:
        gname = str(group.get("name") or "Quota")
        for bucket in group.get("buckets") or []:
            frac = bucket.get("remaining_fraction")
            pct = f"{round(float(frac) * 100)}%" if isinstance(frac, (int, float)) else "Unknown"
            reset = str(bucket.get("reset_time") or "")
            if reset:
                try:
                    dt = datetime.fromisoformat(reset.replace("Z", "+00:00"))
                    reset = dt.astimezone().strftime("%Y-%m-%d %H:%M")
                except Exception:
                    pass
            name = str(bucket.get("name") or "remaining")
            details.append(f"{gname} {name}: {pct}" + (f" (reset {reset})" if reset else ""))
    now = _now()
    if not details:
        return QuotaResult("AGY", "unavailable", "Unavailable", [], now)
    return QuotaResult("AGY", "authenticated", "; ".join(details), details, now)


class QuotaManager:
    def __init__(self, ttl: float = CACHE_TTL_SECONDS, runner: Callable | None = None) -> None:
        self.ttl = ttl
        self._runner = runner or _exec
        self._cache: dict[str, tuple[float, QuotaResult]] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    def _lock_for(self, provider: str) -> asyncio.Lock:
        lock = self._locks.get(provider)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[provider] = lock
        return lock

    def cached(self, provider: str) -> QuotaResult | None:
        provider = provider.upper()
        entry = self._cache.get(provider)
        if not entry:
            return None
        ts, result = entry
        if asyncio.get_event_loop().time() - ts > self.ttl:
            return None
        return result

    async def sync(self, provider: str, bin_path: str | None = None, cwd: str | None = None, force: bool = False) -> QuotaResult:
        provider = provider.upper()
        async with self._lock_for(provider):
            if not force:
                hit = self.cached(provider)
                if hit is not None:
                    return hit
            result = await self._fetch(provider, bin_path, cwd)
            self._cache[provider] = (asyncio.get_event_loop().time(), result)
            return result

    async def _fetch(self, provider: str, bin_path: str | None, cwd: str | None) -> QuotaResult:
        if provider == "AGY":
            if not bin_path:
                return QuotaResult("AGY", "unavailable", "Unavailable")
            rc, out, err = await self._runner(bin_path, "usage", "--json", cwd=cwd)
            if rc != 0:
                state = _auth_state(err or out)
                return QuotaResult("AGY", state, state.replace("_", " ").capitalize(), [(err or out).strip()[:200]])
            result = parse_agy_usage_json(out)
            if result.state != "authenticated":
                return result
            return result
        # Codex and OpenCode have no documented quota/limit API or local quota metadata.
        return QuotaResult(provider, "unsupported", "Unavailable")

    def render_line(self) -> str:
        agy = self.cached("AGY")
        sync_note = f" (synced {agy.synced_at})" if agy and agy.synced_at and agy.state == "authenticated" else ""
        quota = agy.summary if agy and agy.state == "authenticated" else "Unavailable"
        return f"{quota}{sync_note}"
