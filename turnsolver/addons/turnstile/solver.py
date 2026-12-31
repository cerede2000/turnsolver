"""Click the Turnstile checkbox at its on-screen position.

The checkbox lives in a cross-origin iframe the DOM cannot reach *inside*, but the
iframe element itself is in the page, so its box can be found on a screenshot
(vision path, the robust default) or read with ``getBoundingClientRect`` (DOM path,
opt-in via ``dom_click``, vision as its fallback). Either way the click is a real
mouse event: ``Page.click`` is
CDP ``Input.dispatchMouseEvent``, whose coordinates are CSS (viewport) pixels.
``getBoundingClientRect`` already returns CSS pixels, so the DOM path needs no
devicePixelRatio scaling; the vision path works in screenshot pixels and scales.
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
# The iframe element's own box, in CSS pixels, or null when it is not in the DOM yet.
_RECT_JS = (
    "(() => { const f = document.querySelector("
    "'iframe[src*=\"challenges.cloudflare.com\"]') || "
    "document.querySelector('.cf-turnstile'); if (!f) return null; "
    "const r = f.getBoundingClientRect(); "
    "return {x: r.x, y: r.y, w: r.width, h: r.height}; })()"
)
# Distance of the checkbox from the left edge of the widget (screenshot pixels for the
# vision path, CSS pixels for the DOM path; the widget's own layout is in CSS pixels).
_CHECKBOX_OFFSET_X = 22
_AFTER_CLICK_SECONDS = 2.0


async def locate_turnstile_rect(page: Page) -> dict | None:
    """The widget iframe's box in CSS pixels ``{x, y, w, h}``, or None.

    None when the iframe is not in the DOM, or the engine returns something other
    than a rect (so a page that cannot run this JS simply falls back to vision).
    """
    try:
        rect = await page.eval_js(_RECT_JS)
    except Exception:
        return None
    if not isinstance(rect, dict) or not rect.get("w") or not rect.get("h"):
        return None
    return rect


async def _click_point(page: Page, dom_click: bool) -> tuple[float, float] | None:
    """Where to click the checkbox, in CSS pixels: DOM box first, then vision."""
    if dom_click:
        rect = await locate_turnstile_rect(page)
        if rect is not None:
            return rect["x"] + _CHECKBOX_OFFSET_X, rect["y"] + rect["h"] / 2
    viewport = await page.eval_js(_VIEWPORT_JS)
    png = await page.screenshot()
    box = find_turnstile_box(png, viewport["w"], viewport["h"])
    if box is None:
        return None
    x, y, _, h, scale_x, scale_y = box
    return (x + _CHECKBOX_OFFSET_X) * scale_x, (y + h / 2) * scale_y


async def solve_turnstile_checkbox(
    page: Page,
    *,
    logger: logging.Logger | None = None,
    attempts: int = 4,
    settle: float = 8.0,
    dom_click: bool = False,
) -> bool:
    """Click the widget's checkbox. True once a click has been sent.

    False when no widget is visible, or when every click failed. Whether the
    challenge is then solved is for the caller to check.
    """
    logger = logger or logging.getLogger(__name__)
    for attempt in range(1, attempts + 1):
        point = await _click_point(page, dom_click)
        if point is None:
            logger.debug("turnstile widget not found")
            return False
        try:
            await page.click(*point)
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
        dom_click = ctx.settings.turnstile_dom_click
        if await solve_turnstile_checkbox(page, logger=ctx.logger, dom_click=dom_click):
            await page.wait(_AFTER_CLICK_SECONDS)
