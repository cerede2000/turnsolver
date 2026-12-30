import asyncio

import pytest

from tests.helpers import CHALLENGE_HTML, NORMAL_HTML
from turnsolver.config import Settings
from turnsolver.core.dto import V1Request
from turnsolver.core.engine.base import EngineError
from turnsolver.core.engine.fast import FastHTTP


def request(**kwargs):
    kwargs.setdefault("cmd", "request.get")
    kwargs.setdefault("url", "http://example.test/page")
    return V1Request(**kwargs)


@pytest.fixture
def fetch(fake_curl, make_ctx):
    async def run(**kwargs):
        return await FastHTTP(Settings()).fetch(request(**kwargs), make_ctx())

    return run


async def test_challenge_page_returns_none(fetch, fake_curl):
    fake_curl.text = CHALLENGE_HTML
    assert await fetch() is None


async def test_normal_page_returns_solution(fetch, fake_curl):
    fake_curl.set_cookies = {"sid": "1"}
    solution = await fetch()
    assert solution.status == 200
    assert solution.url == "http://example.test/page"
    assert solution.response == NORMAL_HTML
    assert [c["name"] for c in solution.cookies] == ["sid"]
    call = fake_curl.calls[0]
    assert call["impersonate"].startswith("chrome")
    assert call["headers"]["User-Agent"] == solution.userAgent
    major = call["impersonate"].removeprefix("chrome").rstrip("a")
    assert f"Chrome/{major}." in solution.userAgent


@pytest.mark.parametrize(
    ("status", "text", "headers", "challenged"),
    [
        (403, "<html>cf-chl</html>", {}, True),
        (503, "<html>challenge-platform</html>", {}, True),
        (200, "<html>cf-chl challenge-platform</html>", {}, False),
        (403, "<html>forbidden</html>", {}, False),
        (403, "<html></html>", {"cf-mitigated": "challenge"}, True),
        (429, "<html>cf-chl</html>", {}, True),
        (429, "<html>rate limited</html>", {}, False),
        (200, "<html><title>Just a moment...</title></html>", {}, True),
        (404, "<script>window._cf_chl_opt={}</script>", {}, True),
    ],
)
async def test_detection(fetch, fake_curl, status, text, headers, challenged):
    fake_curl.status_code, fake_curl.text, fake_curl.headers = status, text, headers
    assert (await fetch() is None) is challenged


@pytest.mark.parametrize("name", ["cf_clearance", "cf_chl_2", "cf_chl_prog"])
async def test_blocking_status_with_challenge_cookie(fetch, fake_curl, name):
    fake_curl.status_code, fake_curl.text = 403, "<html></html>"
    fake_curl.set_cookies = {name: "x"}
    assert await fetch() is None


@pytest.mark.parametrize("name", ["__cf_bm", "__cflb", "__cfruid"])
async def test_ordinary_cloudflare_cookie_is_not_a_challenge(fetch, fake_curl, name):
    fake_curl.status_code, fake_curl.text = 403, "<html></html>"
    fake_curl.set_cookies = {name: "x"}
    solution = await fetch()
    assert solution is not None and solution.status == 403


async def test_post_proxy_cookies_and_return_only_cookies(fetch, fake_curl):
    solution = await fetch(
        cmd="request.post",
        postData="a=1",
        maxTimeout=5000,
        returnOnlyCookies=True,
        cookies=[{"name": "c", "value": "v"}],
        proxy={"url": "http://proxy.test:3128", "username": "u", "password": "p"},
    )
    call = fake_curl.calls[0]
    assert call["method"] == "POST"
    assert call["data"] == "a=1"
    assert call["headers"]["Content-Type"] == "application/x-www-form-urlencoded"
    assert call["proxy"] == "http://proxy.test:3128"
    assert call["proxy_auth"] == ("u", "p")
    assert call["timeout"] == 5
    assert call["cookies"] == {"c": "v"}
    assert solution.response == "" and solution.headers == {}
    assert solution.cookies[0]["domain"] == "example.test"


async def test_invalid_proxy(fetch):
    with pytest.raises(EngineError):
        await fetch(proxy={"url": "ftp://proxy.test"})


async def test_real_curl_cffi_against_loopback(make_ctx):
    """No fake here: checks what is really sent and parsed, on 127.0.0.1 only."""
    received = []

    async def handle(reader, writer):
        received.append((await reader.readuntil(b"\r\n\r\n")).decode())
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nContent-Type: text/html\r\n"
            b"Set-Cookie: sid=9; Path=/; HttpOnly\r\nConnection: close\r\n\r\nok"
        )
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    async with server:
        port = server.sockets[0].getsockname()[1]
        req = request(url=f"http://127.0.0.1:{port}/", cookies=[{"name": "in", "value": "1"}])
        solution = await FastHTTP(Settings()).fetch(req, make_ctx())

    assert solution.response == "ok"
    assert f"User-Agent: {solution.userAgent}\r\n" in received[0]
    assert "Cookie: in=1\r\n" in received[0]
    cookies = {c["name"]: c for c in solution.cookies}
    assert cookies["sid"]["value"] == "9" and cookies["sid"]["httpOnly"]
