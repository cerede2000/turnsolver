"""Engine contracts and the small helpers every engine shares."""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable
from urllib.parse import unquote, urlsplit

if TYPE_CHECKING:
    from turnsolver.config import Settings
    from turnsolver.core.dto import Solution, V1Request
    from turnsolver.core.hooks import HookBus
    from turnsolver.core.sessions import Session
    from turnsolver.core.solver import ChallengeSolver


class EngineError(RuntimeError):
    """A request could not be carried out; the message is safe to return."""


@runtime_checkable
class Page(Protocol):
    @property
    def url(self) -> str: ...

    async def content(self) -> str: ...

    async def screenshot(self) -> bytes: ...

    async def eval_js(self, script: str) -> Any: ...

    async def click(self, x: float, y: float) -> None: ...

    async def wait(self, seconds: float) -> None: ...

    async def cookies(self) -> list[dict]: ...

    @property
    def user_agent(self) -> str: ...


@runtime_checkable
class Browser(Protocol):
    async def goto(self, url: str) -> Page: ...

    async def close(self) -> None: ...


@runtime_checkable
class Engine(Protocol):
    async def fetch(self, req: V1Request, ctx: SolveContext) -> Solution: ...


@dataclass
class SolveContext:
    settings: Settings
    logger: logging.Logger
    hooks: HookBus
    solvers: list[ChallengeSolver]
    session: Session | None


@dataclass(frozen=True)
class Proxy:
    server: str  # scheme://host:port, never with credentials
    username: str | None = None
    password: str | None = None

    def __repr__(self) -> str:
        return f"Proxy(server={self.server!r})"


def parse_proxy(proxy: dict | None, default_url: str | None) -> Proxy | None:
    """Normalise a FlareSolverr ``{url, username, password}`` proxy (or the default)."""
    url = (proxy or {}).get("url") or default_url
    if not url:
        return None
    parts = urlsplit(url if "://" in url else f"http://{url}")
    if parts.scheme not in {"http", "https", "socks4", "socks5"} or not parts.hostname:
        raise EngineError("invalid proxy URL")
    username = (proxy or {}).get("username") or (unquote(parts.username or "") or None)
    password = (proxy or {}).get("password") or (unquote(parts.password or "") or None)
    netloc = parts.netloc.rsplit("@", 1)[-1]
    return Proxy(f"{parts.scheme}://{netloc}", username, password)


def request_proxy(req: V1Request, ctx: SolveContext) -> Proxy | None:
    """A session keeps the proxy it was created with."""
    source = ctx.session.proxy if ctx.session else req.proxy
    return parse_proxy(source, ctx.settings.proxy_url)


def merge_cookies(url: str, *groups: Iterable[dict] | None) -> list[dict]:
    """Merge cookie lists by (name, domain, path); later groups win.

    A cookie without a domain is scoped to the host of ``url``.
    """
    host = urlsplit(url).hostname or ""
    merged: dict[tuple[str, str, str], dict] = {}
    for group in groups:
        for cookie in group or ():
            if "name" not in cookie:
                raise EngineError("every cookie needs a 'name'")
            item = dict(cookie)
            item["value"] = str(item.get("value", ""))
            item["domain"] = item.get("domain") or host
            item["path"] = item.get("path") or "/"
            merged[(item["name"], item["domain"].lstrip("."), item["path"])] = item
    return list(merged.values())
