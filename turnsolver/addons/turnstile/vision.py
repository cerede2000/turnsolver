"""Locate the Turnstile widget on a screenshot.

cv2 and numpy (the ``vision`` extra) are imported inside the functions, so that
the addon stays importable without them.
"""

from __future__ import annotations

# The widget is a large near-white box on a dark page.
_WHITE_THRESHOLD = 230
_MIN_W, _MAX_W = 180, 420
_MIN_H, _MAX_H = 35, 110
_MIN_RATIO, _MAX_RATIO = 3.0, 7.0
_MIN_FILL = 0.7


def find_turnstile_box(
    png: bytes, viewport_w: int, viewport_h: int
) -> tuple[int, int, int, int, float, float] | None:
    """``(x, y, w, h, scale_x, scale_y)`` of the widget, or None.

    The box is in screenshot pixels; multiply by the scales to get viewport
    (CSS) pixels, which differ when devicePixelRatio is not 1.
    """
    import cv2
    import numpy as np

    if not png:
        return None
    img = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        return None
    sh, sw = img.shape[:2]
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    _, mask = cv2.threshold(gray, _WHITE_THRESHOLD, 255, cv2.THRESH_BINARY)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

    best, best_area = None, 0.0
    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        if not (_MIN_W <= w <= _MAX_W and _MIN_H <= h <= _MAX_H):
            continue
        area = cv2.contourArea(contour)
        if not _MIN_RATIO <= w / h <= _MAX_RATIO or area / (w * h) < _MIN_FILL:
            continue
        if area > best_area:
            best, best_area = (x, y, w, h), area
    if best is None:
        return None
    return (*best, viewport_w / sw, viewport_h / sh)
