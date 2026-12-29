"""Optional dead-man's switch HTTP pinger (e.g. Healthchecks.io, Uptime Kuma).

When HEALTHCHECK_URL is configured, the bot pings it periodically so an
external monitor can alert you if the host sleeps, loses internet, or crashes.
URL paths/UUIDs are never logged in full.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Awaitable, Callable
from urllib.parse import urlparse

import httpx

logger = logging.getLogger(__name__)

MIN_INTERVAL_SECONDS = 15.0


def is_valid_healthcheck_url(url: str) -> bool:
    raw = (url or "").strip()
    if not raw:
        return False
    parsed = urlparse(raw)
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def safe_url_label(url: str) -> str:
    """Return scheme://host without secret check path or query string."""
    parsed = urlparse((url or "").strip())
    if not parsed.scheme or not parsed.netloc:
        return "<invalid-url>"
    return f"{parsed.scheme}://{parsed.netloc}/[REDACTED]"


async def default_http_get(url: str, timeout: float = 8.0) -> bool:
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            resp = await client.get(url)
            return 200 <= resp.status_code < 400
    except Exception as exc:
        logger.debug("Healthcheck ping error (%s): %s", safe_url_label(url), exc)
        return False


class HealthcheckPinger:
    """Background loop that pings HEALTHCHECK_URL while the bot process is alive."""

    def __init__(
        self,
        url: str = "",
        interval_seconds: float = 60.0,
        sender: Callable[[str, float], Awaitable[bool]] | None = None,
    ) -> None:
        self.url = (url or "").strip()
        self.interval_seconds = max(MIN_INTERVAL_SECONDS, float(interval_seconds))
        self._sender = sender or default_http_get
        self._task: asyncio.Task | None = None
        self._stopped = False

    @property
    def enabled(self) -> bool:
        return is_valid_healthcheck_url(self.url)

    def start(self) -> bool:
        if not self.url:
            return False
        if not self.enabled:
            logger.warning("Ignoring invalid HEALTHCHECK_URL (expected http:// or https://)")
            return False
        if self._task and not self._task.done():
            return True
        self._stopped = False
        self._task = asyncio.create_task(self._loop(), name="healthcheck-ping")
        logger.info(
            "Healthcheck pinger enabled: %s (every %.0fs)",
            safe_url_label(self.url),
            self.interval_seconds,
        )
        return True

    async def stop(self) -> None:
        self._stopped = True
        task = self._task
        self._task = None
        if task and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def ping_once(self) -> bool:
        if not self.enabled:
            return False
        ok = await self._sender(self.url, 8.0)
        if not ok:
            logger.debug("Healthcheck ping returned non-OK (%s)", safe_url_label(self.url))
        return ok

    async def _loop(self) -> None:
        try:
            while not self._stopped:
                await self.ping_once()
                await asyncio.sleep(self.interval_seconds)
        except asyncio.CancelledError:
            return
