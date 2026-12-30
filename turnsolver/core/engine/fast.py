"""Browserless fast path using curl_cffi with a Chrome TLS fingerprint."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from turnsolver.config import Settings
from turnsolver.core.challenge import is_challenge
from turnsolver.core.dto import Solution, V1Request
from turnsolver.core.engine.base import SolveContext, merge_cookies, request_proxy

# curl_cffi does not expose the User-Agent of an impersonation target, so we send
# this one explicitly: what we report is then exactly what was sent.
_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36"
)


class FastHTTP:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def fetch(self, req: V1Request, ctx: SolveContext) -> Solution | None:
        """Return the Solution, or None when the answer is a challenge page."""
        from curl_cffi import requests as curl_requests  # lazy: heavy native import
        from curl_cffi.requests.impersonate import DEFAULT_CHROME

        url = req.url or ""
        session = ctx.session
        user_agent = (session.user_agent if session else None) or _USER_AGENT.format(
            major=re.search(r"\d+", DEFAULT_CHROME).group()  # type: ignore[union-attr]
        )
        headers = {"User-Agent": user_agent}
        options: dict = {"headers": headers, "timeout": req.maxTimeout / 1000}
        if proxy := request_proxy(req, ctx):
            options["proxy"] = proxy.server
            if proxy.username:
                options["proxy_auth"] = (proxy.username, proxy.password or "")
        if req.cmd == "request.post":
            headers["Content-Type"] = "application/x-www-form-urlencoded"
            options["data"] = (req.postData or "").removeprefix("?")

        cookies = merge_cookies(url, session.cookies if session else None, req.cookies)
        async with curl_requests.AsyncSession(impersonate=DEFAULT_CHROME) as client:
            for cookie in cookies:
                client.cookies.set(
                    cookie["name"],
                    cookie["value"],
                    domain=cookie["domain"] or urlsplit(url).hostname or "",
                    path=cookie["path"],
                    secure=bool(cookie.get("secure")),
                )
            method = "POST" if req.cmd == "request.post" else "GET"
            response = await client.request(method, url, **options)
            received = [_cookie_dict(c) for c in client.cookies.jar]

        response_headers = {str(k): str(v) for k, v in response.headers.items()}
        if is_challenge(
            response.text,
            response.status_code,
            response_headers,
            [c["name"] for c in received],
        ):
            return None
        solution = Solution(
            url=str(response.url),
            status=response.status_code,
            headers=response_headers,
            response=response.text,
            cookies=received,
            userAgent=user_agent,
        )
        if req.returnOnlyCookies:
            solution.headers, solution.response = {}, ""
        return solution


def _cookie_dict(cookie) -> dict:
    data = {
        "name": cookie.name,
        "value": cookie.value or "",
        "domain": cookie.domain,
        "path": cookie.path,
        "secure": bool(cookie.secure),
        "httpOnly": str(getattr(cookie, "_rest", {}).get("http_only", "")) == "True",
    }
    if cookie.expires:
        data["expires"] = cookie.expires
    return data
