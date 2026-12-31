"""Cache of resolved links: a local directory, then an optional shared server.

The local cache (one JSON file per link) is on by default and bounded by a TTL and
an optional entry cap. The remote one is off unless enabled and given a URL: it
sends the links resolved to a third party, and its answers are not trusted.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import re
import tempfile
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from turnsolver.config import Settings

_ENTRY_NAME = re.compile(r"^[0-9a-f]{32}\.json$")
_MAX_URL_LENGTH = 2048


def cache_key(url: str) -> str:
    """md5 of ``scheme://netloc/path`` and of the ``rl`` query parameter.

    ``rl`` selects the mirror, hence possibly the destination; the rest of the
    query string (``fn``, ...) does not identify a link.
    """
    parts = urlsplit(url)
    cleaned = f"{parts.scheme}://{parts.netloc}{parts.path}"
    if releases := parse_qs(parts.query, keep_blank_values=True).get("rl"):
        cleaned += "?rl=" + "&".join(releases)
    return hashlib.md5(cleaned.encode(), usedforsecurity=False).hexdigest()


class LocalCache:
    def __init__(
        self,
        directory: Path,
        ttl_seconds: float | None = None,
        logger: logging.Logger | None = None,
        max_entries: int = 0,
    ) -> None:
        self.directory = directory
        self.ttl_seconds = ttl_seconds
        self.max_entries = max_entries
        self.logger = logger or logging.getLogger(__name__)

    @classmethod
    def from_settings(
        cls, settings: Settings, logger: logging.Logger | None = None
    ) -> LocalCache | None:
        """None when the cache is turned off or its directory cannot be written."""
        directory = settings.dlprotect_cache_dir
        if not settings.dlprotect_cache_enabled or directory is None:
            return None
        cache = cls(
            directory,
            settings.dlprotect_cache_ttl_hours * 3600 or None,
            logger,
            settings.dlprotect_cache_max_entries,
        )
        try:
            directory.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryFile(dir=directory):
                pass
        except OSError as exc:
            cache.logger.warning(
                "cache directory is not writable, local cache disabled",
                extra={"directory": str(directory), "error": type(exc).__name__},
            )
            return None
        return cache

    def get(self, url: str) -> str | None:
        path = self._path(url)
        try:
            entry = json.loads(path.read_text(encoding="utf-8"))
            resolved = entry["resolved_url"]
        except (OSError, ValueError, KeyError, TypeError):
            return None
        stamp = self._stamp(path)
        if stamp is None or self._expired(stamp):
            self._remove(path)
            return None
        return resolved if isinstance(resolved, str) and resolved else None

    def put(self, url: str, resolved_url: str) -> None:
        """Best effort: a cache that cannot be written never fails a resolution."""
        entry = {
            "original_url": url,
            "resolved_url": resolved_url,
            "resolved_at": datetime.now(UTC).isoformat(),
        }
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            handle, temporary = tempfile.mkstemp(dir=self.directory, suffix=".tmp")
            try:
                with os.fdopen(handle, "w", encoding="utf-8") as stream:
                    json.dump(entry, stream)
                os.replace(temporary, self._path(url))
            except OSError:
                Path(temporary).unlink(missing_ok=True)
                raise
        except OSError as exc:
            self.logger.warning("cache write failed", extra={"error": type(exc).__name__})

    def purge(self) -> int:
        """Delete expired entries, then the oldest ones beyond ``max_entries``.

        Returns the number of files deleted. Writes are atomic, so only complete
        files are seen.
        """
        removed = 0
        kept: list[tuple[float, Path]] = []
        for path in self._entries():
            stamp = self._stamp(path)
            if stamp is None:  # deleted meanwhile
                continue
            if self._expired(stamp):
                removed += self._remove(path)
            else:
                kept.append((stamp, path))
        if self.max_entries and len(kept) > self.max_entries:
            kept.sort()
            for _, path in kept[: len(kept) - self.max_entries]:
                removed += self._remove(path)
        return removed

    def count(self) -> int:
        return sum(1 for _ in self._entries())

    def _entries(self) -> Iterator[Path]:
        # Only our own files: the directory may hold other JSON documents.
        try:
            for path in self.directory.glob("*.json"):
                if _ENTRY_NAME.match(path.name):
                    yield path
        except OSError:
            return

    def _stamp(self, path: Path) -> float | None:
        """When the entry was resolved, else when the file was written."""
        try:
            entry = json.loads(path.read_text(encoding="utf-8"))
            resolved_at = datetime.fromisoformat(entry["resolved_at"])
            return resolved_at.replace(tzinfo=resolved_at.tzinfo or UTC).timestamp()
        except (OSError, ValueError, KeyError, TypeError):
            try:
                return path.stat().st_mtime
            except OSError:
                return None

    def _expired(self, stamp: float) -> bool:
        return bool(self.ttl_seconds) and time.time() - stamp >= self.ttl_seconds

    @staticmethod
    def _remove(path: Path) -> int:
        try:
            path.unlink()
        except OSError:
            return 0
        return 1

    def _path(self, url: str) -> Path:
        return self.directory / f"{cache_key(url)}.json"


class RemoteCache:
    """Shared cache server. Every failure is a miss: it never fails a resolution.

    Protocol: ``GET ?method=get&l=<link>`` answers ``{"ok": ..., "value": ...}``,
    ``POST ?method=post&l=<link>&r=<destination>`` stores. To be checked against the
    real server before production use: links are assumed to be sent in standard
    base64 (not the URL-safe alphabet) and ``value`` to come back in clear.
    """

    def __init__(
        self, url: str, timeout_s: float = 5.0, logger: logging.Logger | None = None
    ) -> None:
        self.url = url
        self.timeout_s = timeout_s
        self.logger = logger or logging.getLogger(__name__)
        self._session = None  # opened by the first call, then reused
        if url.lower().startswith("http://"):
            self.logger.warning("remote cache over plain http: links travel unencrypted")

    async def get(self, url: str) -> str | None:
        try:
            response = await self._request("GET", {"method": "get", "l": _b64(url)})
            data = response.json()
            value = data.get("value") if data.get("ok") else None
        except Exception as exc:
            # The type only: the message could quote the server URL.
            self.logger.warning("remote cache read failed", extra={"error": type(exc).__name__})
            return None
        return value if _is_safe_destination(value) else None

    async def put(self, url: str, resolved_url: str) -> None:
        try:
            params = {"method": "post", "l": _b64(url), "r": _b64(resolved_url)}
            await self._request("POST", params)
        except Exception as exc:
            self.logger.warning("remote cache write failed", extra={"error": type(exc).__name__})

    async def close(self) -> None:
        session, self._session = self._session, None
        if session is not None:
            await session.close()

    async def _request(self, method: str, params: dict[str, str]):
        if self._session is None:
            from curl_cffi import requests as curl_requests  # lazy: heavy native import

            # No cookies: the server cannot tie the calls together.
            self._session = curl_requests.AsyncSession(discard_cookies=True)
        return await self._session.request(method, self.url, params=params, timeout=self.timeout_s)


class CacheStack:
    """The local cache first, then the remote one; either may be missing."""

    def __init__(self, local: LocalCache | None, remote: RemoteCache | None) -> None:
        self.local = local
        self.remote = remote
        self._writes: set[asyncio.Task[None]] = set()  # remote writes in flight

    async def get(
        self, url: str, *, use_local: bool = True, use_remote: bool = True
    ) -> tuple[str | None, str | None]:
        """``(destination, "local" or "remote")``, or ``(None, None)``."""
        local = self.local if use_local else None
        if local is not None and (hit := local.get(url)):
            return hit, "local"
        if self.remote is not None and use_remote and (hit := await self.remote.get(url)):
            if local is not None:
                local.put(url, hit)
            return hit, "remote"
        return None, None

    async def put(
        self, url: str, resolved_url: str, *, use_local: bool = True, use_remote: bool = True
    ) -> None:
        """The remote write goes on in the background: the caller does not wait."""
        if self.local is not None and use_local:
            self.local.put(url, resolved_url)
        if self.remote is not None and use_remote:
            write = asyncio.create_task(self.remote.put(url, resolved_url))
            self._writes.add(write)
            write.add_done_callback(self._writes.discard)

    async def close(self) -> None:
        """Let the pending remote writes finish, up to one timeout; cancel the rest."""
        if self.remote is None:
            return
        if self._writes:
            _, late = await asyncio.wait(set(self._writes), timeout=self.remote.timeout_s)
            for write in late:
                write.cancel()
            await asyncio.gather(*late, return_exceptions=True)
        await self.remote.close()

    async def purge(self) -> int:
        """Purge the local cache, off the event loop."""
        return await asyncio.to_thread(self.local.purge) if self.local is not None else 0

    def stats(self) -> dict:
        return {
            "enabled": self.local is not None,
            "entries": self.local.count() if self.local is not None else 0,
            "remote_enabled": self.remote is not None,
        }


def _b64(value: str) -> str:
    return base64.b64encode(value.encode()).decode()


def _is_safe_destination(value: object) -> bool:
    """An absolute http(s) URL of reasonable length."""
    if not isinstance(value, str) or len(value) > _MAX_URL_LENGTH:
        return False
    if not value.startswith(("http://", "https://")):
        return False
    try:
        return bool(urlsplit(value).netloc)
    except ValueError:
        return False
