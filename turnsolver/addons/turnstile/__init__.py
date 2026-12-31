"""Turnstile addon: solves the widget by visual detection and a mouse click.

``solve_turnstile_checkbox`` and ``find_turnstile_box`` are the public helpers
other addons import. Solving needs the ``vision`` extra (OpenCV).
"""

from __future__ import annotations

from turnsolver.addons.turnstile.solver import (
    TurnstileSolver,
    locate_turnstile_rect,
    solve_turnstile_checkbox,
)
from turnsolver.addons.turnstile.vision import find_turnstile_box
from turnsolver.core.registry import AddonContext, AddonManifest

__all__ = [
    "MANIFEST",
    "TurnstileSolver",
    "find_turnstile_box",
    "locate_turnstile_rect",
    "register",
    "solve_turnstile_checkbox",
]

MANIFEST = AddonManifest(
    name="turnstile", description="Cloudflare Turnstile solver (visual detection and click)"
)


def register(ctx: AddonContext) -> None:
    ctx.register_solver(TurnstileSolver())
