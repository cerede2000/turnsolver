"""End-to-end with a real Chrome/Chromium against a loopback server."""

import os
import shutil
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from turnsolver.config import Settings
from turnsolver.core.dto import V1Request
from turnsolver.core.engine.browser import NodriverPool, list_processes
from turnsolver.core.engine.drive import post_data_url


def find_browser() -> str | None:
    candidates = [
        os.environ.get("TURNSOLVER_BROWSER_BIN"),
        *(shutil.which(n) for n in ("chromium", "chromium-browser", "google-chrome")),
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
    ]
    return next((c for c in candidates if c and Path(c).exists()), None)


BROWSER = find_browser()
pytestmark = [
    pytest.mark.browser,
    pytest.mark.skipif(BROWSER is None, reason="no Chrome/Chromium found"),
]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, body: str):
        data = f"<html><head><title>T</title></head><body>{body}</body></html>".encode()
        self.send_response(201)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Set-Cookie", "served=1; Path=/")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/slow":
            time.sleep(1)
        self._send(f"got {self.headers.get('Cookie')}")

    def do_POST(self):
        length = int(self.headers["Content-Length"])
        self._send(f"posted {self.rfile.read(length).decode()}")


@pytest.fixture
def server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}/"
    httpd.shutdown()


def own_processes():
    return [c for _, c in list_processes() if f"turnsolver-{os.getpid()}-" in c]


async def test_get_post_and_cleanup(server, make_ctx):
    pool = NodriverPool(Settings(browser_bin=BROWSER, max_browsers=1))
    cookie = {"name": "given", "value": "7"}
    solution = await pool.fetch(
        V1Request(cmd="request.get", url=server, cookies=[cookie]), make_ctx()
    )
    assert solution.status == 201
    assert "given=7" in solution.response
    assert {"given", "served"} <= {c["name"] for c in solution.cookies}
    assert "Headless" not in solution.userAgent

    solution = await pool.fetch(
        V1Request(cmd="request.post", url=server, postData="a=1&b=2"), make_ctx()
    )
    assert "posted a=1&amp;b=2" in solution.response

    async with pool.acquire() as browser:
        page = await browser.goto(server)
        assert page.url == server
        assert await page.eval_js("1 + 1") == 2
        assert (await page.screenshot()).startswith(b"\x89PNG")
        await page.click(1, 1)
        # Reusing a browser (sessions) must never return the previous document.
        page = await browser.goto(server + "slow")
        assert page.url == server + "slow"
        page = await browser.goto(post_data_url(server, "c=3"))
        assert "posted c=3" in await page.content()

    assert pool.in_use == 0
    assert own_processes() == []
