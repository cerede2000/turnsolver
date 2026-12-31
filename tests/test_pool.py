import asyncio
import os
import sys
from types import SimpleNamespace

import pytest

from turnsolver.app import _keep_warm
from turnsolver.config import Settings
from turnsolver.core.dto import V1Request
from turnsolver.core.engine import browser as browser_module
from turnsolver.core.engine.base import EngineError, Proxy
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


@pytest.mark.parametrize(
    ("value", "extra"),
    [("", []), ("--single-process --foo=bar", ["--single-process", "--foo=bar"])],
)
async def test_browser_args_setting(monkeypatch, value, extra):
    started = {}

    async def start(**kwargs):
        started.update(kwargs)
        raise FileNotFoundError

    monkeypatch.setitem(sys.modules, "nodriver", SimpleNamespace(start=start))
    monkeypatch.setenv("TURNSOLVER_BROWSER_ARGS", value)
    with pytest.raises(EngineError, match="no Chrome"):
        await NodriverPool(Settings()).checkout()
    assert started["browser_args"] == ["--disable-dev-shm-usage", "--disable-gpu", *extra]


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


class Launcher:
    """Counts the browsers alive (launching included); ``gate`` holds launches back."""

    def __init__(self):
        self.browsers = []
        self.proxies = []
        self.launching = 0
        self.peak = 0
        self.gate = asyncio.Event()
        self.gate.set()

    @property
    def alive(self):
        return self.launching + sum(not b.closed for b in self.browsers)

    async def __call__(self, proxy):
        self.launching += 1
        self.peak = max(self.peak, self.alive)
        try:
            await asyncio.sleep(0.001)
            await self.gate.wait()
        finally:
            self.launching -= 1
        self.proxies.append(proxy)
        self.browsers.append(FakeBrowser())
        return self.browsers[-1]


def warm_pool(max_browsers=2, warm=1):
    launcher = Launcher()
    settings = Settings(max_browsers=max_browsers, warm_browsers=warm)
    return NodriverPool(settings, launcher=launcher), launcher


async def settle():
    await asyncio.sleep(0.02)


async def free_slots(pool):
    """The slots left once every browser is gone: all of them, unless one leaked."""
    await pool.close()
    assert pool.in_use == 0 and pool.ready == 0
    return pool._slots._value


async def test_warm_browsers_stay_within_the_maximum():
    pool, launcher = warm_pool()
    pool.warm_up()

    async def use():
        async with pool.acquire():
            await asyncio.sleep(0.01)

    await asyncio.wait_for(asyncio.gather(*(use() for _ in range(6))), 1)
    assert launcher.peak == 2
    assert await free_slots(pool) == 2
    assert all(b.closed for b in launcher.browsers)


async def test_a_warm_browser_is_handed_over_and_replaced():
    pool, launcher = warm_pool()
    pool.warm_up()
    await settle()
    assert pool.ready == 1 and pool.in_use == 0
    warm = launcher.browsers[0]
    assert await pool.checkout() is warm
    await settle()
    assert pool.ready == 1 and pool.in_use == 1 and len(launcher.browsers) == 2
    await pool.release(warm)
    assert await free_slots(pool) == 2


async def test_warm_cycles_leak_no_slot():
    pool, launcher = warm_pool(max_browsers=3, warm=2)
    for _ in range(10):
        async with pool.acquire():
            pass
    await settle()
    assert pool.in_use == 0 and pool.ready <= 2
    assert launcher.peak <= 3
    assert await free_slots(pool) == 3


@pytest.mark.parametrize(("max_browsers", "warm", "expected"), [(1, 1, 0), (2, 5, 1), (3, 0, 0)])
async def test_warm_browsers_leave_a_slot(max_browsers, warm, expected):
    pool, launcher = warm_pool(max_browsers, warm)
    pool.warm_up()
    await pool.refill_warm()
    await settle()
    assert pool.ready == expected and len(launcher.browsers) == expected
    await pool.close()


