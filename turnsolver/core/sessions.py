"""In-memory sessions: cookies, user agent and an optionally pinned browser.

The browser is pinned lazily by the engine, on the first request of the session
that actually needs one, and holds a pool slot until the session ends.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from turnsolver.core.engine.base import Browser


@dataclass
class Session:
    id: str
    created_at: float
    ttl_seconds: float | None = None
    proxy: dict | None = field(default=None, repr=False)
    cookies: list[dict] = field(default_factory=list, repr=False)
    user_agent: str | None = None
    browser: Browser | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)
    closed: bool = False

    def expired(self, now: float, ttl_seconds: float | None = None) -> bool:
        ttl = self.ttl_seconds if ttl_seconds is None else ttl_seconds
        return ttl is not None and now - self.created_at >= ttl


DEFAULT_TTL_MINUTES = 30


def _seconds(ttl_minutes: int | None) -> float | None:
    return None if ttl_minutes is None or ttl_minutes <= 0 else ttl_minutes * 60.0


class SessionStore:
    def __init__(
        self,
        release: Callable[[Browser], Awaitable[None]] | None = None,
        clock: Callable[[], float] = time.monotonic,
        default_ttl_minutes: int = DEFAULT_TTL_MINUTES,
    ) -> None:
        self._release = release
        self._default_ttl = default_ttl_minutes * 60.0
        self._clock = clock
        self._sessions: dict[str, Session] = {}

    async def create(
        self,
        session_id: str | None = None,
        ttl_minutes: int | None = None,
        proxy: dict | None = None,
    ) -> tuple[Session, bool]:
        """Return ``(session, created)``; an existing live session is returned as is.

        A session created without a TTL gets the default one: none lives forever.
        """
        await self.purge_expired()
        session_id = session_id or str(uuid.uuid4())
        if existing := self._sessions.get(session_id):
            return existing, False
        ttl = _seconds(ttl_minutes) or self._default_ttl
        session = Session(session_id, self._clock(), ttl, proxy)
        self._sessions[session_id] = session
        return session, True

    async def get(self, session_id: str) -> Session | None:
        await self.purge_expired()
        return self._sessions.get(session_id)

    async def list(self) -> list[str]:
        await self.purge_expired()
        return list(self._sessions)

    async def destroy(self, session_id: str) -> bool:
        session = self._sessions.pop(session_id, None)
        if session is None:
            return False
        # Shielded: a caller timing out must not leak the pinned browser's pool slot.
        await asyncio.shield(asyncio.ensure_future(self._teardown(session)))
        return True

    async def _teardown(self, session: Session) -> None:
        async with session.lock:  # wait for an in-flight request
            session.closed = True
            await self._drop_browser(session)

    @contextlib.asynccontextmanager
    async def lease(
        self, session_id: str, ttl_minutes: int | None = None, proxy: dict | None = None
    ) -> AsyncIterator[Session]:
        """Exclusive use of a session, creating it if needed (FlareSolverr behaviour).

        A session older than ``ttl_minutes`` is recreated.
        """
        ttl = _seconds(ttl_minutes)
        while True:
            session, created = await self.create(session_id, ttl_minutes, proxy)
            if not created and session.expired(self._clock(), ttl):
                await self.destroy(session.id)
                continue
            await session.lock.acquire()
            if not session.closed:
                break
            session.lock.release()
        try:
            yield session
        finally:
            session.lock.release()

    async def purge_expired(self) -> int:
        now = self._clock()
        expired = [
            sid for sid, s in self._sessions.items() if s.expired(now) and not s.lock.locked()
        ]
        for session_id in expired:
            await self.destroy(session_id)
        return len(expired)

    async def close(self) -> None:
        for session_id in list(self._sessions):
            await self.destroy(session_id)

    async def _drop_browser(self, session: Session) -> None:
        browser, session.browser = session.browser, None
        if browser is None:
            return
        if self._release is not None:
            await self._release(browser)
        else:
            await browser.close()
