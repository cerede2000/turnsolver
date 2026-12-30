from tests.helpers import CHALLENGE_HTML, NORMAL_HTML
from turnsolver.core.engine.fake import FakePage
from turnsolver.core.solver import BasicClearanceSolver, run_solvers


class Recorder:
    def __init__(self, name, priority, calls, *, matching=True, error=None, clears=False):
        self.name, self.priority, self.calls = name, priority, calls
        self.matching, self.error, self.clears = matching, error, clears

    def matches(self, page, resp_status):
        return self.matching

    async def solve(self, page, ctx):
        self.calls.append(self.name)
        if self.clears:
            page.contents = [NORMAL_HTML]
        if self.error:
            raise self.error


async def test_no_challenge_runs_nothing(make_ctx):
    calls = []
    ctx = make_ctx(solvers=[Recorder("a", 1, calls)])
    assert not await run_solvers(FakePage(contents=[NORMAL_HTML]), 200, ctx)
    assert calls == []


async def test_priority_matching_and_failure_isolation(make_ctx):
    calls = []
    ctx = make_ctx(
        solvers=[
            Recorder("last", 30, calls, clears=True),
            Recorder("broken", 10, calls, error=NotImplementedError()),
            Recorder("skipped", 5, calls, matching=False),
            Recorder("middle", 20, calls),
        ]
    )
    assert await run_solvers(FakePage(contents=[CHALLENGE_HTML]), 403, ctx)
    assert calls == ["broken", "middle", "last"]


async def test_basic_clearance_waits_for_the_challenge_to_go(make_ctx):
    page = FakePage(contents=[CHALLENGE_HTML, CHALLENGE_HTML, "", NORMAL_HTML])
    assert await run_solvers(page, 403, make_ctx(solvers=[BasicClearanceSolver()]))
    assert await page.content() == NORMAL_HTML
