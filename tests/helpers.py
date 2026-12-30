from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures"
CHALLENGE_HTML = (FIXTURES / "challenge.html").read_text()
NORMAL_HTML = (FIXTURES / "normal.html").read_text()


def make_png(rect=None, size=(1280, 800)) -> bytes:
    """A dark screenshot of ``size``, with an optional white ``(x, y, w, h)`` box."""
    import cv2
    import numpy as np

    width, height = size
    img = np.full((height, width, 3), 20, np.uint8)
    if rect:
        x, y, w, h = rect
        img[y : y + h, x : x + w] = 250
    return cv2.imencode(".png", img)[1].tobytes()
