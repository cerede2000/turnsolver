"""Optional local cache of resolved links, one JSON file per link.

Off unless ``TURNSOLVER_DLPROTECT_CACHE_DIR`` names a directory. Nothing is ever
sent to or read from a remote cache.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

CACHE_DIR_ENV = "TURNSOLVER_DLPROTECT_CACHE_DIR"


def cache_key(url: str) -> str:
    """md5 of ``scheme://netloc/path``: the query string does not identify a link."""
    parts = urlsplit(url)
    cleaned = f"{parts.scheme}://{parts.netloc}{parts.path}"
    return hashlib.md5(cleaned.encode(), usedforsecurity=False).hexdigest()


class LocalCache:
    def __init__(self, directory: Path, logger: logging.Logger | None = None) -> None:
        self.directory = directory
        self.logger = logger or logging.getLogger(__name__)

    @classmethod
    def from_env(cls, logger: logging.Logger | None = None) -> LocalCache | None:
        directory = os.environ.get(CACHE_DIR_ENV, "").strip()
        return cls(Path(directory), logger) if directory else None

    def get(self, url: str) -> str | None:
        try:
            entry = json.loads(self._path(url).read_text(encoding="utf-8"))
            resolved = entry["resolved_url"]
        except (OSError, ValueError, KeyError, TypeError):
            return None
        return resolved if isinstance(resolved, str) and resolved else None

    def put(self, url: str, resolved_url: str) -> None:
        """Best effort: a cache that cannot be written never fails a resolution."""
        entry = {
            "original_url": url,
            "resolved_url": resolved_url,
            "resolved_at": datetime.now(UTC).isoformat(timespec="seconds"),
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

    def count(self) -> int:
        return sum(1 for _ in self.directory.glob("*.json"))

    def _path(self, url: str) -> Path:
        return self.directory / f"{cache_key(url)}.json"
