import contextlib
import hashlib
import importlib.util
import logging

import pytest
from curl_cffi import requests as curl_requests
from fastapi.testclient import TestClient

from turnsolver.addons import loadix
from turnsolver.addons.loadix import login, turnstile_token
from turnsolver.app import build_app
from turnsolver.config import Settings
from turnsolver.core.engine.fake import FakeBrowser, FakePage

MNEMONIC = "abandon " * 11 + "about"  # public BIP39 test vector
CHALLENGE = hashlib.sha256(b"challenge").hexdigest().upper()

needs_ecdsa = pytest.mark.skipif(
    importlib.util.find_spec("ecdsa") is None, reason="needs the 'loadix' extra"
)


class FakeApi:
    """Canned Loadix API answers, in place of curl_cffi's AsyncSession."""

    def __init__(self, *logins):
        self.logins = list(logins) or [(200, {"accessToken": "access", "user": {"id": 1}})]
        self.posts = []
        self.inits = []
        self.set_cookies = {"refresh": "r1"}

    def session(self, **init):
        api = self
        api.inits.append(init)

        class Session:
            def __init__(self):
                self.cookies = curl_requests.Cookies()

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def post(self, url, *, json, headers, **options):
                api.posts.append((url, json, headers))
                if url.endswith("/challenge"):
                    status, data = 200, {"challenge": CHALLENGE}
                else:
                    status, data = api.logins.pop(0)
                    if status == 200:
                        for name, value in api.set_cookies.items():
                            self.cookies.set(name, value, domain="api.example")
                return type("Response", (), {"status_code": status, "json": lambda _: data})()

        return Session()

    def logins_sent(self):
        return [payload for url, payload, _ in self.posts if url.endswith("/bip39/login")]


@pytest.fixture
def fake_api(monkeypatch):
    def install(*logins):
        api = FakeApi(*logins)
        monkeypatch.setattr(curl_requests, "AsyncSession", api.session)
        return api

    return install


@pytest.fixture
def tokens(monkeypatch):
    calls = []

    async def token(ctx, config, action=None):
        calls.append(action)
        return "tok"

    monkeypatch.setattr(login, "get_turnstile_token", token)
    return calls


@pytest.fixture
def loadix_client():
    return TestClient(build_app(Settings()))


def test_status(loadix_client):
    assert loadix_client.get("/loadix/status").json() == {
        "credentials": "per-request",
        "methods": ["bip39", "email"],
        "site_url": "https://loadix.cc",
        "api_url": "https://api.loadix.cc",
    }


@needs_ecdsa
def test_bip39_login(fake_api, tokens, loadix_client, caplog):
    api = fake_api()
    with caplog.at_level(logging.DEBUG):
        response = loadix_client.post(
            "/loadix/login", json={"mnemonic": MNEMONIC, "api_url": "https://api.example/"}
        )
    assert response.json() == {
        "accessToken": "access",
        "refreshCookie": "refresh=r1",
        "method": "bip39",
        "user": {"id": 1, "username": None},
    }
    assert [url for url, _, _ in api.posts] == [
        "https://api.example/api/auth/bip39/challenge",
        "https://api.example/api/auth/bip39/login",
    ]
    (payload,) = api.logins_sent()
    assert set(payload) == {"pubkey", "challenge", "signature", "turnstileToken"}
    assert payload["challenge"] == CHALLENGE.lower()
    assert payload["turnstileToken"] == "tok"
    assert len(payload["pubkey"]) == 66 and len(payload["signature"]) == 128
    assert api.posts[0][2]["Referer"] == "https://loadix.cc/auth/login"
    assert "abandon" not in caplog.text and "access" not in caplog.text


@needs_ecdsa
def test_username_required_is_retried_with_a_new_token(fake_api, tokens, loadix_client):
    api = fake_api((400, {"code": "username_required"}), (200, {"accessToken": "access"}))
    response = loadix_client.post("/loadix/login", json={"mnemonic": MNEMONIC, "username": "neo"})
    assert response.json()["accessToken"] == "access"
    first, second = api.logins_sent()
    assert "username" not in first and second["username"] == "neo"
    assert len(tokens) == 2


def test_email_login(fake_api, tokens, loadix_client, caplog):
    api = fake_api()
    with caplog.at_level(logging.DEBUG):
        response = loadix_client.post(
            "/loadix/login", json={"email": "a@example.test", "password": "s3cret-pw"}
        )
    assert response.json()["accessToken"] == "access"
    assert response.json()["refreshCookie"] == "refresh=r1"
    assert response.json()["method"] == "email"
    assert api.posts[0][0] == "https://api.loadix.cc/api/auth/login/email"
    assert api.posts[0][1] == {
        "email": "a@example.test",
        "password": "s3cret-pw",
        "turnstileToken": "tok",
    }
    # The User-Agent is left to curl_cffi, so that it matches the TLS fingerprint.
    assert api.inits == [{"impersonate": "chrome"}]
    assert set(api.posts[0][2]) == {"Accept", "Content-Type", "Origin", "Referer"}
    assert "a@example.test" not in caplog.text and "s3cret-pw" not in caplog.text


def test_empty_cookies_are_not_returned(fake_api, tokens, loadix_client):
    api = fake_api()
    api.set_cookies = {"cleared": "", "refresh": "r1"}
    response = loadix_client.post(
        "/loadix/login", json={"email": "a@example.test", "password": "pw"}
    )
    assert response.json()["refreshCookie"] == "refresh=r1"


