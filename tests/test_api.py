import asyncio
import base64

import pytest
from fastapi.testclient import TestClient

from tests.helpers import CHALLENGE_HTML, NORMAL_HTML
from turnsolver import __version__
from turnsolver import app as app_module
from turnsolver.app import build_app
from turnsolver.config import Settings
from turnsolver.core.engine.fake import FAKE_USER_AGENT, FakeBrowser, FakeEngine, FakePage


def v1(client, **body):
    return client.post("/v1", json=body)


def test_health(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "version": __version__,
        "addons": ["turnstile", "dlprotect", "loadix"],
        "max_browsers": 2,
    }


def test_health_reports_the_configured_max_browsers(monkeypatch):
    monkeypatch.setenv("TURNSOLVER_MAX_BROWSERS", "5")
    client = TestClient(build_app(Settings()))
    assert client.get("/health").json()["max_browsers"] == 5


def test_request_get_through_fake_engine(client, fake_curl, engine):
    fake_curl.challenge()
    response = v1(client, cmd="request.get", url="http://x")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["message"] == "Challenge solved!"
    assert body["version"] == __version__
    assert body["endTimestamp"] >= body["startTimestamp"]
    assert set(body["solution"]) == {"url", "status", "headers", "response", "cookies", "userAgent"}
    assert body["solution"]["url"] == "http://x"
    assert body["solution"]["userAgent"] == FAKE_USER_AGENT
    assert len(engine.requests) == 1


def test_fast_path_skips_the_engine(client, engine):
    body = v1(client, cmd="request.get", url="http://example.test/").json()
    assert body["message"] == "Challenge not detected!"
    assert body["solution"]["response"] == NORMAL_HTML
    assert engine.requests == []


def browser_client(page_factory=FakePage, **settings):
    """An app on a FakeEngine, and the pages its browsers showed."""
    pages = []

    def browser():
        pages.append(page_factory())
        return FakeBrowser(pages[-1])

    return TestClient(build_app(Settings(**settings), engine=FakeEngine(browser))), pages


def test_force_browser_skips_the_fast_path(client, fake_curl, engine):
    body = v1(client, cmd="request.get", url="http://example.test/", forceBrowser=True).json()
    assert body["message"] == "Challenge solved!"
    assert fake_curl.calls == []
    assert len(engine.requests) == 1
    assert 'path="browser",status="ok"} 1.0' in client.get("/metrics").text


@pytest.mark.parametrize(
    "extra",
    [{"forceBrowser": False}, {"forceBrowser": None}, {"waitInSeconds": 5}],
)
def test_only_force_browser_leaves_the_fast_path(client, fake_curl, engine, extra):
    body = v1(client, cmd="request.get", url="http://example.test/", **extra).json()
    assert body["message"] == "Challenge not detected!"
    assert len(fake_curl.calls) == 1
    assert engine.requests == []


@pytest.mark.parametrize(
    ("raw", "waits"),
    [
        ("2", [2]),
        ("10", [10]),
        ("99", [10]),
        ("1e400", [10]),
        ("Infinity", [10]),
        ("0", []),
        ("-3", []),
        ("-Infinity", []),
        ("NaN", []),
        ("null", []),
        ('"soon"', []),
        ("[2]", []),
        ("{}", []),
    ],
)
def test_wait_is_applied_and_bounded(fake_curl, raw, waits):
    client, pages = browser_client()
    # A raw body: NaN and Infinity cannot be sent through ``json=``.
    fields = '"cmd": "request.get", "url": "http://x", "forceBrowser": true'
    body = client.post("/v1", content=f'{{{fields}, "waitInSeconds": {raw}}}').json()
    assert body["status"] == "ok", body["message"]
    assert pages[0].waits == waits


@pytest.mark.parametrize("value", ["soon", [], {}, 7])
def test_unusable_force_browser_is_not_an_error(client, engine, value):
    body = v1(client, cmd="request.get", url="http://example.test/", forceBrowser=value).json()
    assert body["status"] == "ok"
    assert engine.requests == []


class LatePage(FakePage):
    """The challenge clears on the first wait; the scripts finish on the second."""

    def __init__(self):
        super().__init__(contents=[CHALLENGE_HTML, NORMAL_HTML, "<p>late</p>"])

    async def wait(self, seconds):
        await super().wait(seconds)
        if len(self.waits) == 2:
            self.url = "http://x/late"
            self.cookie_list.append({"name": "late", "value": "1"})


