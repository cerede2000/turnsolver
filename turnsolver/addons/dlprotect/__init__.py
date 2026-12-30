"""dl-protect addon: ``POST /resolve`` and ``GET /resolve/cache/stats``."""

from __future__ import annotations

from fastapi import Request
from pydantic import BaseModel

from turnsolver.addons.dlprotect.cache import LocalCache
from turnsolver.addons.dlprotect.resolver import DlprotectResolver, is_dlprotect_link
from turnsolver.core.registry import AddonContext, AddonManifest

__all__ = ["MANIFEST", "DlprotectResolver", "is_dlprotect_link", "register"]

MANIFEST = AddonManifest(
    name="dlprotect", requires=["turnstile"], description="dl-protect link resolver"
)


class ResolveRequest(BaseModel):
    url: str
    disable_cache: bool = False


def register(ctx: AddonContext) -> None:
    cache = LocalCache.from_env(ctx.logger)
    resolver = DlprotectResolver(ctx.app, cache)
    ctx.register_resolver(resolver.name, resolver)

    async def resolve(body: ResolveRequest, request: Request) -> dict:
        return await resolver.resolve(body.model_dump(), request.app.state.make_context())

    async def cache_stats() -> dict:
        return {"enabled": cache is not None, "entries": cache.count() if cache else 0}

    ctx.add_route("/resolve", resolve, methods=["POST"])
    ctx.add_route("/resolve/cache/stats", cache_stats, methods=["GET"])
