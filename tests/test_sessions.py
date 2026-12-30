import asyncio

import pytest

from turnsolver.core.engine.fake import FakeBrowser
from turnsolver.core.sessions import SessionStore


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def released():
    return []


@pytest.fixture
def store(clock, released):
    async def release(browser):
        released.append(browser)

    return SessionStore(release=release, clock=clock)


async def test_create_list_destroy(store, released):
    session, created = await store.create("a")
    assert created
    assert await store.create("a") == (session, False)
    generated, _ = await store.create()
    assert await store.list() == ["a", generated.id]

    session.browser = FakeBrowser()
    pinned = session.browser
    assert await store.destroy("a")
    assert not await store.destroy("a")
    assert released == [pinned]
    assert session.closed and session.browser is None
    assert await store.list() == [generated.id]


async def test_ttl_expiry(store, clock, released):
    session, _ = await store.create("a", ttl_minutes=1)
    session.browser = FakeBrowser()
    await store.create("forever")
    clock.now = 59
    assert await store.list() == ["a", "forever"]
    clock.now = 60
    assert await store.list() == ["forever"]
    assert len(released) == 1


@pytest.mark.parametrize("ttl_minutes", [None, 0, -1])
async def test_default_ttl_leaves_no_immortal_session(clock, released, ttl_minutes):
    async def release(browser):
        released.append(browser)

    store = SessionStore(release=release, clock=clock, default_ttl_minutes=2)
    session, _ = await store.create("a", ttl_minutes=ttl_minutes)
    session.browser = FakeBrowser()
    clock.now = 119
    assert await store.purge_expired() == 0
    clock.now = 120
    assert await store.purge_expired() == 1
    assert len(released) == 1


async def test_lease_creates_and_recreates_old_sessions(store, clock):
    async with store.lease("a") as first:
        assert first.lock.locked()
    clock.now = 200
    async with store.lease("a") as same:
        assert same is first
    async with store.lease("a", ttl_minutes=1) as renewed:
        assert renewed is not first
    assert first.closed


async def test_purge_leaves_sessions_in_use(store, clock):
    async with store.lease("a", ttl_minutes=1):
        clock.now = 120
        assert await store.purge_expired() == 0
    assert await store.purge_expired() == 1


async def test_lease_after_concurrent_destroy_gets_a_new_session(store):
    async with store.lease("a") as first:
        destroying = asyncio.create_task(store.destroy("a"))
        await asyncio.sleep(0)

        async def lease_again():
            async with store.lease("a") as session:
                return session

        waiting = asyncio.create_task(lease_again())
    assert await destroying
    assert (await waiting) is not first


async def test_close_releases_everything(store, released):
    for name in ("a", "b"):
        session, _ = await store.create(name)
        session.browser = FakeBrowser()
    await store.close()
    assert len(released) == 2
    assert await store.list() == []


async def test_destroy_cancelled_while_waiting_still_releases(store, released):
    async with store.lease("a") as session:
        session.browser = FakeBrowser()
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(store.destroy("a"), 0.01)
    for _ in range(3):
        await asyncio.sleep(0)
    assert len(released) == 1
