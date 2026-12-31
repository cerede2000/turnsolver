import os

import pytest
from curl_cffi import requests as curl_requests
from fastapi.testclient import TestClient

from tests.helpers import CHALLENGE_HTML, NORMAL_HTML
from turnsolver.app import build_app
from turnsolver.config import Settings
from turnsolver.core.engine.base import SolveContext
from turnsolver.core.engine.fake import FakeEngine
from turnsolver.core.hooks import HookBus
from turnsolver.core.solver import BasicClearanceSolver
from turnsolver.logging import get_logger


@pytest.fixture(autouse=True)
def clean_env(monkeypatch, tmp_path):
    for name in list(os.environ):
        if name.startswith("TURNSOLVER_") and name != "TURNSOLVER_BROWSER_BIN":
            monkeypatch.delenv(name)
    # Tests stay out of /data, and only launch warm browsers when they ask for them.
    monkeypatch.setenv("TURNSOLVER_DLPROTECT_CACHE_DIR", str(tmp_path / "dlprotect-cache"))
    monkeypatch.setenv("TURNSOLVER_WARM_BROWSERS", "0")


class FakeCurl:
    """Stands in for curl_cffi's AsyncSession; no network."""

    def __init__(self):
        self.status_code = 200
        self.text = NORMAL_HTML
        self.headers = {"content-type": "text/html"}
        self.set_cookies: dict[str, str] = {}
        self.calls: list[dict] = []

    def challenge(self):
        self.status_code, self.text = 403, CHALLENGE_HTML

    def session(self, **init):
        fake = self

        class Session:
            def __init__(self):
                self.cookies = curl_requests.Cookies()

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def request(self, method, url, **options):
                sent = {c.name: c.value for c in self.cookies.jar}
                fake.calls.append(
                    {"method": method, "url": url, "cookies": sent, **init, **options}
                )
                for name, value in fake.set_cookies.items():
                    self.cookies.set(name, value, domain="example.test")
                return type(
                    "Response",
                    (),
                    {
                        "status_code": fake.status_code,
                        "text": fake.text,
                        "headers": fake.headers,
                        "url": url,
                    },
                )()

        return Session()


@pytest.fixture
def fake_curl(monkeypatch):
    fake = FakeCurl()
    monkeypatch.setattr(curl_requests, "AsyncSession", fake.session)
    return fake


@pytest.fixture
def engine():
    return FakeEngine()


@pytest.fixture
def app(engine):
    return build_app(Settings(), engine=engine)


@pytest.fixture
def client(app, fake_curl):
    return TestClient(app)


@pytest.fixture
def make_ctx():
    def factory(solvers=None, hooks=None, session=None, settings=None):
        return SolveContext(
            settings or Settings(),
            get_logger("test"),
            hooks or HookBus(),
            solvers if solvers is not None else [BasicClearanceSolver()],
            session,
        )

    return factory
