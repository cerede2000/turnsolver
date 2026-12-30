"""Loadix addon: ``/loadix/status``, ``/loadix/login`` and ``/loadix/turnstile``.

Login needs the ``loadix`` extra (bip39 signature) and, to click the widget, the
``vision`` and ``browser`` extras.
"""

from __future__ import annotations

from collections.abc import Awaitable

from fastapi.responses import JSONResponse
from pydantic import BaseModel

from turnsolver.addons.loadix.config import LoadixConfig
from turnsolver.addons.loadix.errors import LoadixLoginError
from turnsolver.addons.loadix.login import loadix_login
from turnsolver.addons.loadix.turnstile_token import get_turnstile_token
from turnsolver.core.engine.base import EngineError
from turnsolver.core.registry import AddonContext, AddonManifest
from turnsolver.logging import redact_text

__all__ = ["MANIFEST", "LoadixLoginError", "loadix_login", "register"]

MANIFEST = AddonManifest(name="loadix", requires=["turnstile"], description="Loadix login")


class TurnstileRequest(BaseModel):
    action: str | None = None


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
    status = 503 if code == "not_configured" else 502
    return JSONResponse({"error": message, "code": code}, status_code=status)


def register(ctx: AddonContext) -> None:
    async def status() -> dict:
        config = LoadixConfig.from_env()
        return {
            "configured": config.method is not None,
            "method": config.method,
            "site_url": config.site_url,
            "api_url": config.api_url,
        }

    async def login() -> JSONResponse:
        return await _answer(ctx, loadix_login(ctx))

    async def turnstile(body: TurnstileRequest | None = None) -> JSONResponse:
        async def work() -> dict:
            return {"token": await get_turnstile_token(ctx, body.action if body else None)}

        return await _answer(ctx, work())

    ctx.add_route("/loadix/status", status, methods=["GET"])
    ctx.add_route("/loadix/login", login, methods=["POST"])
    ctx.add_route("/loadix/turnstile", turnstile, methods=["POST"])
