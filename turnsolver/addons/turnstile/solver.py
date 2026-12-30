"""Click the Turnstile checkbox at its on-screen position.

The checkbox lives in a cross-origin iframe the DOM cannot reach, so it is found
on a screenshot and clicked with a real mouse event (``Page.click`` is CDP
``Input.dispatchMouseEvent``).
"""

from __future__ import annotations

import logging

from turnsolver.addons.turnstile.vision import find_turnstile_box
from turnsolver.core.engine.base import Page, SolveContext

_VIEWPORT_JS = "({w: window.innerWidth, h: window.innerHeight})"
_PROBE_JS = (
    "!!document.querySelector('.cf-turnstile') || "
    "!!document.querySelector('iframe[src*=\"challenges.cloudflare.com/turnstile\"]')"
)
# Distance of the checkbox from the left edge of the widget, in screenshot pixels.
_CHECKBOX_OFFSET_X = 22
_AFTER_CLICK_SECONDS = 2.0


async def solve_turnstile_checkbox(
    page: Page,
    *,
    logger: logging.Logger | None = None,
    attempts: int = 4,
    settle: float = 8.0,
) -> bool:
    """Click the widget's checkbox. True once a click has been sent.

    False when no widget is visible, or when every click failed. Whether the
    challenge is then solved is for the caller to check.
    """
    logger = logger or logging.getLogger(__name__)
    for attempt in range(1, attempts + 1):
        viewport = await page.eval_js(_VIEWPORT_JS)
        png = await page.screenshot()
        box = find_turnstile_box(png, viewport["w"], viewport["h"])
        if box is None:
            logger.debug("turnstile widget not found")
            return False
        x, y, _, h, scale_x, scale_y = box
        try:
            await page.click((x + _CHECKBOX_OFFSET_X) * scale_x, (y + h / 2) * scale_y)
        except Exception as exc:
            logger.warning(
                "turnstile click failed",
                extra={"attempt": attempt, "error": type(exc).__name__},
            )
            if attempt < attempts:
                await page.wait(settle)
        else:
            logger.debug("turnstile checkbox clicked")
            return True
    return False


class TurnstileSolver:
    name = "turnstile"
    priority = 100

    def matches(self, page: Page, resp_status: int) -> bool:
        # Only asked once the core has seen a challenge; the DOM is probed in solve().
        return True

    async def solve(self, page: Page, ctx: SolveContext) -> None:
        if not await page.eval_js(_PROBE_JS):
            return
        if await solve_turnstile_checkbox(page, logger=ctx.logger):
            await page.wait(_AFTER_CLICK_SECONDS)
