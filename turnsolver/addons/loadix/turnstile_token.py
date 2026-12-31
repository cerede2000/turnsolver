"""Obtain a Turnstile token for the Loadix site.

The widget is rendered by us, in an overlay on the site's login page (the token is
bound to the site's domain), then clicked through the turnstile addon.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Any
from urllib.parse import urljoin

from turnsolver.addons.loadix.config import LoadixConfig
from turnsolver.addons.loadix.errors import LoadixLoginError
from turnsolver.addons.turnstile import solve_turnstile_checkbox
from turnsolver.core.engine.base import Page, Proxy, parse_proxy
from turnsolver.core.registry import AddonContext

_SCRIPT_SRC = re.compile(r"<script[^>]*?\ssrc=[\"']([^\"']+\.js(?:\?[^\"']*)?)[\"']", re.I)
_SITE_KEY = re.compile(r"VITE_TURNSTILE_SITE_KEY[`\"':\s]*(0x[A-Za-z0-9_-]{10,})")
_SITE_KEY_TTL = 24 * 3600
_HTTP_SECONDS = 20

_GOTO_SECONDS = 30.0
_POLL_SECONDS = 0.5
_BODY_POLLS = 60  # 30 s
_TOKEN_POLLS = 120  # 60 s
_ERROR_POLLS = 10  # 5 s of grace: a widget error may be transient
_FIRST_CLICK_POLLS = 8  # 4 s after the widget is rendered
_CLICK_SPACING_POLLS = 16  # 8 s
_MAX_CLICKS = 4
_TOTAL_SECONDS = 150.0  # a hung browser must not hold its pool slot forever

_STATE_JS = "window.__lxTs || null"
_OVERLAY_JS = """
((siteKey, action) => {
  const state = window.__lxTs = {status: 'loading', token: null, error: null};
  document.getElementById('lx-ts-overlay')?.remove();
  const overlay = document.createElement('div');
  overlay.id = 'lx-ts-overlay';
  overlay.style.cssText = 'position:fixed;inset:0;background:#000;z-index:2147483647;'
    + 'display:flex;align-items:center;justify-content:center';
  const box = document.createElement('div');
  box.id = 'lx-ts-box';
  overlay.appendChild(box);
  document.body.appendChild(overlay);
  window.__lxTsOnload = () => {
    try {
      const options = {
        sitekey: siteKey,
        theme: 'light',
        size: 'normal',
        callback: (token) => { state.token = token; state.status = 'solved'; },
        'error-callback': (code) => {
          state.status = 'error'; state.error = String(code); return true;
        },
        'expired-callback': () => { state.token = null; state.status = 'expired'; },
        'timeout-callback': () => { state.status = 'timeout'; },
      };
      if (action) options.action = action;
      window.turnstile.render(box, options);
      if (state.status === 'loading') state.status = 'rendered';
    } catch (e) {
      state.status = 'error'; state.error = String(e);
    }
  };
  if (window.turnstile) {
    window.__lxTsOnload();
  } else {
    const script = document.createElement('script');
    script.src = 'https://challenges.cloudflare.com/turnstile/v0/api.js'
      + '?onload=__lxTsOnload&render=explicit';
    script.async = true;
    document.head.appendChild(script);
  }
  return true;
})
"""

# site URL -> (key, time read)
_site_keys: dict[str, tuple[str, float]] = {}


def curl_options(proxy: Proxy | None) -> dict[str, Any]:
    options: dict[str, Any] = {"timeout": _HTTP_SECONDS}
    if proxy:
        options["proxy"] = proxy.server
        if proxy.username:
            options["proxy_auth"] = (proxy.username, proxy.password or "")
    return options


async def get_site_key(config: LoadixConfig, proxy: Proxy | None = None) -> str:
    """The key read from the site's JS bundle, else the configured one.

    Only a key actually read is cached: a failed read is retried next time.
    """
    cached = _site_keys.get(config.site_url)
    if cached and time.monotonic() - cached[1] < _SITE_KEY_TTL:
        return cached[0]
    try:
        key = await _read_site_key(config.site_url, curl_options(proxy))
    except Exception:  # the known key still works
        key = None
    if key is None:
        return config.turnstile_site_key
    _site_keys[config.site_url] = (key, time.monotonic())
    return key


async def _read_site_key(site_url: str, options: dict[str, Any]) -> str | None:
    from curl_cffi import requests as curl_requests  # lazy: heavy native import

    async with curl_requests.AsyncSession(impersonate="chrome") as client:
        index = await client.get(f"{site_url}/", **options)
        for source in _SCRIPT_SRC.findall(index.text):
            bundle = await client.get(urljoin(f"{site_url}/", source), **options)
            if match := _SITE_KEY.search(bundle.text):
                return match.group(1)
    return None


async def get_turnstile_token(
    ctx: AddonContext, config: LoadixConfig, action: str | None = None
) -> str:
    proxy = parse_proxy(None, ctx.settings.proxy_url)
    site_key = await get_site_key(config, proxy)
    try:
        return await asyncio.wait_for(
            _browse(ctx, proxy, config.site_url, site_key, action), _TOTAL_SECONDS
        )
    except TimeoutError:
        raise LoadixLoginError("turnstile_timeout", "no Turnstile token in time") from None


async def _browse(
    ctx: AddonContext, proxy: Proxy | None, site_url: str, site_key: str, action: str | None
) -> str:
    async with ctx.app.state.pool.acquire(proxy) as browser:
        page = await asyncio.wait_for(browser.goto(f"{site_url}/auth/login"), _GOTO_SECONDS)
        for _ in range(_BODY_POLLS):
            if await _evaluate(page, "!!document.body"):
                break
            await page.wait(_POLL_SECONDS)
        else:
            raise LoadixLoginError("turnstile_timeout", "the login page did not load")
        await page.eval_js(f"{_OVERLAY_JS}({json.dumps(site_key)}, {json.dumps(action)})")
        return await _wait_token(ctx, page)


async def _wait_token(ctx: AddonContext, page: Page) -> str:
    clicks = 0
    next_click: int | None = None
    status = "loading"
    error: str | None = None
    give_up: int | None = None
    for poll in range(_TOKEN_POLLS):
        state = await _evaluate(page, _STATE_JS) or {}
        if token := state.get("token"):
            return token
        status = state.get("status") or status
        if (reported := state.get("error")) and reported != error:
            error = reported
            ctx.logger.warning("turnstile widget error", extra={"widget_error": error})
        if status != "error":
            give_up = None
        elif give_up is None:
            give_up = poll + _ERROR_POLLS
        elif poll >= give_up:
            break
        if status == "rendered":
            if next_click is None:
                next_click = poll + _FIRST_CLICK_POLLS
            elif poll >= next_click and clicks < _MAX_CLICKS:
                if await solve_turnstile_checkbox(
                    page,
                    logger=ctx.logger,
                    attempts=1,
                    dom_click=ctx.settings.turnstile_dom_click,
                ):
                    clicks += 1
                    next_click = poll + _CLICK_SPACING_POLLS
                else:  # not painted yet
                    next_click = poll + 2
        await page.wait(_POLL_SECONDS)
    detail = f"widget status: {status}" + (f", error: {error}" if error else "")
    raise LoadixLoginError("turnstile_timeout", f"no Turnstile token ({detail})")


async def _evaluate(page: Page, script: str) -> Any:
    try:
        return await page.eval_js(script)
    except Exception:  # document being replaced
        return None
