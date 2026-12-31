"""In-memory cache of Cloudflare clearance cookies, keyed by ``(host, proxy)``.

After a browser solve earns a ``cf_clearance`` cookie, it and the user agent that
earned it are kept for a while, so a later GET to the same host and proxy can replay
them on the fast path instead of launching a browser. Nothing is written to disk and
nothing survives a restart.

The entry is bound to its user agent: ``cf_clearance`` is only accepted by Cloudflare
with the exact UA it was issued for, so a request whose UA differs is neither served
from nor written to the cache. The key never carries proxy credentials, only the proxy
server (scheme://host:port), so entries cannot leak across users or proxies.

Inspired by :class:`~turnsolver.addons.dlprotect.cache.LocalCache` but entirely in
memory and guarded by a single lock, since the browser pool serves requests
concurrently. The clock is injectable so the TTL can be tested without sleeping.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass

from turnsolver.config import Settings


@dataclass(frozen=True)
class ClearanceEntry:
    """A cached clearance: the ``cf_clearance`` cookie and the UA bound to it."""

    cookie: dict
    user_agent: str
    expires_at: float  # wall-clock seconds; 0 means it never expires


class ClearanceCache:
    def __init__(self, settings: Settings, *, clock: Callable[[], float] = time.time) -> None:
        self.enabled = settings.clearance_cache_enabled
        self.ttl_seconds = settings.clearance_cache_ttl_seconds
        self.max_entries = settings.clearance_cache_max_entries
        self.clock = clock
        self._entries: dict[tuple[str, str], ClearanceEntry] = {}
        self._lock = asyncio.Lock()

    async def get(
        self, host: str, proxy_id: str | None, want_ua: str | None = None
    ) -> ClearanceEntry | None:
        """The live entry for ``(host, proxy_id)``, or None.

        Returns None when the cache is off, the host is empty, the entry is missing
        or expired (expired entries are dropped), or ``want_ua`` is given and differs
        from the entry's UA. A missing entry is None, never an empty value: callers
        must not treat it as a usable clearance.
        """
        if not self.enabled or not host:
            return None
        key = (host, proxy_id or "")
        async with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            if self._expired(entry):
                del self._entries[key]
                return None
            if want_ua is not None and entry.user_agent != want_ua:
                return None
            return entry

    async def put(
        self,
        host: str,
        proxy_id: str | None,
        cookie: dict | None,
        user_agent: str | None,
        ttl: float | None = None,
    ) -> None:
        """Store (or refresh) the clearance for ``(host, proxy_id)``.

        No-op when the cache is off or any of host, cookie or UA is missing: a blank
        cookie must never be cached as if it were a real clearance.
        """
        if not self.enabled or not host or not cookie or not user_agent:
            return
        ttl = self.ttl_seconds if ttl is None else ttl
        expires_at = self.clock() + ttl if ttl else 0.0
        key = (host, proxy_id or "")
        entry = ClearanceEntry(cookie=dict(cookie), user_agent=user_agent, expires_at=expires_at)
        async with self._lock:
            # Re-insert so the freshest entry sorts last for eviction.
            self._entries.pop(key, None)
            self._entries[key] = entry
            self._evict()

    async def invalidate(self, host: str, proxy_id: str | None) -> None:
        """Drop the entry for ``(host, proxy_id)`` (e.g. a replay that was challenged)."""
        async with self._lock:
            self._entries.pop((host, proxy_id or ""), None)

    async def purge(self) -> int:
        """Delete expired entries, then the oldest ones beyond ``max_entries``."""
        async with self._lock:
            expired = [key for key, entry in self._entries.items() if self._expired(entry)]
            for key in expired:
                del self._entries[key]
            self._evict()
            return len(expired)

    def count(self) -> int:
        return len(self._entries)

    def _expired(self, entry: ClearanceEntry) -> bool:
        return bool(entry.expires_at) and self.clock() >= entry.expires_at

    def _evict(self) -> None:
        """Drop the oldest entries beyond the cap. Caller holds the lock."""
        if self.max_entries and len(self._entries) > self.max_entries:
            for key in list(self._entries)[: len(self._entries) - self.max_entries]:
                del self._entries[key]
