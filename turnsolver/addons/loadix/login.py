"""Log in to the Loadix API. Credentials and tokens are never logged."""

from __future__ import annotations

import re
from typing import Any

from turnsolver.addons.loadix.config import LoadixConfig
from turnsolver.addons.loadix.crypto import bip39_sign_challenge
from turnsolver.addons.loadix.errors import LoadixLoginError
from turnsolver.addons.loadix.turnstile_token import curl_options, get_turnstile_token
from turnsolver.core.engine.base import parse_proxy
from turnsolver.core.registry import AddonContext

_CHALLENGE = re.compile(r"[0-9a-fA-F]{64}")


async def loadix_login(ctx: AddonContext) -> dict:
    """``{accessToken, refreshCookie, method, user?}``."""
    config = LoadixConfig.from_env()
    if config.method is None:
        raise LoadixLoginError(
            "not_configured", "set LOADIX_MNEMONIC, or LOADIX_EMAIL and LOADIX_PASSWORD"
        )
    try:
        return await _attempt(ctx, config, None)
    except LoadixLoginError as exc:
        if exc.code != "username_required" or config.method != "bip39" or not config.username:
            raise
    # A Turnstile token and a challenge are single use: start over.
    return await _attempt(ctx, config, config.username)


async def _attempt(ctx: AddonContext, config: LoadixConfig, username: str | None) -> dict:
    from curl_cffi import requests as curl_requests  # lazy: heavy native import

    token = await get_turnstile_token(ctx)
    options = curl_options(parse_proxy(None, ctx.settings.proxy_url))
    # No User-Agent: curl_cffi sends the one matching the impersonated TLS profile.
    options["headers"] = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Origin": config.site_url,
        "Referer": f"{config.site_url}/auth/login",
    }
    async with curl_requests.AsyncSession(impersonate="chrome") as client:

        async def post(path: str, payload: dict) -> tuple[int, dict]:
            response = await client.post(f"{config.api_url}{path}", json=payload, **options)
            try:
                data = response.json()
            except ValueError:  # e.g. an HTML error page
                data = None
            return response.status_code, data if isinstance(data, dict) else {}

        if config.method == "bip39":
            status, data = await post("/api/auth/bip39/challenge", {})
            challenge = data.get("challenge")
            if not isinstance(challenge, str) or not _CHALLENGE.fullmatch(challenge):
                raise _api_error(status, data, fallback="invalid_challenge")
            public_key, signature = bip39_sign_challenge(config.mnemonic or "", challenge)
            payload = {
                "pubkey": public_key,
                "challenge": challenge.lower(),
                "signature": signature,
                "turnstileToken": token,
            }
            if username:
                payload["username"] = username
            status, data = await post("/api/auth/bip39/login", payload)
        else:
            payload = {
                "email": config.email,
                "password": config.password,
                "turnstileToken": token,
            }
            status, data = await post("/api/auth/login/email", payload)

        if status != 200 or not data.get("accessToken"):
            raise _api_error(status, data)
        cookies = "; ".join(f"{c.name}={c.value}" for c in client.cookies.jar)

    session: dict[str, Any] = {
        "accessToken": data["accessToken"],
        "refreshCookie": cookies,
        "method": config.method,
    }
    if isinstance(user := data.get("user"), dict):
        session["user"] = {"id": user.get("id"), "username": user.get("username")}
    return session


def _api_error(status: int, data: dict, *, fallback: str | None = None) -> LoadixLoginError:
    code = data.get("code") or data.get("error")
    if not code:
        code = fallback if status == 200 and fallback else f"http_{status}"
    code = str(code)[:100]
    return LoadixLoginError(code, f"Loadix refused the login: {code}")
