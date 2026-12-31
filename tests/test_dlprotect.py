import asyncio
import base64
import contextlib
import importlib.util
import json
import logging
import os
from datetime import UTC, datetime, timedelta

import pytest
from curl_cffi import requests as curl_requests
from fastapi.testclient import TestClient

from tests.helpers import make_png
from turnsolver.addons.dlprotect import is_dlprotect_link, resolver
from turnsolver.addons.dlprotect.cache import CacheStack, LocalCache, RemoteCache, cache_key
from turnsolver.app import build_app
from turnsolver.config import Settings
from turnsolver.core.engine.fake import FakeBrowser, FakePage

LINK = "https://dl-protect.link/abc123?fn=x"
FINAL = "https://host.example/file.zip"
needs_vision = pytest.mark.skipif(
    importlib.util.find_spec("cv2") is None, reason="needs the 'vision' extra"
)


class DlPage(FakePage):
    """``#subButton`` gets enabled after a few polls, then the destination shows up."""

    def __init__(self, *, enabled_after=3, hrefs=(None, "https://dl-protect.xyz/next", FINAL)):
        super().__init__()
        self.enabled_after = enabled_after
        self.hrefs = list(hrefs)
        self.button_polls = 0
        self.submitted = False

    async def eval_js(self, script):
        self.scripts.append(script)
        if script == "!!document.body":
            return True
        if ".cf-turnstile" in script:
            return False
        if "a.dest-url" in script:
            assert self.submitted
            return self.hrefs.pop(0) if len(self.hrefs) > 1 else self.hrefs[0]
        if script.endswith(".click()"):
            self.submitted = True
            return None
        self.button_polls += 1
        enabled = self.enabled_after is not None and self.button_polls > self.enabled_after
        return {"exists": True, "disabled": not enabled}


class FakePool:
    def __init__(self, page):
        self.browser = FakeBrowser(page)
        self.acquired = 0

    @contextlib.asynccontextmanager
    async def acquire(self, proxy=None):
        self.acquired += 1
        yield self.browser


def make(page):
    app = build_app(Settings(addons_enabled=["turnstile", "dlprotect"]))
    app.state.pool = FakePool(page)
    return app, TestClient(app)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://dl-protect.link/a", True),
        ("http://www.dl-protect.xyz/a?b=1", True),
        ("https://DL-Protect.link/a", True),
        ("https://dl-protect.link:8443/x", True),
        ("https://dl-protect.link@evil.com/a", False),
        ("https://evil.com:443/dl-protect.link", False),
        ("https://example.com/a", False),
        ("https://dl-protect.link.evil.com/a", False),
        ("https://notdl-protect.link/a", False),
        ("file://dl-protect.link/a", False),
    ],
)
def test_is_dlprotect_link(url, expected):
    assert is_dlprotect_link(url) is expected


def test_resolves_to_the_first_foreign_destination():
    page = DlPage()
    app, client = make(page)
    response = client.post("/resolve", json={"url": LINK})
    assert response.json() == {"resolved_url": FINAL, "cached": False}
    assert app.state.pool.browser.visited == [LINK]
    assert page.button_polls == 4 and page.submitted
    assert "dlprotect" in app.state.resolvers


def test_disabled_button_times_out():
    page = DlPage(enabled_after=None)
    _, client = make(page)
    body = client.post("/resolve", json={"url": LINK}).json()
    assert body["resolved_url"] == LINK and body["cached"] is False
    assert "#subButton" in body["error"]
    assert not page.submitted


def test_missing_destination_times_out():
    page = DlPage(hrefs=(None,))
    _, client = make(page)
    body = client.post("/resolve", json={"url": LINK}).json()
    assert page.submitted
    assert "destination" in body["error"]


def test_other_links_never_reach_a_browser():
    app, client = make(DlPage())
    body = client.post("/resolve", json={"url": "file:///etc/passwd"}).json()
    assert body["error"] == "not a dl-protect link"
    assert app.state.pool.acquired == 0


def test_local_cache(monkeypatch, tmp_path):
    monkeypatch.setenv("TURNSOLVER_DLPROTECT_CACHE_DIR", str(tmp_path / "cache"))
    app, client = make(DlPage())
    assert client.post("/resolve", json={"url": LINK}).json()["cached"] is False
    entry = json.loads((tmp_path / "cache" / f"{cache_key(LINK)}.json").read_text())
    assert entry["resolved_url"] == FINAL

    other_query = LINK.split("?")[0] + "?fn=y"
    assert client.post("/resolve", json={"url": other_query}).json() == {
        "resolved_url": FINAL,
        "cached": True,
        "cache_source": "local",
    }
    assert app.state.pool.acquired == 1
    assert client.get("/resolve/cache/stats").json() == {
        "enabled": True,
        "entries": 1,
        "remote_enabled": False,
    }

    app.state.pool.browser.page = DlPage()
    body = client.post("/resolve", json={"url": LINK, "disable_cache": True}).json()
    assert body["cached"] is False
    assert app.state.pool.acquired == 2