def test_wait_comes_after_the_challenge_and_before_the_page_is_read(fake_curl):
    fake_curl.challenge()
    client, pages = browser_client(LatePage)
    solution = v1(client, cmd="request.get", url="http://x", waitInSeconds=3).json()["solution"]
    assert pages[0].waits == [0.5, 3]
    assert solution["response"] == "<p>late</p>"
    assert solution["url"] == "http://x/late"
    assert solution["cookies"] == [{"name": "late", "value": "1"}]


class SleepingPage(FakePage):
    async def wait(self, seconds):
        await asyncio.sleep(seconds)


def test_wait_counts_in_max_timeout(fake_curl):
    client, _ = browser_client(SleepingPage)
    response = v1(
        client,
        cmd="request.get",
        url="http://x",
        forceBrowser=True,
        waitInSeconds=5,
        maxTimeout=1000,
    )
    assert response.status_code == 500
    assert "Timeout after 1.0 seconds" in response.json()["message"]


def test_force_browser_and_wait_with_post_and_sessions(fake_curl):
    client, pages = browser_client()
    extra = {"url": "http://example.test/", "forceBrowser": True, "waitInSeconds": 2}
    posted = v1(client, cmd="request.post", postData="a=1", **extra).json()
    kept = v1(client, cmd="request.get", session="s1", **extra).json()
    assert posted["message"] == kept["message"] == "Challenge solved!"
    assert [page.waits for page in pages] == [[2], [2]]
    assert fake_curl.calls == []
    # The session keeps the browser's user agent for its later fast requests.
    v1(client, cmd="request.get", url="http://example.test/", session="s1")
    assert fake_curl.calls[-1]["headers"]["User-Agent"] == FAKE_USER_AGENT


def test_post_goes_through_a_form_page(fake_curl):
    browsers = []

    def browser():
        browsers.append(FakeBrowser())
        return browsers[-1]

    fake_curl.challenge()
    client = TestClient(build_app(Settings(), engine=FakeEngine(browser)))
    body = v1(client, cmd="request.post", url="http://example.test/f", postData="a=1&b=%22<").json()
    assert body["status"] == "ok"
    visited = browsers[0].visited[0]
    form = base64.b64decode(visited.split(",", 1)[1]).decode()
    assert 'action="http://example.test/f"' in form
    assert 'name="a" value="1"' in form
    assert 'value="&quot;&lt;"' in form
    assert browsers[0].closed


def test_invalid_requests(client):
    cases = [
        {"cmd": "nope"},
        {"cmd": "request.get"},
        {"cmd": "request.get", "url": "file:///etc/passwd"},
        {"cmd": "request.post", "url": "http://x"},
        {"cmd": "request.get", "url": "http://x", "postData": "a=1"},
        {"cmd": "sessions.destroy", "session": "missing"},
    ]
    for case in cases:
        response = client.post("/v1", json=case)
        assert response.status_code == 500, case
        assert response.json()["status"] == "error", case
        assert response.json()["message"].startswith("Error"), case
    assert client.post("/v1", content=b"not json").json()["status"] == "error"


def test_validation_errors_do_not_echo_values(client):
    body = v1(client, cmd="request.get", url="http://x", cookies="cf_clearance=SECRET").json()
    assert body["status"] == "error"
    assert "cookies" in body["message"]
    assert "SECRET" not in body["message"]


def test_max_timeout(fake_curl):
    fake_curl.challenge()
    engine = FakeEngine(lambda: FakeBrowser(FakePage(contents=[CHALLENGE_HTML])))
    client = TestClient(build_app(Settings(), engine=engine))
    response = v1(client, cmd="request.get", url="http://x", maxTimeout=200)  # raised to 1000
    assert response.status_code == 500
    assert "Timeout after 1.0 seconds" in response.json()["message"]


@pytest.mark.parametrize(
    ("requested", "applied"), [(10**12, 5000), (1, 1000), (2000, 2000), (-1, 5000)]
)
def test_max_timeout_is_clamped(fake_curl, requested, applied):
    client = TestClient(build_app(Settings(max_timeout_ms=5000), engine=FakeEngine()))
    assert v1(client, cmd="request.get", url="http://x", maxTimeout=requested).status_code == 200
    assert fake_curl.calls[0]["timeout"] == applied / 1000


def test_session_cap_is_reported_as_an_error(fake_curl):
    async def launcher(proxy):
        return FakeBrowser()

    fake_curl.challenge()
    app = build_app(Settings(max_browsers=2))
    app.state.pool._launcher = launcher
    with TestClient(app) as client:
        first = v1(client, cmd="request.get", url="http://x", session="a")
        assert first.json()["status"] == "ok"
        refused = v1(client, cmd="request.get", url="http://x", session="b")
        assert refused.status_code == 500
        assert refused.json()["message"] == "Error: too many active sessions"
        assert v1(client, cmd="request.get", url="http://x").json()["status"] == "ok"


