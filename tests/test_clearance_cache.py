import asyncio

from turnsolver.config import Settings
from turnsolver.core.clearance_cache import ClearanceCache

COOKIE = {"name": "cf_clearance", "value": "abc", "domain": "example.test", "path": "/"}
UA = "Mozilla/5.0 (Browser) Chrome/131.0.0.0"


def make_cache(clock=None, **overrides):
    settings = Settings(**overrides)
    return ClearanceCache(settings, clock=clock) if clock else ClearanceCache(settings)


async def test_stored_entry_is_keyed_by_host_and_proxy():
    cache = make_cache()
    await cache.put("example.test", "http://proxy:3128", COOKIE, UA)
    entry = await cache.get("example.test", "http://proxy:3128")
    assert entry is not None and entry.cookie["value"] == "abc" and entry.user_agent == UA
    # Same host, different proxy, and different host: both misses.
    assert await cache.get("example.test", "http://other:3128") is None
    assert await cache.get("elsewhere.test", "http://proxy:3128") is None


async def test_absent_entry_is_none_not_a_blank_value():
    cache = make_cache()
    assert await cache.get("example.test", "") is None


async def test_ttl_expires_with_injected_clock():
    now = [1000.0]
    cache = make_cache(clock=lambda: now[0], clearance_cache_ttl_seconds=100)
    await cache.put("example.test", "", COOKIE, UA)
    now[0] = 1099.0
    assert await cache.get("example.test", "") is not None
    now[0] = 1100.0  # exactly at expiry: gone, and dropped
    assert await cache.get("example.test", "") is None
    assert cache.count() == 0


async def test_zero_ttl_never_expires():
    now = [0.0]
    cache = make_cache(clock=lambda: now[0], clearance_cache_ttl_seconds=0)
    await cache.put("example.test", "", COOKIE, UA)
    now[0] = 10**9
    assert await cache.get("example.test", "") is not None


async def test_user_agent_mismatch_is_not_served():
    cache = make_cache()
    await cache.put("example.test", "", COOKIE, UA)
    assert await cache.get("example.test", "", "Other UA") is None
    assert await cache.get("example.test", "", UA) is not None
    assert await cache.get("example.test", "", None) is not None  # no fixed UA: anything


async def test_invalidate_drops_the_entry():
    cache = make_cache()
    await cache.put("example.test", "", COOKIE, UA)
    await cache.invalidate("example.test", "")
    assert await cache.get("example.test", "") is None


async def test_blank_cookie_or_user_agent_is_never_stored():
    cache = make_cache()
    await cache.put("example.test", "", None, UA)
    await cache.put("example.test", "", {}, UA)
    await cache.put("example.test", "", COOKIE, "")
    assert cache.count() == 0


async def test_max_entries_evicts_the_oldest():
    cache = make_cache(clearance_cache_max_entries=2)
    await cache.put("a.test", "", COOKIE, UA)
    await cache.put("b.test", "", COOKIE, UA)
    await cache.put("a.test", "", COOKIE, UA)  # refresh a: now the freshest
    await cache.put("c.test", "", COOKIE, UA)  # evicts b, the oldest
    assert await cache.get("b.test", "") is None
    assert await cache.get("a.test", "") is not None
    assert await cache.get("c.test", "") is not None
    assert cache.count() == 2


async def test_disabled_cache_serves_nothing():
    cache = make_cache(clearance_cache_enabled=False)
    await cache.put("example.test", "", COOKIE, UA)
    assert await cache.get("example.test", "") is None
    assert cache.count() == 0


async def test_purge_removes_only_expired_entries():
    now = [0.0]
    cache = make_cache(clock=lambda: now[0])
    await cache.put("short.test", "", COOKIE, UA, ttl=10)
    await cache.put("long.test", "", COOKIE, UA, ttl=100)
    now[0] = 50.0
    assert await cache.purge() == 1
    assert await cache.get("short.test", "") is None
    assert await cache.get("long.test", "") is not None


async def test_concurrent_access_is_consistent():
    cache = make_cache()

    async def writer(host):
        for _ in range(50):
            await cache.put(host, "", COOKIE, UA)
            assert await cache.get(host, "") is not None

    await asyncio.gather(writer("a.test"), writer("b.test"))
    assert await cache.get("a.test", "") is not None
    assert await cache.get("b.test", "") is not None