async def test_a_warm_browser_makes_room_for_another_proxy():
    pool, launcher = warm_pool(max_browsers=3, warm=2)
    await pool.refill_warm()
    held = await pool.checkout()
    await settle()
    assert pool.ready == 2
    proxy = Proxy("http://other.example:8080")
    browser = await asyncio.wait_for(pool.checkout(proxy), 1)
    assert launcher.proxies[-1] == proxy and pool.ready == 1 and pool.in_use == 2
    assert launcher.peak == 3 and sum(b.closed for b in launcher.browsers) == 1
    await pool.release(browser)
    await pool.release(held)
    assert await free_slots(pool) == 3


async def test_cancelled_eviction_frees_the_slot():
    class SlowClose(FakeBrowser):
        async def close(self):
            await asyncio.sleep(0.02)
            await super().close()

    async def launcher(proxy):
        return SlowClose()

    pool = NodriverPool(Settings(max_browsers=2, warm_browsers=1), launcher=launcher)
    await pool.refill_warm()
    proxy = Proxy("http://other.example:8080")
    held = await pool.checkout(proxy)  # the second and last slot
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(pool.checkout(proxy), 0.005)  # while evicting
    await asyncio.sleep(0.05)
    assert pool.ready == 0 and pool.in_use == 1 and not held.closed
    await pool.release(held)
    assert await free_slots(pool) == 2


@pytest.mark.parametrize("proxy", [None, Proxy("http://other.example:8080")])
async def test_a_request_is_not_starved_by_a_launching_warm_browser(proxy):
    pool, launcher = warm_pool()
    held = await pool.checkout()
    launcher.gate.clear()
    await settle()  # the refill holds the last slot, its browser still launching
    assert launcher.launching == 1
    waiting = asyncio.create_task(pool.checkout(proxy))
    await settle()
    launcher.gate.set()
    browser = await asyncio.wait_for(waiting, 1)  # ``held`` is never released
    assert launcher.proxies[-1] == proxy and launcher.peak == 2
    await pool.release(browser)
    await pool.release(held)
    assert await free_slots(pool) == 2


async def test_refill_gives_up_when_every_slot_is_taken():
    pool, launcher = warm_pool()
    for _ in range(2):
        await pool.checkout()
    await asyncio.wait_for(pool.refill_warm(), 1)
    assert pool.ready == 0 and pool.in_use == 2
    assert await free_slots(pool) == 2


async def test_release_refills_without_waiting_for_maintenance():
    pool, launcher = warm_pool()
    held = [await pool.checkout(), await pool.checkout()]
    await settle()
    assert pool.ready == 0  # saturated: no slot for a warm browser
    await pool.release(held[0])
    await settle()
    assert pool.ready == 1 and pool.in_use == 1 and launcher.peak == 2
    await pool.release(held[1])
    assert await free_slots(pool) == 2


async def test_an_unexpected_refill_error_is_logged(caplog):
    pool, _ = warm_pool()

    async def broken(proxy):
        raise RuntimeError("unexpected")

    pool._try_checkout = broken
    pool.warm_up()
    await settle()
    assert pool._refill_task.done() and pool._refill_task.exception() is None
    assert "browser warm-up failed" in caplog.text
    assert not pool._launches
    await pool.close()


async def test_a_failed_warm_launch_frees_its_slot():
    async def failing(proxy):
        raise EngineError("boom")

    pool = NodriverPool(Settings(max_browsers=2, warm_browsers=1), launcher=failing)
    for _ in range(3):
        await asyncio.wait_for(pool.refill_warm(), 1)
    assert await free_slots(pool) == 2


async def test_close_destroys_warm_browsers_and_stops_refilling():
    pool, launcher = warm_pool(max_browsers=3, warm=2)
    pool.warm_up()
    await settle()
    assert pool.ready == 2
    assert await free_slots(pool) == 3
    assert all(b.closed for b in launcher.browsers)
    pool.warm_up()
    await pool.refill_warm()
    assert len(launcher.browsers) == 2


async def test_close_cancels_a_warm_launch():
    pool, launcher = warm_pool()
    launcher.gate.clear()
    pool.warm_up()
    await settle()
    assert launcher.launching == 1
    assert await asyncio.wait_for(free_slots(pool), 1) == 2
    assert launcher.launching == 0 and not launcher.browsers


async def test_an_invalid_default_proxy_only_disables_warm_up():
    pool = NodriverPool(Settings(proxy_url="ftp://nope", warm_browsers=1))
    pool.warm_up()
    await pool.refill_warm()
    assert pool.ready == 0


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


