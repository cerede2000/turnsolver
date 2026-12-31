"""Application factory.

Addons receive an ``AddonContext``; at request time they reach the core services
through ``app.state``:

- ``make_context(session=None) -> SolveContext``
- ``pool``: ``NodriverPool`` (``async with pool.acquire(proxy) as browser``)
- ``engine``, ``fast``, ``sessions``, ``hooks``, ``solvers``, ``resolvers``
"""

from __future__ import annotations

import asyncio
import contextlib

from fastapi import FastAPI

from turnsolver import __version__
from turnsolver.config import Settings
from turnsolver.core import api
from turnsolver.core.clearance_cache import ClearanceCache
from turnsolver.core.engine.base import Engine, SolveContext
from turnsolver.core.engine.browser import NodriverPool
from turnsolver.core.engine.fast import FastHTTP
from turnsolver.core.hooks import HookBus
from turnsolver.core.registry import AddonContext, load_addons
from turnsolver.core.sessions import Session, SessionStore
from turnsolver.core.solver import BasicClearanceSolver
from turnsolver.logging import get_logger, setup_logging

_MAINTENANCE_SECONDS = 30


async def _keep_warm(pool: NodriverPool, idle_seconds: int) -> None:
    """Close the warm browsers of an idle pool, else launch the missing ones."""
    if idle_seconds and pool.in_use == 0 and pool.idle_for() >= idle_seconds:
        await pool.close_warm()
    else:
        await pool.refill_warm()


def build_app(settings: Settings | None = None, *, engine: Engine | None = None) -> FastAPI:
    settings = settings or Settings()
    setup_logging(settings.log_level)
    logger = get_logger("core")

    hooks = HookBus()
    solvers = [BasicClearanceSolver()]
    pool = NodriverPool(settings)
    sessions = SessionStore(release=pool.release, default_ttl_minutes=settings.session_ttl_minutes)

    async def maintain() -> None:
        while True:
            try:
                await sessions.purge_expired()
                await state.clearance.purge()
                await pool.reap()
                for resolver in list(state.resolvers.values()):
                    if purge := getattr(resolver, "purge", None):
                        await purge()
                # Last: a launch may take a while.
                await _keep_warm(pool, settings.warm_idle_seconds)
            except Exception as exc:
                logger.warning("maintenance failed", extra={"error": type(exc).__name__})
            await asyncio.sleep(_MAINTENANCE_SECONDS)

    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI):
        task = asyncio.create_task(maintain())
        pool.warm_up()
        try:
            yield
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
            await sessions.close()
            await pool.close()
            for resolver in list(state.resolvers.values()):
                if close := getattr(resolver, "close", None):
                    await close()

    app = FastAPI(title="turnsolver", version=__version__, lifespan=lifespan)
    state = app.state
    state.settings = settings
    state.hooks = hooks
    state.solvers = solvers
    state.resolvers = {}
    state.sessions = sessions
    state.pool = pool
    state.engine = engine or pool
    state.fast = FastHTTP(settings)
    state.clearance = ClearanceCache(settings)
    state.metrics = api.Metrics(lambda: pool.in_use, lambda: pool.ready)

    def make_context(session: Session | None = None) -> SolveContext:
        return SolveContext(settings, get_logger("solve"), hooks, solvers, session)

    state.make_context = make_context
    app.include_router(api.router)

    def addon_context(name: str) -> AddonContext:
        return AddonContext(
            app, settings, get_logger(f"addons.{name}"), hooks, solvers, state.resolvers
        )

    state.addons = load_addons(addon_context, settings.addons_enabled)
    logger.info("addons loaded", extra={"addons": state.addons})
    return app
