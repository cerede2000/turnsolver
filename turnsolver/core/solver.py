"""Challenge solving: the addon-facing protocols and the default clearance solver."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol, runtime_checkable

from turnsolver.core.challenge import is_challenge

if TYPE_CHECKING:
    from turnsolver.core.engine.base import Page, SolveContext

_POLL_SECONDS = 0.5


@runtime_checkable
class ChallengeSolver(Protocol):
    name: str
    priority: int  # lower runs first

    def matches(self, page: Page, resp_status: int) -> bool: ...

    async def solve(self, page: Page, ctx: SolveContext) -> None: ...


@runtime_checkable
class Resolver(Protocol):
    name: str

    async def resolve(self, params: dict, ctx: SolveContext) -> dict: ...


async def is_cleared(page: Page) -> bool:
    """True once a document is loaded and no longer looks like a challenge page.

    A ``cf_clearance`` cookie alone is not trusted: it may be stale, or set just
    before the real page finishes loading.
    """
    html = await page.content()
    return bool(html) and not is_challenge(html)


class BasicClearanceSolver:
    """Fallback: give the browser time to pass the challenge on its own.

    Each call waits a bounded time so that higher priority solvers get retried.
    """

    name = "basic_clearance"
    priority = 1000
    step_seconds = 5.0

    def matches(self, page: Page, resp_status: int) -> bool:
        return True

    async def solve(self, page: Page, ctx: SolveContext) -> None:
        for _ in range(int(self.step_seconds / _POLL_SECONDS)):
            if await is_cleared(page):
                return
            await page.wait(_POLL_SECONDS)


async def run_solvers(page: Page, status: int, ctx: SolveContext) -> bool:
    """Run matching solvers until the challenge is gone.

    Returns False when there was no challenge. Never gives up by itself: the
    caller bounds it with ``maxTimeout``.
    """
    if not is_challenge(await page.content(), status):
        return False
    await ctx.hooks.emit("on_challenge", ctx=ctx, page=page, status=status)
    solvers = sorted(ctx.solvers, key=lambda s: s.priority)
    while True:
        for solver in solvers:
            if not solver.matches(page, status):
                continue
            try:
                await solver.solve(page, ctx)
            except Exception as exc:  # one broken addon must not block the others
                ctx.logger.warning(
                    "challenge solver failed",
                    extra={"solver": solver.name, "error": type(exc).__name__},
                )
            if await is_cleared(page):
                return True
        if await is_cleared(page):
            return True
        await page.wait(_POLL_SECONDS)
