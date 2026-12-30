import pytest

from tests.helpers import CHALLENGE_HTML, NORMAL_HTML
from turnsolver.core.dto import V1Request
from turnsolver.core.engine.drive import drive
from turnsolver.core.engine.fake import FakeBrowser, FakePage
from turnsolver.core.hooks import HookBus


async def test_handlers_run_by_priority_then_registration():
    bus, calls = HookBus(), []

    def handler(name):
        async def run(**payload):
            calls.append((name, payload["ctx"]))

        return run

    bus.on("on_challenge", handler("late"), priority=10)
    bus.on("on_challenge", handler("first-default"))
    bus.on("on_challenge", handler("early"), priority=-5)
    bus.on("on_challenge", handler("second-default"))
    await bus.emit("on_challenge", ctx=1)
    assert [c[0] for c in calls] == ["early", "first-default", "second-default", "late"]


def test_unknown_event():
    with pytest.raises(ValueError):
        HookBus().on("nope", None)


async def test_events_of_a_browser_request(make_ctx):
    bus, events = HookBus(), []

    def record(name):
        async def run(**payload):
            events.append((name, sorted(payload)))

        return run

    for event in ("pre_navigate", "post_navigate", "on_challenge"):
        bus.on(event, record(event))
    browser = FakeBrowser(FakePage(contents=[CHALLENGE_HTML, NORMAL_HTML], status=403))
    await drive(browser, V1Request(cmd="request.get", url="http://x"), make_ctx(hooks=bus))
    assert events == [
        ("pre_navigate", ["browser", "ctx", "request"]),
        ("post_navigate", ["ctx", "page", "request", "status"]),
        ("on_challenge", ["ctx", "page", "status"]),
    ]
