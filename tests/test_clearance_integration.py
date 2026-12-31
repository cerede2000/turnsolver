"""The clearance cache wired into ``api._run``: store after a browser solve, replay
on the fast path, invalidate a stale clearance, and never touch the cache for POST.

No network and no browser: a fake fast path and a fake engine stand in. The fake
fast path returns a Solution only when the context carries the browser's user agent,
which is exactly what a cache replay injects, so a hit is distinguishable from the
plain first attempt."""

import asyncio
from types import SimpleNamespace

from fastapi.testclient import TestClient

from turnsolver.app import build_app
from turnsolver.config import Settings
from turnsolver.core.api import _run
from turnsolver.core.clearance_cache import ClearanceCache
from turnsolver.core.dto import Solution, V1Request
from turnsolver.core.engine.base import SolveContext
from turnsolver.core.engine.fake import FakeBrowser, FakePage
from turnsolver.core.engine.fake import FakeEngine as DrivingEngine
from turnsolver.core.hooks import HookBus
from turnsolver.core.sessions import Session
from turnsolver.logging import get_logger

BROWSER_UA = "Mozilla/5.0 (Browser) Chrome/131.0.0.0"
CF_COOKIE = {"name": "cf_clearance", "value": "xyz", "domain": "example.test", "path": "/"}
REPLAYED = Solution(
    url="http://example.test/page",
    status=200,
    headers={},
    response="ok",
    cookies=[],
    userAgent=BROWSER_UA,
)
BROWSER_SOLUTION = Solution(
    url="http://example.test/page",
    status=200,
    headers={},
    response="<html>ok</html>",
    cookies=[CF_COOKIE],
    userAgent=BROWSER_UA,
)


class FakeFast:
    """Plain attempts (no fixed UA) are a challenge; a replay carrying ``replay_ua`` passes."""

    def __init__(self, replay_ua=None):
        self.replay_ua = replay_ua
        self.user_agents: list[str | None] = []
        self.cookie_names: list[list[str]] = []

    async def fetch(self, req, ctx):
        ua = getattr(ctx.session, "user_agent", None) if ctx.session else None
        cookies = getattr(ctx.session, "cookies", None) if ctx.session else None
        self.user_agents.append(ua)
        self.cookie_names.append([c["name"] for c in cookies or []])
        if self.replay_ua is not None and ua == self.replay_ua:
            return REPLAYED
        return None


class FakeEngine:
    def __init__(self):
        self.calls = 0

    async def fetch(self, req, ctx):
        self.calls += 1
        return BROWSER_SOLUTION


def make_state(fast, engine, cache):
    def make_context(session=None):
        return SolveContext(Settings(), get_logger("test"), HookBus(), [], session)

    return SimpleNamespace(make_context=make_context, fast=fast, engine=engine, clearance=cache)


def get_req():
    return V1Request(cmd="request.get", url="http://example.test/page")


async def test_browser_clearance_is_stored_then_replayed():
    cache = ClearanceCache(Settings())
    fast, engine = FakeFast(replay_ua=BROWSER_UA), FakeEngine()
    state = make_state(fast, engine, cache)

    _, path = await _run(state, get_req(), None)
    assert path == "browser" and engine.calls == 1
    assert await cache.get("example.test", "") is not None

    _, path = await _run(state, get_req(), None)
    assert path == "cache" and engine.calls == 1  # the browser was not launched again


async def test_stale_clearance_is_invalidated_and_the_browser_runs():
    cache = ClearanceCache(Settings())
    fast, engine = FakeFast(replay_ua=None), FakeEngine()  # the replay is challenged too
    state = make_state(fast, engine, cache)

    await _run(state, get_req(), None)
    assert await cache.get("example.test", "") is not None

    _, path = await _run(state, get_req(), None)
    assert path == "browser" and engine.calls == 2
    assert BROWSER_UA in fast.user_agents  # a replay was attempted before the browser


async def test_post_never_reads_or_writes_the_cache():
    cache = ClearanceCache(Settings())
    fast, engine = FakeFast(replay_ua=BROWSER_UA), FakeEngine()
    state = make_state(fast, engine, cache)
    post = V1Request(cmd="request.post", url="http://example.test/f", postData="a=1")

    _, path = await _run(state, post, None)
    assert path == "browser" and engine.calls == 1
    assert cache.count() == 0  # a POST browser solve stores nothing

    await cache.put("example.test", "", CF_COOKIE, BROWSER_UA)
    _, path = await _run(state, post, None)
    assert path == "browser" and engine.calls == 2  # the entry is ignored for POST


async def test_replay_keeps_session_cookies_alongside_cf_clearance():
    cache = ClearanceCache(Settings())
    await cache.put("example.test", "", CF_COOKIE, BROWSER_UA)
    fast, engine = FakeFast(replay_ua=BROWSER_UA), FakeEngine()
    state = make_state(fast, engine, cache)
    # A session with an auth cookie but no pinned UA yet: the plain fast path misses,
    # the replay must carry the auth cookie *and* the cached cf_clearance.
    session = Session(
        id="s",
        created_at=0.0,
        cookies=[{"name": "auth", "value": "tok", "domain": "example.test", "path": "/"}],
        user_agent=None,
    )

    _, path = await _run(state, get_req(), session)
    assert path == "cache" and engine.calls == 0
    replay_cookies = fast.cookie_names[-1]  # the second (replay) fast call
    assert "auth" in replay_cookies and "cf_clearance" in replay_cookies


def test_force_browser_ignores_a_cached_clearance_but_refreshes_it(fake_curl, monkeypatch):
    fresh = {**CF_COOKIE, "value": "fresh"}
    engine = DrivingEngine(lambda: FakeBrowser(FakePage(cookies=[fresh])))
    app = build_app(Settings(), engine=engine)
    cache = app.state.clearance
    # The fast path would pass, so a replay of this entry would answer without a browser.
    asyncio.run(cache.put("example.test", "", CF_COOKIE, BROWSER_UA))
    real_get, reads = cache.get, []

    async def spy_get(*args, **kwargs):
        reads.append(args)
        return await real_get(*args, **kwargs)

    monkeypatch.setattr(cache, "get", spy_get)

    body = (
        TestClient(app)
        .post(
            "/v1",
            json={"cmd": "request.get", "url": "http://example.test/page", "forceBrowser": True},
        )
        .json()
    )

    assert body["message"] == "Challenge solved!"
    assert reads == [] and fake_curl.calls == []
    assert len(engine.requests) == 1
    assert asyncio.run(real_get("example.test", "")).cookie["value"] == "fresh"
