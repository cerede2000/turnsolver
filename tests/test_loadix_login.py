import contextlib
import hashlib
import importlib.util
import logging

import pytest
from curl_cffi import requests as curl_requests
from fastapi.testclient import TestClient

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
                        self.cookies.set("refresh", "r1", domain="api.example")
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

    async def token(ctx, action=None):
        calls.append(action)
        return "tok"

    monkeypatch.setattr(login, "get_turnstile_token", token)
    return calls


@pytest.fixture
def loadix_client():
    return TestClient(build_app(Settings()))


def test_status(monkeypatch, loadix_client):
    assert loadix_client.get("/loadix/status").json() == {
        "configured": False,
        "method": None,
        "site_url": "https://loadix.cc",
        "api_url": "https://api.loadix.cc",
    }
    monkeypatch.setenv("LOADIX_EMAIL", "a@example.test")
    assert loadix_client.get("/loadix/status").json()["configured"] is False
    monkeypatch.setenv("LOADIX_PASSWORD", "pw")
    assert loadix_client.get("/loadix/status").json()["method"] == "email"
    monkeypatch.setenv("LOADIX_MNEMONIC", MNEMONIC)
    body = loadix_client.get("/loadix/status").json()
    assert body["configured"] is True and body["method"] == "bip39"


@needs_ecdsa
def test_bip39_login(monkeypatch, fake_api, tokens, loadix_client, caplog):
    monkeypatch.setenv("LOADIX_MNEMONIC", MNEMONIC)
    monkeypatch.setenv("LOADIX_API_URL", "https://api.example/")
    api = fake_api()
    with caplog.at_level(logging.DEBUG):
        response = loadix_client.post("/loadix/login")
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
def test_username_required_is_retried_with_a_new_token(
    monkeypatch, fake_api, tokens, loadix_client
):
    monkeypatch.setenv("LOADIX_MNEMONIC", MNEMONIC)
    monkeypatch.setenv("LOADIX_USERNAME", "neo")
    api = fake_api((400, {"code": "username_required"}), (200, {"accessToken": "access"}))
    assert loadix_client.post("/loadix/login").json()["accessToken"] == "access"
    first, second = api.logins_sent()
    assert "username" not in first and second["username"] == "neo"
    assert len(tokens) == 2


def test_email_login_and_refusal(monkeypatch, fake_api, tokens, loadix_client):
    monkeypatch.setenv("LOADIX_EMAIL", "a@example.test")
    monkeypatch.setenv("LOADIX_PASSWORD", "pw")
    api = fake_api((401, {"error": "invalid_credentials"}))
    response = loadix_client.post("/loadix/login")
    assert response.status_code == 502
    assert response.json()["code"] == "invalid_credentials"
    assert api.posts[0][0].endswith("/api/auth/login/email")
    # The User-Agent is left to curl_cffi, so that it matches the TLS fingerprint.
    assert api.inits == [{"impersonate": "chrome"}]
    assert set(api.posts[0][2]) == {"Accept", "Content-Type", "Origin", "Referer"}
    assert api.posts[0][1] == {
        "email": "a@example.test",
        "password": "pw",
        "turnstileToken": "tok",
    }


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
