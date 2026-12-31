"""Loadix threads the DOM-click kill-switch into the Turnstile solver, so
``TURNSOLVER_TURNSTILE_DOM_CLICK=false`` reverts loadix to the vision path too."""

import asyncio
from types import SimpleNamespace

from turnsolver.addons.loadix import turnstile_token as tt
from turnsolver.config import Settings
from turnsolver.logging import get_logger


class FakeOverlayPage:
    """The loadix overlay state machine: 'rendered' until clicked, then 'solved'."""

    def __init__(self):
        self.clicked = False

    async def eval_js(self, script):
        if self.clicked:
            return {"status": "solved", "token": "TOK"}
        return {"status": "rendered"}

    async def wait(self, seconds):
        await asyncio.sleep(0)


async def test_wait_token_passes_dom_click_flag(monkeypatch):
    seen = {}

    async def fake_solve(page, *, logger=None, attempts=1, dom_click=True):
        seen["dom_click"] = dom_click
        page.clicked = True
        return True

    monkeypatch.setattr(tt, "solve_turnstile_checkbox", fake_solve)
    ctx = SimpleNamespace(settings=Settings(turnstile_dom_click=False), logger=get_logger("test"))

    token = await tt._wait_token(ctx, FakeOverlayPage())
    assert token == "TOK"
    assert seen["dom_click"] is False
