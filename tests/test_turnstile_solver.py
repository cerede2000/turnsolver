import importlib.util

import pytest

from tests.helpers import CHALLENGE_HTML, make_png
from turnsolver.addons.turnstile import TurnstileSolver, solve_turnstile_checkbox
from turnsolver.core.engine.fake import FakePage

pytestmark = pytest.mark.skipif(
    importlib.util.find_spec("cv2") is None, reason="needs the 'vision' extra"
)

WIDGET = (490, 368, 300, 65)
# Screenshot at twice the viewport size (devicePixelRatio 2).
EXPECTED_CLICK = ((490 + 22) * 0.5, (368 + 65 / 2) * 0.5)


class WidgetPage(FakePage):
    def __init__(self, rect=WIDGET, *, present=True, click_failures=0):
        super().__init__(contents=[CHALLENGE_HTML])
        self.png = make_png(rect)
        self.present = present
        self.click_failures = click_failures

    async def screenshot(self):
        return self.png

    async def eval_js(self, script):
        self.scripts.append(script)
        if "innerWidth" in script:
            return {"w": 640, "h": 400}
        return self.present

    async def click(self, x, y):
        if self.click_failures:
            self.click_failures -= 1
            raise RuntimeError("target closed")
        await super().click(x, y)


async def test_clicks_the_checkbox_in_viewport_pixels():
    page = WidgetPage()
    assert await solve_turnstile_checkbox(page)
    assert len(page.clicks) == 1
    assert page.clicks[0] == pytest.approx(EXPECTED_CLICK, abs=2)


async def test_no_widget_means_no_click():
    page = WidgetPage(rect=None)
    assert not await solve_turnstile_checkbox(page)
    assert page.clicks == []


async def test_failed_clicks_are_retried_after_settling():
    page = WidgetPage(click_failures=2)
    assert await solve_turnstile_checkbox(page, settle=0)
    assert len(page.clicks) == 1
    assert page.waits == [0, 0]


async def test_gives_up_after_the_last_attempt():
    page = WidgetPage(click_failures=9)
    assert not await solve_turnstile_checkbox(page, attempts=3, settle=0)
    assert page.click_failures == 6
    assert page.waits == [0, 0]


async def test_solver_clicks_when_the_dom_has_a_widget(make_ctx):
    page = WidgetPage()
    solver = TurnstileSolver()
    assert solver.matches(page, 403)
    await solver.solve(page, make_ctx())
    assert len(page.clicks) == 1


async def test_solver_leaves_other_challenges_alone(make_ctx):
    page = WidgetPage(present=False)
    await TurnstileSolver().solve(page, make_ctx())
    assert page.clicks == [] and page.waits == []


class BothPage(WidgetPage):
    """Carries a DOM rect *and* a vision box, at different spots, to tell the paths apart."""

    DOM_RECT = {"x": 100, "y": 200, "w": 300, "h": 65}
    DOM_CLICK = (100 + 22, 200 + 65 / 2)

    async def eval_js(self, script):
        self.scripts.append(script)
        if "getBoundingClientRect" in script:
            return self.DOM_RECT
        if "innerWidth" in script:
            return {"w": 640, "h": 400}
        return self.present


async def test_dom_path_is_preferred_over_vision():
    page = BothPage()
    assert await solve_turnstile_checkbox(page, dom_click=True)
    assert page.clicks[0] == pytest.approx(BothPage.DOM_CLICK)


async def test_vision_is_used_when_dom_click_is_disabled():
    page = BothPage()
    assert await solve_turnstile_checkbox(page, dom_click=False)
    assert page.clicks[0] == pytest.approx(EXPECTED_CLICK, abs=2)


async def test_falls_back_to_vision_when_the_iframe_is_not_in_the_dom():
    class NoRectPage(WidgetPage):
        async def eval_js(self, script):
            self.scripts.append(script)
            if "getBoundingClientRect" in script:
                return None
            if "innerWidth" in script:
                return {"w": 640, "h": 400}
            return self.present

    page = NoRectPage()
    assert await solve_turnstile_checkbox(page, dom_click=True)
    assert page.clicks[0] == pytest.approx(EXPECTED_CLICK, abs=2)
