import asyncio
import os
import sys
from types import SimpleNamespace

import pytest

from turnsolver.config import Settings
from turnsolver.core.dto import V1Request
from turnsolver.core.engine.base import EngineError
from turnsolver.core.engine.browser import NodriverPool, reap_orphans
from turnsolver.core.engine.fake import FakeBrowser, FakePage
from turnsolver.core.sessions import SessionStore


def make_pool(max_browsers=2, page=FakePage):
    launched = []

    async def launcher(proxy):
        launched.append(FakeBrowser(page()))
        return launched[-1]

    return NodriverPool(Settings(max_browsers=max_browsers), launcher=launcher), launched


def get(**kwargs):
    return V1Request(cmd="request.get", url="http://example.test/", **kwargs)


async def test_pool_is_bounded_and_destroys_browsers(make_ctx):
    pool, launched = make_pool(max_browsers=2)
    peak = 0

    async def use():
        nonlocal peak
        async with pool.acquire():
            peak = max(peak, pool.in_use)
            await asyncio.sleep(0.01)

    await asyncio.gather(*(use() for _ in range(6)))
    assert peak == 2
    assert len(launched) == 6 and all(b.closed for b in launched)
    assert pool.in_use == 0


async def test_slot_is_freed_on_launch_failure_and_cancellation():
    async def failing(proxy):
        raise EngineError("boom")

    pool = NodriverPool(Settings(max_browsers=1), launcher=failing)
    for _ in range(3):
        with pytest.raises(EngineError):
            await asyncio.wait_for(pool.checkout(), 1)

    pool, launched = make_pool(max_browsers=1)

    async def hold():
        async with pool.acquire():
            await asyncio.sleep(10)

    with pytest.raises(TimeoutError):
        await asyncio.wait_for(hold(), 0.05)
    assert launched[0].closed and pool.in_use == 0
    browser = await asyncio.wait_for(pool.checkout(), 1)
    await pool.release(browser)
    await pool.release(browser)


async def test_session_pins_one_browser(make_ctx):
    pool, launched = make_pool()
    store = SessionStore(release=pool.release)
    for _ in range(2):
        async with store.lease("s") as session:
            await pool.fetch(get(), make_ctx(session=session))
    assert len(launched) == 1 and not launched[0].closed
    await store.destroy("s")
    assert launched[0].closed and pool.in_use == 0


async def test_session_browser_is_dropped_on_crash(make_ctx):
    class Crashing(FakePage):
        async def content(self):
            raise RuntimeError("target crashed")

    pool, launched = make_pool(page=Crashing)
    store = SessionStore(release=pool.release)
    async with store.lease("s") as session:
        with pytest.raises(RuntimeError):
            await pool.fetch(get(), make_ctx(session=session))
    assert session.browser is None and launched[0].closed and pool.in_use == 0


async def test_sessions_leave_a_slot_to_sessionless_requests(make_ctx):
    pool, launched = make_pool(max_browsers=3)
    store = SessionStore(release=pool.release)

    async def fetch(session_id):
        async with store.lease(session_id) as session:
            return await pool.fetch(get(), make_ctx(session=session))

    await asyncio.wait_for(asyncio.gather(fetch("a"), fetch("b")), 1)
    with pytest.raises(EngineError, match="too many active sessions"):
        await asyncio.wait_for(fetch("c"), 1)
    await asyncio.wait_for(pool.fetch(get(), make_ctx()), 1)
    await asyncio.wait_for(fetch("a"), 1)  # already pinned: not limited
    await store.destroy("a")
    await asyncio.wait_for(fetch("c"), 1)
    assert pool.in_use == 2
    await store.close()
    assert pool.in_use == 0 and len(launched) == 4


async def test_concurrent_new_sessions_cannot_exceed_the_cap(make_ctx):
    pool, launched = make_pool(max_browsers=2)
    store = SessionStore(release=pool.release)

    async def fetch(session_id):
        async with store.lease(session_id) as session:
            return await pool.fetch(get(), make_ctx(session=session))

    results = await asyncio.wait_for(
        asyncio.gather(fetch("a"), fetch("b"), return_exceptions=True), 1
    )
    assert sum(isinstance(r, EngineError) for r in results) == 1
    assert len(launched) == 1
    await store.close()


async def test_single_browser_is_shared_with_one_session(make_ctx):
    pool, _ = make_pool(max_browsers=1)
    store = SessionStore(release=pool.release)
    async with store.lease("a") as session:
        await pool.fetch(get(), make_ctx(session=session))
    async with store.lease("b") as session:
        with pytest.raises(EngineError, match="too many active sessions"):
            await asyncio.wait_for(pool.fetch(get(), make_ctx(session=session)), 1)
    await store.close()


@pytest.mark.parametrize(
    ("no_sandbox", "euid", "sandbox"),
    [(False, 1000, True), (True, 1000, False), (False, 0, False), (True, 0, False)],
)
async def test_sandbox_setting(monkeypatch, no_sandbox, euid, sandbox):
    started = {}

    async def start(**kwargs):
        started.update(kwargs)
        raise FileNotFoundError

    monkeypatch.setitem(sys.modules, "nodriver", SimpleNamespace(start=start))
    monkeypatch.setattr(os, "geteuid", lambda: euid, raising=False)
    with pytest.raises(EngineError, match="no Chrome"):
        await NodriverPool(Settings(no_sandbox=no_sandbox)).checkout()
    assert started["sandbox"] is sandbox


async def test_missing_nodriver_is_a_clear_error(monkeypatch):
    monkeypatch.setitem(sys.modules, "nodriver", None)
    with pytest.raises(EngineError, match="nodriver is not installed"):
        await NodriverPool(Settings()).checkout()


def test_reaper_only_kills_orphans():
    me = os.getpid()
    command = "/usr/bin/chromium --headless --user-data-dir=/tmp/{} --x"
    processes = [
        (1, command.format(f"turnsolver-{me}-live")),
        (2, command.format(f"turnsolver-{me}-lost")),
        (3, command.format("turnsolver-111-dead")),
        (4, command.format("turnsolver-222-othersrv")),
        (5, command.format("someone-elses-profile")),
        (6, "python -m turnsolver"),
    ]
    killed = []
    count = reap_orphans(
        {f"turnsolver-{me}-live"},
        processes=processes,
        kill=killed.append,
        alive=lambda pid: pid == 222,
    )
    assert killed == [2, 3] and count == 2
