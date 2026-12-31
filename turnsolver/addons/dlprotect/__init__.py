"""dl-protect addon: ``POST /resolve`` and ``GET /resolve/cache/stats``."""

from __future__ import annotations

from fastapi import Request
from pydantic import BaseModel

from turnsolver.addons.dlprotect.cache import CacheStack, LocalCache, RemoteCache
from turnsolver.addons.dlprotect.resolver import DlprotectResolver, is_dlprotect_link
from turnsolver.core.registry import AddonContext, AddonManifest

__all__ = ["MANIFEST", "DlprotectResolver", "is_dlprotect_link", "register"]

MANIFEST = AddonManifest(
    name="dlprotect", requires=["turnstile"], description="dl-protect link resolver"
)


class ResolveRequest(BaseModel):
    url: str
    disable_cache: bool = False
    disable_remote_cache: bool = False


def register(ctx: AddonContext) -> None:
    settings = ctx.settings
    remote = None
    if settings.dlprotect_remote_cache_enabled and settings.dlprotect_remote_cache_url:
        remote = RemoteCache(
            settings.dlprotect_remote_cache_url,
            settings.dlprotect_remote_cache_timeout_s,
            ctx.logger,
        )
    cache = CacheStack(LocalCache.from_settings(settings, ctx.logger), remote)
    resolver = DlprotectResolver(ctx.app, cache)
    ctx.register_resolver(resolver.name, resolver)

    async def resolve(body: ResolveRequest, request: Request) -> dict:
        return await resolver.resolve(body.model_dump(), request.app.state.make_context())

    async def cache_stats() -> dict:
        return cache.stats()

    ctx.add_route("/resolve", resolve, methods=["POST"])
    ctx.add_route("/resolve/cache/stats", cache_stats, methods=["GET"])