def test_cache_defaults(monkeypatch):
    for name in ("TURNSOLVER_DLPROTECT_CACHE_DIR", "TURNSOLVER_WARM_BROWSERS"):
        monkeypatch.delenv(name)
    settings = Settings()
    assert settings.dlprotect_cache_enabled and settings.warm_browsers == 1
    assert settings.dlprotect_cache_dir.as_posix() == "/data/dlprotect-cache"
    assert settings.dlprotect_cache_ttl_hours == 24
    assert settings.dlprotect_cache_max_entries == 0
    assert not settings.dlprotect_remote_cache_enabled
    assert settings.dlprotect_remote_cache_timeout_s == 5.0


@pytest.mark.parametrize(
    ("name", "value"),
    [("TURNSOLVER_DLPROTECT_CACHE_ENABLED", "false"), ("TURNSOLVER_DLPROTECT_CACHE_DIR", "")],
)
def test_cache_can_be_turned_off(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    app, client = make(DlPage())
    client.post("/resolve", json={"url": LINK})
    app.state.pool.browser.page = DlPage()
    client.post("/resolve", json={"url": LINK})
    assert app.state.pool.acquired == 2
    assert client.get("/resolve/cache/stats").json() == {
        "enabled": False,
        "entries": 0,
        "remote_enabled": False,
    }


def test_the_rl_parameter_is_part_of_the_cache_key():
    base = "https://dl-protect.link/abc123"
    assert cache_key(f"{base}?fn=x&rl=a2") != cache_key(f"{base}?fn=x&rl=b2")
    assert cache_key(f"{base}?fn=x&rl=a2") != cache_key(f"{base}?fn=x")
    assert cache_key(f"{base}?fn=x&rl=a2") == cache_key(f"{base}?fn=y&rl=a2")
    assert cache_key(f"{base}?fn=x") == cache_key(base)


def age(directory, url, hours):
    path = directory / f"{cache_key(url)}.json"
    entry = json.loads(path.read_text())
    entry["resolved_at"] = (datetime.now(UTC) - timedelta(hours=hours)).isoformat()
    path.write_text(json.dumps(entry))
    return path


def test_an_expired_entry_is_dropped_when_read(tmp_path):
    cache = LocalCache(tmp_path, ttl_seconds=3600)
    cache.put(LINK, FINAL)
    assert cache.get(LINK) == FINAL
    path = age(tmp_path, LINK, hours=2)
    assert cache.get(LINK) is None
    assert not path.exists()


def test_without_ttl_entries_never_expire(tmp_path):
    cache = LocalCache(tmp_path)
    cache.put(LINK, FINAL)
    age(tmp_path, LINK, hours=10**5)
    assert cache.purge() == 0 and cache.get(LINK) == FINAL


def test_purge_deletes_expired_entries_nobody_reads(tmp_path):
    cache = LocalCache(tmp_path, ttl_seconds=3600)
    cache.put(LINK, FINAL)
    cache.put(f"{LINK}&rl=b2", FINAL)
    old = age(tmp_path, LINK, hours=2)
    foreign = tmp_path / "settings.json"  # not ours: never touched
    foreign.write_text("{}")
    os.utime(foreign, (0, 0))
    assert cache.purge() == 1
    assert not old.exists() and foreign.exists() and cache.count() == 1


def test_purge_keeps_the_most_recent_entries(tmp_path):
    cache = LocalCache(tmp_path, max_entries=3)
    links = [f"https://dl-protect.link/{n}" for n in range(5)]
    for hours, link in zip((5, 4, 3, 2, 1), links, strict=True):
        cache.put(link, FINAL)
        age(tmp_path, link, hours)
    assert cache.purge() == 2
    assert cache.count() == 3
    assert [cache.get(link) for link in links] == [None, None, FINAL, FINAL, FINAL]


def test_purge_orders_entries_written_in_quick_succession(tmp_path):
    cache = LocalCache(tmp_path, max_entries=2)
    links = [f"https://dl-protect.link/{n}" for n in range(4)]
    for link in links:
        cache.put(link, FINAL)
    cache.purge()
    assert [cache.get(link) for link in links] == [None, None, FINAL, FINAL]


async def test_the_resolver_purges_the_local_cache(tmp_path):
    app, _ = make(DlPage())
    resolver_ = app.state.resolvers["dlprotect"]
    resolver_.cache.local.put(LINK, FINAL)
    age(tmp_path / "dlprotect-cache", LINK, hours=25)
    assert await resolver_.purge() == 1


def test_an_unwritable_directory_disables_the_local_cache(monkeypatch, tmp_path, caplog):
    blocker = tmp_path / "file"
    blocker.write_text("")
    monkeypatch.setenv("TURNSOLVER_DLPROTECT_CACHE_DIR", str(blocker / "cache"))
    with caplog.at_level(logging.WARNING, logger="turnsolver"):
        _, client = make(DlPage())
    assert "local cache disabled" in caplog.text
    assert client.post("/resolve", json={"url": LINK}).json()["resolved_url"] == FINAL
    assert client.get("/resolve/cache/stats").json()["enabled"] is False


class FakeRemote:
    """Stands in for the cache server, behind curl_cffi."""

    def __init__(self, value=None, ok=True):
        self.value = value
        self.ok = ok
        self.calls = []
        self.error = None
        self.write_gate = None  # an Event holding the POSTs back
        self.opened = []  # the options of each session
        self.closed = 0

    def session(self, **init):
        remote = self
        remote.opened.append(init)

        class Session:
            async def close(self):
                remote.closed += 1

            async def request(self, method, url, *, params, **options):
                remote.calls.append((method, url, params, options["timeout"]))
                if method == "POST" and remote.write_gate:
                    await remote.write_gate.wait()
                if remote.error:
                    raise remote.error
                body = {"ok": remote.ok, "value": remote.value}
                return type("Response", (), {"json": lambda _: body})()

        return Session()

    @property
    def methods(self):
        return [method for method, *_ in self.calls]


REMOTE_URL = "https://cache.example/api"


@pytest.fixture
def remote(monkeypatch):
    fake = FakeRemote()
    monkeypatch.setattr(curl_requests, "AsyncSession", fake.session)
    monkeypatch.setenv("TURNSOLVER_DLPROTECT_REMOTE_CACHE_ENABLED", "true")
    monkeypatch.setenv("TURNSOLVER_DLPROTECT_REMOTE_CACHE_URL", REMOTE_URL)
    return fake


def b64(value):
    return base64.b64encode(value.encode()).decode()


def test_a_remote_hit_needs_no_browser_and_is_kept_locally(remote):
    remote.value = FINAL
    app, client = make(DlPage())
    body = client.post("/resolve", json={"url": LINK}).json()
    assert body == {"resolved_url": FINAL, "cached": True, "cache_source": "remote"}
    assert app.state.pool.acquired == 0
    assert remote.calls == [("GET", REMOTE_URL, {"method": "get", "l": b64(LINK)}, 5.0)]
    assert client.post("/resolve", json={"url": LINK}).json()["cache_source"] == "local"
    assert len(remote.calls) == 1
    assert client.get("/resolve/cache/stats").json()["remote_enabled"] is True


@pytest.mark.parametrize(
    "value",
    [
        "javascript:alert(1)",
        "ftp://host.example/file",
        "https://",
        "http://[",
        42,
        ["https://host.example/"],
        "https://host.example/" + "a" * 2048,
    ],
)
def test_an_unsafe_remote_answer_is_a_miss(remote, value):
    remote.value = value
    app, client = make(DlPage())
    body = client.post("/resolve", json={"url": LINK}).json()
    assert body == {"resolved_url": FINAL, "cached": False}
    assert app.state.pool.acquired == 1


def test_a_refused_or_failing_remote_never_fails_a_resolution(remote):
    remote.value, remote.ok = FINAL, False
    app, client = make(DlPage())
    assert client.post("/resolve", json={"url": LINK}).json()["cached"] is False
    remote.error = ConnectionError("down")
    app.state.pool.browser.page = DlPage()
    with client:  # the shutdown waits for the failing write
        body = client.post("/resolve", json={"url": f"{LINK}&rl=b2"}).json()
    assert body == {"resolved_url": FINAL, "cached": False}
    assert remote.methods == ["GET", "POST", "GET", "POST"]


def test_a_resolution_is_written_to_both_caches(remote, tmp_path):
    _, client = make(DlPage())
    with client:  # leaving it settles the background write
        client.post("/resolve", json={"url": LINK})
    assert (tmp_path / "dlprotect-cache" / f"{cache_key(LINK)}.json").exists()
    assert remote.methods == ["GET", "POST"]
    assert remote.calls[-1][2] == {"method": "post", "l": b64(LINK), "r": b64(FINAL)}


def test_the_remote_cache_can_be_skipped_per_request(remote, tmp_path):
    remote.value = FINAL
    app, client = make(DlPage())
    body = client.post("/resolve", json={"url": LINK, "disable_remote_cache": True}).json()
    assert body["cached"] is False and app.state.pool.acquired == 1
    assert remote.calls == []
    assert (tmp_path / "dlprotect-cache" / f"{cache_key(LINK)}.json").exists()


def test_disable_cache_skips_the_remote_cache_too(remote, tmp_path):
    remote.value = FINAL
    app, client = make(DlPage())
    with client:
        body = client.post("/resolve", json={"url": LINK, "disable_cache": True}).json()
    assert body["cached"] is False and app.state.pool.acquired == 1
    assert remote.calls == []
    assert not (tmp_path / "dlprotect-cache" / f"{cache_key(LINK)}.json").exists()


async def test_the_remote_write_does_not_delay_the_caller(remote):
    remote.write_gate = asyncio.Event()
    stack = CacheStack(None, RemoteCache(REMOTE_URL))
    await asyncio.wait_for(stack.put(LINK, FINAL), 0.5)
    closing = asyncio.create_task(stack.close())
    await asyncio.sleep(0.01)
    assert remote.methods == ["POST"] and not closing.done()
    remote.write_gate.set()
    await asyncio.wait_for(closing, 0.5)
    assert not stack._writes


async def test_close_cancels_a_remote_write_that_hangs(remote):
    remote.write_gate = asyncio.Event()  # never set
    stack = CacheStack(None, RemoteCache(REMOTE_URL, timeout_s=0.01))
    await stack.put(LINK, FINAL)
    await asyncio.wait_for(stack.close(), 0.5)
    assert not stack._writes


async def test_the_remote_session_is_reused_then_closed(remote):
    stack = CacheStack(None, RemoteCache(REMOTE_URL))
    assert not remote.opened  # nothing is imported nor opened before the first call
    await stack.get(LINK)
    await stack.put(LINK, FINAL)
    await stack.close()
    assert remote.methods == ["GET", "POST"]
    assert remote.opened == [{"discard_cookies": True}] and remote.closed == 1


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("TURNSOLVER_DLPROTECT_REMOTE_CACHE_ENABLED", "false"),
        ("TURNSOLVER_DLPROTECT_REMOTE_CACHE_URL", ""),
    ],
)
def test_the_remote_cache_is_opt_in(remote, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    _, client = make(DlPage())
    client.post("/resolve", json={"url": LINK})
    assert remote.calls == []
    assert client.get("/resolve/cache/stats").json()["remote_enabled"] is False


@pytest.mark.parametrize(("url", "warned"), [("http://cache.example/", True), (REMOTE_URL, False)])
def test_a_plain_http_remote_is_reported(url, warned, caplog):
    RemoteCache(url)
    assert ("plain http" in caplog.text) is warned


async def test_an_empty_stack_is_a_miss():
    stack = CacheStack(None, None)
    await stack.put(LINK, FINAL)
    assert await stack.get(LINK) == (None, None)
    assert await stack.purge() == 0


class SpinnerPage(FakePage):
    """A widget whose spinner moves for ``spins`` captures, then stays still.

    ``#subButton`` gets enabled by the click number ``clicks_needed``.
    """

    def __init__(self, *, spins, clicks_needed=1):
        super().__init__()
        self.spins = spins
        self.clicks_needed = clicks_needed
        self.captures = 0
        self.clicked_at = []  # seconds waited before each click

    async def screenshot(self):
        import cv2
        import numpy as np

        self.captures += 1
        png = make_png((490, 368, 300, 65))
        img = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_COLOR)
        frame = self.captures if self.captures < self.spins else self.spins
        x = 505 + 6 * (frame % 8)  # the dot stays inside the box
        img[390:402, x : x + 6] = 100
        return cv2.imencode(".png", img)[1].tobytes()

    async def eval_js(self, script):
        if "innerWidth" in script:
            return {"w": 1280, "h": 800}
        enabled = self.clicks_needed is not None and len(self.clicks) >= self.clicks_needed
        return {"exists": True, "disabled": not enabled}

    async def click(self, x, y):
        self.clicked_at.append(sum(self.waits))
        await super().click(x, y)


@needs_vision
@pytest.mark.parametrize(("spins", "first_click"), [(1, 0.5), (5, 2.5)])
async def test_clicks_as_soon_as_the_spinner_stops(make_ctx, spins, first_click):
    page = SpinnerPage(spins=spins)
    assert await resolver._solve_widget(page, make_ctx())
    assert page.clicked_at == [first_click]


@needs_vision
async def test_a_widget_that_never_stops_is_clicked_anyway_and_again(make_ctx):
    page = SpinnerPage(spins=10**6, clicks_needed=None)
    assert not await resolver._solve_widget(page, make_ctx())
    assert page.clicked_at == [8.0, 16.0, 24.0, 32.0]
