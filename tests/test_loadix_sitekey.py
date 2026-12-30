import pytest
from curl_cffi import requests as curl_requests

from turnsolver.addons.loadix import turnstile_token
from turnsolver.addons.loadix.config import LoadixConfig

SITE = "https://loadix.example"
INDEX = '<html><script type="module" crossorigin src="/assets/index-1.js"></script></html>'
BUNDLE = 'x={VITE_TURNSTILE_SITE_KEY:`0x4AAAAAAAbundleKey_1`,OTHER:"y"}'


@pytest.fixture(autouse=True)
def empty_cache(monkeypatch):
    monkeypatch.setattr(turnstile_token, "_site_keys", {})


def serve(monkeypatch, pages):
    calls = []

    class Session:
        def __init__(self, **init):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def get(self, url, **options):
            calls.append(url)
            return type("Response", (), {"text": pages[url]})()

    monkeypatch.setattr(curl_requests, "AsyncSession", Session)
    return calls


async def test_reads_the_key_from_the_bundle_and_caches_it(monkeypatch):
    calls = serve(monkeypatch, {f"{SITE}/": INDEX, f"{SITE}/assets/index-1.js": BUNDLE})
    config = LoadixConfig(site_url=SITE)
    assert await turnstile_token.get_site_key(config) == "0x4AAAAAAAbundleKey_1"
    assert await turnstile_token.get_site_key(config) == "0x4AAAAAAAbundleKey_1"
    assert len(calls) == 2


@pytest.mark.parametrize(
    "pages",
    [{f"{SITE}/": INDEX, f"{SITE}/assets/index-1.js": "nothing here"}, {}],
    ids=["no key in the bundle", "site unreachable"],
)
async def test_fallback_is_not_cached(monkeypatch, pages):
    calls = serve(monkeypatch, pages)
    config = LoadixConfig(site_url=SITE)
    assert await turnstile_token.get_site_key(config) == config.turnstile_site_key
    first = len(calls)
    await turnstile_token.get_site_key(config)
    assert len(calls) == 2 * first