async def idle_pool(max_browsers=3, warm=2):
    """A pool with its warm browsers ready, on a clock that only moves by hand."""
    clock, launcher = Clock(), Launcher()
    settings = Settings(max_browsers=max_browsers, warm_browsers=warm)
    pool = NodriverPool(settings, launcher=launcher, clock=clock)
    await pool.refill_warm()
    assert pool.ready == warm
    return pool, launcher, clock


async def test_an_idle_pool_closes_its_warm_browsers():
    pool, launcher, clock = await idle_pool()
    clock.now += 299
    await _keep_warm(pool, 300)
    assert pool.ready == 2 and pool.idle_for() == 299
    clock.now += 1
    await _keep_warm(pool, 300)
    assert pool.ready == 0 and all(b.closed for b in launcher.browsers)
    assert pool._slots._value == 3
    for _ in range(2):  # no flapping, however long it stays idle
        await _keep_warm(pool, 300)
        await settle()
        clock.now += 1000
    assert pool.ready == 0 and len(launcher.browsers) == 2
    assert await free_slots(pool) == 3


async def test_zero_idle_seconds_never_closes():
    pool, launcher, clock = await idle_pool()
    clock.now += 1e9
    await _keep_warm(pool, 0)
    assert pool.ready == 2 and not any(b.closed for b in launcher.browsers)
    await pool.close()


async def test_a_pool_in_use_is_not_idle():
    pool, _, clock = await idle_pool()
    held = await pool.checkout()
    await settle()
    clock.now += 1000
    await _keep_warm(pool, 300)
    assert pool.ready == 2 and pool.in_use == 1
    await pool.release(held)
    assert pool.idle_for() == 0  # the delay starts over at the release
    await _keep_warm(pool, 300)
    assert pool.ready == 2
    assert await free_slots(pool) == 3


@pytest.mark.parametrize("pinned", [False, True], ids=["request", "session"])
async def test_a_checkout_ends_the_idle_state(pinned):
    pool, launcher, clock = await idle_pool()
    clock.now += 300
    await _keep_warm(pool, 300)
    checkout = pool._checkout_pinned if pinned else pool.checkout
    browser = await asyncio.wait_for(checkout(None), 1)
    await settle()
    assert pool.ready == 2 and pool.in_use == 1 and pool.idle_for() == 0
    assert launcher.peak == 3
    await pool.release(browser)
    assert await free_slots(pool) == 3


async def test_a_checkout_during_close_warm_keeps_its_browser():
    class SlowClose(FakeBrowser):
        async def close(self):
            await asyncio.sleep(0.02)
            await super().close()

    async def launcher(proxy):
        return SlowClose()

    pool = NodriverPool(Settings(max_browsers=3, warm_browsers=2), launcher=launcher)
    await pool.refill_warm()
    closing = asyncio.create_task(pool.close_warm())
    await asyncio.sleep(0.005)  # the first browser is closing
    held = await asyncio.wait_for(pool.checkout(), 1)
    await asyncio.wait_for(closing, 1)
    await settle()
    assert not held.closed and pool.in_use == 1
    await pool.release(held)
    assert await free_slots(pool) == 3


async def test_a_cancelled_launch_cleanup_forgets_the_profile(monkeypatch, tmp_path):
    destroying = asyncio.Event()

    async def start(**kwargs):
        await asyncio.sleep(10)

    async def destroy(driver, profile):
        destroying.set()
        await asyncio.sleep(10)

    monkeypatch.setitem(sys.modules, "nodriver", SimpleNamespace(start=start))
    monkeypatch.setattr(browser_module, "_destroy", destroy)
    monkeypatch.setattr(browser_module.tempfile, "tempdir", str(tmp_path))
    pool = NodriverPool(Settings(max_browsers=1))
    launch = asyncio.create_task(pool.checkout())
    await settle()
    assert len(pool._profiles) == 1
    launch.cancel()
    await asyncio.wait_for(destroying.wait(), 1)
    launch.cancel()  # again, while the half-started browser is being destroyed
    with pytest.raises(asyncio.CancelledError):
        await launch
    assert not pool._profiles and not pool._slots.locked()
