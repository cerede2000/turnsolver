import contextlib
import importlib.util
import json

import pytest
from fastapi.testclient import TestClient

from tests.helpers import make_png
from turnsolver.addons.dlprotect import is_dlprotect_link, resolver
from turnsolver.addons.dlprotect.cache import cache_key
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
    assert client.get("/resolve/cache/stats").json() == {"enabled": True, "entries": 1}

    app.state.pool.browser.page = DlPage()
    body = client.post("/resolve", json={"url": LINK, "disable_cache": True}).json()
    assert body["cached"] is False
    assert app.state.pool.acquired == 2


def test_no_cache_by_default():
    app, client = make(DlPage())
    client.post("/resolve", json={"url": LINK})
    app.state.pool.browser.page = DlPage()
    client.post("/resolve", json={"url": LINK})
    assert app.state.pool.acquired == 2
    assert client.get("/resolve/cache/stats").json() == {"enabled": False, "entries": 0}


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
