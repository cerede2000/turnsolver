"""In-memory engine, browser and page for tests (no browser dependency).

``FakePage`` shows ``contents[0]`` and moves to the next entry on each ``wait``,
which simulates a challenge that clears after a while.
"""

from __future__ import annotations

import asyncio
from typing import Any

from turnsolver.core.dto import Solution, V1Request
from turnsolver.core.engine.base import SolveContext
from turnsolver.core.engine.drive import drive

FAKE_USER_AGENT = "Mozilla/5.0 (FakeEngine)"
FAKE_HTML = "<html><head><title>Fake</title></head><body>ok</body></html>"


class FakePage:
    def __init__(
        self,
        url: str = "about:blank",
        contents: list[str] | None = None,
        status: int = 200,
        cookies: list[dict] | None = None,
        headers: dict[str, str] | None = None,
        user_agent: str = FAKE_USER_AGENT,
        js_results: dict[str, Any] | None = None,
    ) -> None:
        self._url = url
        self.contents = list(contents or [FAKE_HTML])
        self.status = status
        self.headers = headers or {}
        self.cookie_list = cookies or []
        self._user_agent = user_agent
        self.js_results = js_results or {}
        self.scripts: list[str] = []
        self.clicks: list[tuple[float, float]] = []
        self.waits: list[float] = []

    @property
    def url(self) -> str:
        return self._url

    @url.setter
    def url(self, value: str) -> None:
        self._url = value

    @property
    def user_agent(self) -> str:
        return self._user_agent

    async def content(self) -> str:
        return self.contents[0]

    async def screenshot(self) -> bytes:
        return b"\x89PNG\r\n\x1a\n"

    async def eval_js(self, script: str) -> Any:
        self.scripts.append(script)
        return self.js_results.get(script)

    async def click(self, x: float, y: float) -> None:
        self.clicks.append((x, y))

    async def wait(self, seconds: float) -> None:
        self.waits.append(seconds)
        if len(self.contents) > 1:
            self.contents.pop(0)
        await asyncio.sleep(min(seconds, 0.001))

    async def cookies(self) -> list[dict]:
        return list(self.cookie_list)


class FakeBrowser:
    def __init__(self, page: FakePage | None = None) -> None:
        self.page = page or FakePage()
        self.visited: list[str] = []
        self.cookies_set: list[dict] = []
        self.closed = False

    async def goto(self, url: str) -> FakePage:
        self.visited.append(url)
        if not url.startswith("data:"):
            self.page.url = url
        return self.page

    async def set_cookies(self, cookies: list[dict], url: str) -> None:
        self.cookies_set.extend(cookies)
        self.page.cookie_list.extend(cookies)

    async def close(self) -> None:
        self.closed = True


class FakeEngine:
    """Runs the real browser flow (hooks and solvers included) on a ``FakeBrowser``."""

    def __init__(self, browser_factory=FakeBrowser) -> None:
        self.browser_factory = browser_factory
        self.requests: list[V1Request] = []

    async def fetch(self, req: V1Request, ctx: SolveContext) -> Solution:
        self.requests.append(req)
        browser = self.browser_factory()
        try:
            return await drive(browser, req, ctx)
        finally:
            await browser.close()
