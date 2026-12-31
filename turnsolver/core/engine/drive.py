"""The browser-side request flow, shared by every ``Browser`` implementation.

Beyond the ``Browser``/``Page`` protocols, two things are used when present:
``browser.set_cookies(cookies, url)`` and ``page.status`` / ``page.headers``.
"""

from __future__ import annotations

import base64
import html
from urllib.parse import parse_qsl

from turnsolver.core.dto import Solution, V1Request
from turnsolver.core.engine.base import Browser, EngineError, SolveContext, merge_cookies
from turnsolver.core.solver import run_solvers


def post_data_url(url: str, post_data: str) -> str:
    """A ``data:`` page that submits ``post_data`` to ``url`` (FlareSolverr's approach)."""
    inputs = "".join(
        f'<input type="hidden" name="{html.escape(name)}" value="{html.escape(value)}">'
        for name, value in parse_qsl(post_data.removeprefix("?"), keep_blank_values=True)
    )
    page = (
        '<!DOCTYPE html><html><body><form id="f" method="POST" '
        f'action="{html.escape(url)}">{inputs}</form>'
        '<script>HTMLFormElement.prototype.submit.call(document.getElementById("f"))</script>'
        "</body></html>"
    )
    return "data:text/html;charset=utf-8;base64," + base64.b64encode(page.encode()).decode()


async def drive(browser: Browser, req: V1Request, ctx: SolveContext) -> Solution:
    url = req.url or ""
    session_cookies = ctx.session.cookies if ctx.session else None
    cookies = merge_cookies(url, session_cookies, req.cookies)
    if cookies:
        set_cookies = getattr(browser, "set_cookies", None)
        if set_cookies is None:
            raise EngineError("this browser cannot set cookies")
        await set_cookies(cookies, url)

    target = post_data_url(url, req.postData or "") if req.cmd == "request.post" else url
    await ctx.hooks.emit("pre_navigate", ctx=ctx, request=req, browser=browser)
    page = await browser.goto(target)
    await ctx.hooks.emit(
        "post_navigate", ctx=ctx, request=req, page=page, status=getattr(page, "status", 200)
    )
    await run_solvers(page, getattr(page, "status", 200), ctx)
    if req.waitInSeconds:  # lets the page's scripts run; maxTimeout still applies
        await page.wait(req.waitInSeconds)

    content = await page.content()
    solution = Solution(
        url=page.url,
        status=getattr(page, "status", 200),
        headers=dict(getattr(page, "headers", {})),
        response=content,
        cookies=await page.cookies(),
        userAgent=page.user_agent,
    )
    if req.returnOnlyCookies:
        solution.headers, solution.response = {}, ""
    return solution
