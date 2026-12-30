"""Loadix addon: ``/loadix/status``, ``/loadix/login`` and ``/loadix/turnstile``.

The caller sends its credentials in the body of each login request.

Login needs the ``loadix`` extra (bip39 signature) and, to click the widget, the
``vision`` and ``browser`` extras.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable

from fastapi import Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from turnsolver.addons.loadix.config import LoadixConfig
from turnsolver.addons.loadix.errors import LoadixLoginError
from turnsolver.addons.loadix.login import loadix_login
from turnsolver.addons.loadix.turnstile_token import get_turnstile_token
from turnsolver.core.engine.base import EngineError
from turnsolver.core.registry import AddonContext, AddonManifest
from turnsolver.logging import redact_text

__all__ = ["MANIFEST", "LoadixLoginError", "loadix_login", "register"]

MANIFEST = AddonManifest(name="loadix", requires=["turnstile"], description="Loadix login")


class LoginRequest(BaseModel):
    mnemonic: str | None = Field(default=None, repr=False)
    email: str | None = Field(default=None, repr=False)
    password: str | None = Field(default=None, repr=False)
    username: str | None = Field(default=None, repr=False)
    site_url: str | None = None
    api_url: str | None = None
    site_key: str | None = None


class TurnstileRequest(BaseModel):
    action: str | None = None
    site_url: str | None = None
    site_key: str | None = None


_STATUS = {"invalid_request": 400, "no_credentials": 400}


def _login_config(body: bytes) -> LoadixConfig:
    # Validated here: FastAPI's 422 answer would echo the submitted credentials.
    try:
        data = LoginRequest.model_validate(json.loads(body) if body else {})
    except ValueError:
        raise LoadixLoginError("invalid_request", "invalid request body") from None
    config = LoadixConfig.from_caller(**data.model_dump())
    if config.method is None:
        raise LoadixLoginError(
            "no_credentials", "send a mnemonic, or an email and a password, in the request body"
        )
    return config


async def _answer(ctx: AddonContext, work: Awaitable[dict]) -> JSONResponse:
    try:
        return JSONResponse(await work)
    except LoadixLoginError as exc:
        code, message = exc.code, str(exc)
    except EngineError as exc:
        code, message = "browser_error", redact_text(str(exc))
    except ImportError as exc:
        code, message = "missing_dependency", f"missing module: {exc.name}"
    except Exception as exc:
        # The exception text could quote a request: report its type only.
        code, message = "internal_error", type(exc).__name__
    ctx.logger.warning("loadix request failed", extra={"code": code})
    return JSONResponse({"error": message, "code": code}, status_code=_STATUS.get(code, 502))


def register(ctx: AddonContext) -> None:
    async def status() -> dict:
        defaults = LoadixConfig()
        return {
            "credentials": "per-request",
            "methods": ["bip39", "email"],
            "site_url": defaults.site_url,
            "api_url": defaults.api_url,
        }

    async def login(request: Request) -> JSONResponse:
        async def work() -> dict:
            return await loadix_login(ctx, _login_config(await request.body()))

        return await _answer(ctx, work())

    async def turnstile(body: TurnstileRequest | None = None) -> JSONResponse:
        data = body or TurnstileRequest()

        async def work() -> dict:
            config = LoadixConfig.from_caller(site_url=data.site_url, site_key=data.site_key)
            return {"token": await get_turnstile_token(ctx, config, data.action)}

        return await _answer(ctx, work())

    ctx.add_route("/loadix/status", status, methods=["GET"])
    ctx.add_route(
        "/loadix/login",
        login,
        methods=["POST"],
        openapi_extra={
            "requestBody": {
                "content": {"application/json": {"schema": LoginRequest.model_json_schema()}}
            }
        },
    )
    ctx.add_route("/loadix/turnstile", turnstile, methods=["POST"])
