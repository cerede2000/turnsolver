"""Follow a dl-protect link in a pool browser and return its destination."""

from __future__ import annotations

import asyncio
import contextlib
import random
import re
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI

from turnsolver.addons.dlprotect.cache import CacheStack
from turnsolver.addons.turnstile import find_turnstile_box, solve_turnstile_checkbox
from turnsolver.core.engine.base import Page, SolveContext, parse_proxy
from turnsolver.logging import redact_text

_HOSTNAME = re.compile(r"^(www\.)?dl-protect\.[a-z]+$")

_BODY_JS = "!!document.body"
_TURNSTILE_JS = "!!document.querySelector('.cf-turnstile')"
_VIEWPORT_JS = "({w: window.innerWidth, h: window.innerHeight})"
_BUTTON_JS = (
    "(() => { const b = document.getElementById('subButton');"
    " return {exists: !!b, disabled: b ? b.disabled : true}; })()"
)
_CLICK_JS = "document.getElementById('subButton').click()"
_DEST_JS = "document.querySelector('main.content-centered div.dest-box a.dest-url')?.href || null"

_POLL_SECONDS = 0.5
_GOTO_SECONDS = 30.0
_BODY_SECONDS = 30.0
_STILL_POLLS = 16  # click anyway if the widget still moves 8 s after showing up
_STILL_DIFF = 0.1  # mean grey-level difference; a spinner is above, a still box is 0
_CLICK_SPACING_POLLS = 16  # 8 s
_MAX_CLICKS = 4
_BUTTON_SECONDS = 60.0  # dl-protect's own timer/challenge can run ~30s+ in a container
_DEST_SECONDS = 15.0
_TOTAL_SECONDS = 180.0  # a hung browser must not hold its pool slot forever


def is_dlprotect_link(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme in {"http", "https"} and bool(_HOSTNAME.match(parts.hostname or ""))


class ResolveError(RuntimeError):
    """The link could not be resolved; the message is returned to the caller."""


class DlprotectResolver:
    name = "dlprotect"

    def __init__(self, app: FastAPI, cache: CacheStack | None = None) -> None:
        self.app = app
        self.cache = cache

    async def purge(self) -> int:
        """Periodic maintenance: delete the cache entries past their TTL or cap."""
        return await self.cache.purge() if self.cache is not None else 0

    async def close(self) -> None:
        """Shutdown: settle the cache writes still in flight."""
        if self.cache is not None:
            await self.cache.close()

    async def resolve(self, params: dict, ctx: SolveContext) -> dict:
        """``{resolved_url, cached}``, plus ``error`` when the link is returned as is."""
        url = params.get("url") or ""
        if not is_dlprotect_link(url):
            return _failure(url, "not a dl-protect link")
        use_cache = not params.get("disable_cache")
        use = {
            "use_local": use_cache,
            "use_remote": use_cache and not params.get("disable_remote_cache"),
        }
        if self.cache is not None:
            hit, source = await self.cache.get(url, **use)
            if hit:
                return {"resolved_url": hit, "cached": True, "cache_source": source}
        try:
            resolved = await asyncio.wait_for(self._browse(url, ctx), _TOTAL_SECONDS)
        except TimeoutError:
            return _failure(url, "timeout")
        except ResolveError as exc:
            return _failure(url, str(exc))
        except Exception as exc:
            ctx.logger.warning("dlprotect resolution failed", extra={"error": type(exc).__name__})
            return _failure(url, f"{type(exc).__name__}: {redact_text(str(exc))[:300]}")
        if self.cache is not None:
            await self.cache.put(url, resolved, **use)
        return {"resolved_url": resolved, "cached": False}

    async def _browse(self, url: str, ctx: SolveContext) -> str:
        proxy = parse_proxy(None, ctx.settings.proxy_url)
        async with self.app.state.pool.acquire(proxy) as browser:
            page = await asyncio.wait_for(browser.goto(url), _GOTO_SECONDS)
            if not await _poll(page, _BODY_JS, bool, _BODY_SECONDS):
                raise ResolveError("timeout waiting for the page")
            await _pause(page)
            if await page.eval_js(_TURNSTILE_JS):
                enabled = await _solve_widget(page, ctx)
            else:
                enabled = await _poll(page, _BUTTON_JS, _enabled, _BUTTON_SECONDS)
            if not enabled:
                raise ResolveError("timeout waiting for #subButton to be enabled")
            await _pause(page)
            with contextlib.suppress(Exception):  # the click may replace the document
                await page.eval_js(_CLICK_JS)
            destination = await _poll(page, _DEST_JS, _is_destination, _DEST_SECONDS)
            if not destination:
                raise ResolveError("timeout waiting for the destination link")
            return destination


async def _solve_widget(page: Page, ctx: SolveContext) -> bool:
    """Click the widget until ``#subButton`` is enabled; False if it never is.

    A box is painted while Cloudflare is still "Verifying..." and a click there is
    lost: the first click waits for its spinner to stop (two identical captures),
    and more follow. A click sent does not mean solved, only the button tells. The
    widget may also pass on its own.
    """
    clicks = 0
    next_click: int | None = None
    shown: int | None = None  # the poll where the widget was first painted
    previous = None
    for poll in range(int(_BUTTON_SECONDS / _POLL_SECONDS)):
        if next_click is None:
            image = await _widget_image(page)
            if image is not None:
                shown = poll if shown is None else shown
                if _is_still(previous, image) or poll - shown >= _STILL_POLLS:
                    next_click = poll
            previous = image
        if next_click is not None and poll >= next_click and clicks < _MAX_CLICKS:
            if await solve_turnstile_checkbox(
                page, logger=ctx.logger, attempts=1, dom_click=ctx.settings.turnstile_dom_click
            ):
                clicks += 1
                next_click = poll + _CLICK_SPACING_POLLS
            else:  # not painted any more, or the click failed
                next_click = poll + 2
        if await _poll(page, _BUTTON_JS, _enabled, _POLL_SECONDS):  # one look, then a wait
            return True
    return False


async def _widget_image(page: Page) -> Any:
    """The widget's grey pixels on a screenshot, or None when it is not painted."""
    viewport = await page.eval_js(_VIEWPORT_JS)
    png = await page.screenshot()
    box = find_turnstile_box(png, viewport["w"], viewport["h"])
    if box is None:
        return None
    import cv2  # lazy: the 'vision' extra
    import numpy as np

    x, y, w, h = box[:4]
    return cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_GRAYSCALE)[y : y + h, x : x + w]


def _is_still(previous: Any, image: Any) -> bool:
    if previous is None or previous.shape != image.shape:
        return False
    import cv2

    return cv2.absdiff(previous, image).mean() < _STILL_DIFF


async def _poll(page: Page, script: str, done: Callable[[Any], bool], seconds: float) -> Any:
    """The first value of ``script`` accepted by ``done``, or None."""
    for _ in range(int(seconds / _POLL_SECONDS)):
        try:
            value = await page.eval_js(script)
        except Exception:  # document being replaced
            value = None
        if done(value):
            return value
        await page.wait(_POLL_SECONDS)
    return None


async def _pause(page: Page) -> None:
    await page.wait(random.uniform(0.2, 1.5))


def _enabled(button: Any) -> bool:
    return bool(button) and button["exists"] and not button["disabled"]


def _is_destination(href: Any) -> bool:
    return (
        isinstance(href, str)
        and href.startswith(("http://", "https://"))
        and not is_dlprotect_link(href)
    )


def _failure(url: str, error: str) -> dict:
    return {"resolved_url": url, "cached": False, "error": error}