async def test_sweeper_releases_expired_sessions(monkeypatch):
    async def launcher(proxy):
        return FakeBrowser()

    async def reap():
        return 0

    monkeypatch.setattr(app_module, "_MAINTENANCE_SECONDS", 0.01)
    app = build_app(Settings(session_ttl_minutes=1))
    pool, sessions = app.state.pool, app.state.sessions
    pool._launcher, pool.reap = launcher, reap
    now = [0.0]
    sessions._clock = lambda: now[0]
    async with app.router.lifespan_context(app):
        session, _ = await sessions.create("a")
        browser = session.browser = await pool.checkout()
        await asyncio.sleep(0.05)
        assert pool.in_use == 1
        now[0] = 60.0
        await asyncio.sleep(0.05)
        assert browser.closed and pool.in_use == 0
        assert session.closed


def test_challenge_that_clears(fake_curl):
    fake_curl.challenge()
    engine = FakeEngine(
        lambda: FakeBrowser(FakePage(contents=[CHALLENGE_HTML, CHALLENGE_HTML, NORMAL_HTML]))
    )
    client = TestClient(build_app(Settings(), engine=engine))
    body = v1(client, cmd="request.get", url="http://x").json()
    assert body["solution"]["response"] == NORMAL_HTML


def test_sessions_keep_cookies_and_user_agent(client, fake_curl):
    assert v1(client, cmd="sessions.create", session="s1").json()["session"] == "s1"
    again = v1(client, cmd="sessions.create", session="s1").json()
    assert again["message"] == "Session already exists."
    assert v1(client, cmd="sessions.list").json()["sessions"] == ["s1"]

    fake_curl.challenge()
    cookie = {"name": "cf_clearance", "value": "abc"}
    v1(client, cmd="request.get", url="http://example.test/", session="s1", cookies=[cookie])

    fake_curl.status_code, fake_curl.text = 200, NORMAL_HTML
    v1(client, cmd="request.get", url="http://example.test/", session="s1")
    assert fake_curl.calls[-1]["cookies"] == {"cf_clearance": "abc"}
    assert fake_curl.calls[-1]["headers"]["User-Agent"] == FAKE_USER_AGENT

    assert v1(client, cmd="sessions.destroy", session="s1").json()["status"] == "ok"
    assert v1(client, cmd="sessions.list").json()["sessions"] == []


def test_on_response_hook(app, client):
    seen = []

    async def handler(*, ctx, request, solution):
        seen.append((request.cmd, solution.status))

    app.state.hooks.on("on_response", handler)
    v1(client, cmd="request.get", url="http://x")
    assert seen == [("request.get", 200)]


def test_metrics(client):
    v1(client, cmd="request.get", url="http://x")
    text = client.get("/metrics").text
    assert 'turnsolver_requests_total{cmd="request.get",path="fast",status="ok"} 1.0' in text
    assert "turnsolver_browsers_in_use 0.0" in text
    assert "turnsolver_browsers_ready 0.0" in text


async def test_lifespan_warms_up_a_browser_and_purges_the_cache(monkeypatch):
    async def launcher(proxy):
        return FakeBrowser()

    async def reap():
        return 0

    purged = []

    async def purge():
        purged.append(True)
        return 0

    monkeypatch.setattr(app_module, "_MAINTENANCE_SECONDS", 0.01)
    app = build_app(Settings(warm_browsers=1))
    pool = app.state.pool
    pool._launcher, pool.reap = launcher, reap
    app.state.resolvers["dlprotect"].purge = purge
    async with app.router.lifespan_context(app):
        await asyncio.sleep(0.05)
        assert pool.ready == 1 and pool.in_use == 0 and purged
    assert pool.ready == 0


def test_addon_routes(client):
    assert client.post("/resolve", json={}).status_code == 422
    assert client.get("/loadix/status").json()["credentials"] == "per-request"
    response = client.post("/loadix/login")
    assert response.status_code == 400
    assert response.json()["code"] == "no_credentials"


def test_disabled_addon_has_no_route(fake_curl):
    client = TestClient(build_app(Settings(addons_enabled=["turnstile"])))
    assert client.post("/resolve").status_code == 404
    assert client.get("/loadix/status").status_code == 404


def test_lifespan_starts_and_stops(app):
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
