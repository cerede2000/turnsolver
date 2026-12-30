"""Async event bus. Handlers are called with keyword arguments only.

Events and their payloads (declare handlers as ``async def h(**kwargs)`` or name
exactly these parameters):

- ``pre_navigate``:  ctx, request, browser
- ``post_navigate``: ctx, request, page, status
- ``on_challenge``:  ctx, page, status
- ``on_response``:   ctx, request, solution

Lower ``priority`` runs first; equal priorities run in registration order.
An exception raised by a handler fails the request.
"""

from __future__ import annotations

import bisect
import itertools
from collections.abc import Awaitable, Callable
from typing import Any

EVENTS = ("pre_navigate", "post_navigate", "on_challenge", "on_response")
Handler = Callable[..., Awaitable[None]]


class HookBus:
    def __init__(self) -> None:
        self._handlers: dict[str, list[tuple[int, int, Handler]]] = {e: [] for e in EVENTS}
        self._order = itertools.count()

    def on(self, event: str, handler: Handler, priority: int = 0) -> None:
        if event not in self._handlers:
            raise ValueError(f"unknown hook event: {event!r} (expected one of {EVENTS})")
        bisect.insort(self._handlers[event], (priority, next(self._order), handler))

    def checkpoint(self) -> Callable[[], None]:
        """Return a function removing the handlers registered after this call."""
        saved = {event: list(items) for event, items in self._handlers.items()}

        def restore() -> None:
            self._handlers = {event: list(items) for event, items in saved.items()}

        return restore

    def handlers(self, event: str) -> list[Handler]:
        return [handler for _, _, handler in self._handlers[event]]

    async def emit(self, event: str, **payload: Any) -> None:
        for handler in self.handlers(event):
            await handler(**payload)
