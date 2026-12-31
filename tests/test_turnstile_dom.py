"""DOM-coordinate path of the Turnstile solver. No ``vision`` extra needed: a valid
getBoundingClientRect box is clicked directly, so the screenshot/OpenCV path never runs."""

import pytest

from tests.helpers import CHALLENGE_HTML
from turnsolver.addons.turnstile import locate_turnstile_rect, solve_turnstile_checkbox
from turnsolver.core.engine.fake import FakePage

RECT = {"x": 100, "y": 200, "w": 300, "h": 65}
# getBoundingClientRect is already in CSS pixels, which page.click consumes: no scaling.
EXPECTED = (100 + 22, 200 + 65 / 2)


class DomPage(FakePage):
    def __init__(self, rect=RECT):
        super().__init__(contents=[CHALLENGE_HTML])
        self.rect = rect

    async def eval_js(self, script):
        self.scripts.append(script)
        if "getBoundingClientRect" in script:
            return self.rect
        if "innerWidth" in script:
            return {"w": 640, "h": 400}
        return True

    async def screenshot(self):
        raise AssertionError("the vision path must not run when a DOM rect exists")


async def test_dom_rect_is_clicked_in_css_pixels():
    page = DomPage()
    assert await solve_turnstile_checkbox(page, dom_click=True)
    assert len(page.clicks) == 1
    assert page.clicks[0] == pytest.approx(EXPECTED)


async def test_locate_returns_the_rect():
    assert await locate_turnstile_rect(DomPage()) == RECT


async def test_locate_rejects_a_non_rect_value():
    page = DomPage(rect=True)  # engine returned something that is not a box
    assert await locate_turnstile_rect(page) is None


async def test_locate_rejects_a_zero_sized_rect():
    page = DomPage(rect={"x": 1, "y": 2, "w": 0, "h": 0})
    assert await locate_turnstile_rect(page) is None


async def test_locate_swallows_eval_errors():
    class Boom(DomPage):
        async def eval_js(self, script):
            raise RuntimeError("document being replaced")

    assert await locate_turnstile_rect(Boom()) is None