def test_refusal_and_nothing_is_kept(fake_api, tokens, loadix_client):
    api = fake_api((401, {"error": "invalid_credentials"}))
    response = loadix_client.post(
        "/loadix/login", json={"email": "a@example.test", "password": "pw"}
    )
    assert response.status_code == 502
    assert response.json()["code"] == "invalid_credentials"
    # The next call does not reuse the credentials of the previous one.
    response = loadix_client.post("/loadix/login", json={})
    assert response.json()["code"] == "no_credentials"
    assert len(api.posts) == 1


@pytest.mark.parametrize(
    "request_body",
    [{}, {"json": {}}, {"json": {"email": "a@example.test"}}, {"json": {"mnemonic": "  "}}],
    ids=["no body", "empty object", "email without password", "blank mnemonic"],
)
def test_no_credentials(tokens, loadix_client, request_body):
    response = loadix_client.post("/loadix/login", **request_body)
    assert response.status_code == 400
    assert response.json()["code"] == "no_credentials"
    assert "a@example.test" not in response.text
    assert tokens == []


@pytest.mark.parametrize(
    "content",
    [
        b'{"password": ["s3cret-pw"]}',
        b'"s3cret-pw"',
        b'["s3cret-pw"]',
        b"password=s3cret-pw",
    ],
    ids=["wrong type", "string", "list", "not JSON"],
)
def test_invalid_body_is_not_echoed(tokens, loadix_client, caplog, content):
    with caplog.at_level(logging.DEBUG):
        response = loadix_client.post("/loadix/login", content=content)
    assert response.status_code == 400
    assert response.json()["code"] == "invalid_request"
    assert "s3cret-pw" not in response.text and "s3cret-pw" not in caplog.text
    assert tokens == []


BAD_URLS = [
    "file:///etc/passwd",
    "ftp://x",
    "data:text/html,x",
    "https://",
    "http://[",
    "loadix.cc",
]


@pytest.mark.parametrize("url", BAD_URLS)
@pytest.mark.parametrize(
    ("route", "field"),
    [("login", "site_url"), ("login", "api_url"), ("turnstile", "site_url")],
)
def test_only_web_urls_are_accepted(tokens, loadix_client, monkeypatch, route, field, url):
    async def unreachable(*args, **kwargs):
        raise AssertionError("the URL was used")

    monkeypatch.setattr(loadix, "get_turnstile_token", unreachable)
    body = {"mnemonic": MNEMONIC} if route == "login" else {}
    response = loadix_client.post(f"/loadix/{route}", json={**body, field: url})
    assert response.status_code == 400
    assert response.json() == {
        "error": "only http and https URLs are accepted",
        "code": "invalid_request",
    }
    assert tokens == []


def test_http_urls_are_accepted(fake_api, tokens, loadix_client):
    api = fake_api()
    response = loadix_client.post(
        "/loadix/login",
        json={
            "email": "a@example.test",
            "password": "pw",
            "site_url": "http://site.example",
            "api_url": "http://api.example/",
        },
    )
    assert response.status_code == 200
    assert api.posts[0][0] == "http://api.example/api/auth/login/email"
    assert api.posts[0][2]["Origin"] == "http://site.example"


class LoginPage(FakePage):
    """The token appears once the checkbox has been clicked."""

    def __init__(self):
        super().__init__()
        self.solved = False

    async def eval_js(self, script):
        self.scripts.append(script)
        if script == "window.__lxTs || null":
            token = "tok" if self.solved else None
            return {"status": "rendered", "token": token}
        return True


def fake_browser(monkeypatch, client, page, clicked):
    class Pool:
        @contextlib.asynccontextmanager
        async def acquire(self, proxy=None):
            yield FakeBrowser(page)

    async def site_key(config, proxy=None):
        return "0xTESTSITEKEY"

    async def click(target, **options):
        clicked.append(len(target.waits))
        target.solved = True
        return True

    client.app.state.pool = Pool()
    monkeypatch.setattr(turnstile_token, "get_site_key", site_key)
    monkeypatch.setattr(turnstile_token, "solve_turnstile_checkbox", click)


def test_turnstile_route_clicks_after_the_widget_is_rendered(monkeypatch, loadix_client):
    page, clicked = LoginPage(), []
    fake_browser(monkeypatch, loadix_client, page, clicked)
    response = loadix_client.post("/loadix/turnstile", json={"action": "login"})
    assert response.json() == {"token": "tok"}
    assert clicked == [8]  # 4 s of 0.5 s waits
    overlay = next(s for s in page.scripts if "lx-ts-overlay" in s)
    assert overlay.endswith('("0xTESTSITEKEY", "login")')


def test_turnstile_route_times_out(monkeypatch, loadix_client):
    page, clicked = LoginPage(), []
    fake_browser(monkeypatch, loadix_client, page, clicked)

    async def useless_click(target, **options):
        clicked.append(len(target.waits))
        return True

    monkeypatch.setattr(turnstile_token, "solve_turnstile_checkbox", useless_click)
    response = loadix_client.post("/loadix/turnstile")
    assert response.status_code == 502
    assert response.json()["code"] == "turnstile_timeout"
    assert clicked == [8, 24, 40, 56]


def test_turnstile_route_gives_up_shortly_after_a_widget_error(monkeypatch, loadix_client, caplog):
    class ErrorPage(LoginPage):
        async def eval_js(self, script):
            if script == "window.__lxTs || null":
                return {"status": "error", "token": None, "error": "110200"}
            return True

    page = ErrorPage()
    fake_browser(monkeypatch, loadix_client, page, [])
    response = loadix_client.post("/loadix/turnstile")
    assert response.status_code == 502
    assert response.json()["code"] == "turnstile_timeout"
    assert "110200" in response.json()["error"]
    assert len(page.waits) == 10  # 5 s, not the full 60 s
    assert "turnstile widget error" in caplog.messages
