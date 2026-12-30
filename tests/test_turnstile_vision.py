import importlib.util

import pytest

from tests.helpers import make_png
from turnsolver.addons.turnstile import find_turnstile_box

pytestmark = pytest.mark.skipif(
    importlib.util.find_spec("cv2") is None, reason="needs the 'vision' extra"
)

WIDGET = (490, 368, 300, 65)


def test_finds_the_widget_and_computes_scales():
    box = find_turnstile_box(make_png(WIDGET), 640, 400)
    assert box[:4] == pytest.approx(WIDGET, abs=3)
    assert box[4:] == (0.5, 0.5)


@pytest.mark.parametrize(
    "rect",
    [
        None,
        (100, 100, 50, 50),  # too small
        (100, 100, 400, 40),  # too elongated
        (100, 100, 900, 200),  # too large
    ],
)
def test_nothing_that_looks_like_the_widget(rect):
    assert find_turnstile_box(make_png(rect), 1280, 800) is None


@pytest.mark.parametrize("png", [b"", b"\x89PNG\r\n\x1a\n"])
def test_unreadable_screenshot(png):
    assert find_turnstile_box(png, 1280, 800) is None
