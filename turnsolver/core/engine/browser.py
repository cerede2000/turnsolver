"""Bounded pool of nodriver (CDP) browsers.

Importing this module needs neither nodriver nor a browser: nodriver is imported
inside the methods. A sessionless request gets a browser nobody has used, which is
destroyed afterwards, so nothing leaks between callers. To spare the launch time,
up to ``warm_browsers`` of them may be started ahead (0: an idle service costs no
browser).
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import logging
import os
import re
import shlex
import shutil
import signal
import subprocess
import tempfile
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from pathlib import Path
from typing import Any

from turnsolver.config import Settings
from turnsolver.core.dto import Solution, V1Request
from turnsolver.core.engine.base import (
    Browser,
    EngineError,
    Proxy,
    SolveContext,
    parse_proxy,
    request_proxy,
)
from turnsolver.core.engine.drive import drive
from turnsolver.logging import get_logger

_PROFILE_PREFIX = "turnsolver-"
_PROFILE_ARG = re.compile(r"--user-data-dir=(?:\S*/)?(turnsolver-(\d+)-\w+)")
_CLOSE_TIMEOUT = 5.0

Launcher = Callable[[Proxy | None], Awaitable[Browser]]


class NodriverPool:
    """``Engine`` implementation; at most ``max_browsers`` browsers exist at once.

    Sessions pin their browser, so they may hold ``max_browsers - 1`` of them at
    most (the only one when ``max_browsers`` is 1).

    A warm browser holds its slot for its whole life: ``checkout`` hands it over
    with the slot, and refilling only ever takes a slot nobody is waiting for.

    ``close_warm`` drops the warm browsers of an idle pool; none is launched again
    until the next ``checkout``.
    """

    def __init__(
        self,
        settings: Settings,
        *,
        launcher: Launcher | None = None,
        logger: logging.Logger | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.settings = settings
        self.logger = logger or get_logger("engine")
        self._slots = asyncio.Semaphore(settings.max_browsers)
        self._launcher = launcher or self._launch
        self._live: set[Browser] = set()
        self._pinned: set[Browser] = set()  # held by sessions
        self._pinning = 0  # session browsers being checked out
        self._pinned_limit = max(1, settings.max_browsers - 1)
        self._profiles: set[str] = set()  # launching or running
        self._warm: set[Browser] = set()  # idle, ready to be handed over; also live
        self._launches: set[asyncio.Future[None]] = set()  # warm launches in progress
        # One slot is always left to requests a warm browser cannot serve.
        self._warm_target = min(settings.warm_browsers, settings.max_browsers - 1)
        self._warm_proxy: Proxy | None = None
        try:
            self._warm_proxy = parse_proxy(None, settings.proxy_url)
        except EngineError:  # reported by each request
            self._warm_target = 0
        self._refill_task: asyncio.Task[None] | None = None
        self._closing = False
        self.clock = clock
        self._last_active = clock()
        self._idle = False  # warm browsers were closed: none until the next checkout

    @property
    def in_use(self) -> int:
        """Browsers serving a request or pinned to a session."""
        return len(self._live) - len(self._warm)

    def idle_for(self) -> float:
        """Seconds since a browser was last asked for or given back."""
        return self.clock() - self._last_active

    def _mark_active(self) -> None:
        self._idle = False
        self._last_active = self.clock()

    @property
    def ready(self) -> int:
        """Warm browsers waiting for a request."""
        return len(self._warm)

    async def checkout(self, proxy: Proxy | None = None) -> Browser:
        """Hand over a warm browser, or wait for a free slot and launch one.

        Pair with ``release``.
        """
        self._mark_active()
        while True:
            if proxy == self._warm_proxy and (browser := self._take_warm()) is not None:
                self._schedule_refill()
                return browser
            if not self._slots.locked() or not (self._warm or self._launches):
                await self._slots.acquire()
                break
            if self._warm:  # launched for another proxy: its slot becomes ours
                await self._evict_one_warm()
                break
            # A warm launch holds the slot we may need: queueing on the semaphore now
            # would leave that browser idle while we wait.
            await asyncio.wait(set(self._launches), return_when=asyncio.FIRST_COMPLETED)
        try:
            browser = await self._launcher(proxy)
        except BaseException:
            self._slots.release()
            raise
        self._live.add(browser)
        self._schedule_refill()
        return browser

    async def release(self, browser: Browser) -> None:
        """Destroy the browser and free its slot; safe to call twice."""
        if browser not in self._live:
            return
        self._last_active = self.clock()
        self._live.discard(browser)
        self._warm.discard(browser)
        self._pinned.discard(browser)
        # Shielded: a second cancellation must not leave the process running.
        await asyncio.shield(asyncio.ensure_future(self._dispose(browser)))
        self._schedule_refill()  # the slot just freed can hold a warm browser again

    async def _dispose(self, browser: Browser, *, free_slot: bool = True) -> None:
        try:
            await asyncio.wait_for(browser.close(), _CLOSE_TIMEOUT * 3)
        except Exception as exc:
            self.logger.warning("browser close failed", extra={"error": type(exc).__name__})
        finally:
            self._profiles.discard(getattr(browser, "profile", ""))
            if free_slot:
                self._slots.release()

    def _take_warm(self) -> Browser | None:
        # Known limit: a warm browser that died or froze while idle is not detected;
        # it is handed over and fails like any crashed browser would.
        return self._warm.pop() if self._warm else None

    async def _evict_one_warm(self) -> None:
        """Destroy a warm browser and keep its slot for the caller.

        Freeing the slot instead would let a refill grab it before the caller does.
        """
        browser = self._warm.pop()
        self._live.discard(browser)
        disposal = asyncio.ensure_future(self._dispose(browser, free_slot=False))
        try:
            await asyncio.shield(disposal)
        except BaseException:
            disposal.add_done_callback(lambda _: self._slots.release())
            raise

    async def _try_checkout(self, proxy: Proxy | None) -> Browser | None:
        """``checkout`` for a refill: gives up rather than queues or raises."""
        if self._closing or self._slots.locked():
            return None
        await self._slots.acquire()  # immediate: not locked
        try:
            browser = await self._launcher(proxy)
        except Exception as exc:
            self._slots.release()
            self.logger.warning("browser warm-up failed", extra={"error": type(exc).__name__})
            return None
        except BaseException:
            self._slots.release()
            raise
        self._live.add(browser)
        return browser

    async def _refill(self) -> None:
        try:
            while (
                not self._closing
                and not self._idle
                and len(self._warm) + len(self._launches) < self._warm_target
            ):
                launch = asyncio.get_running_loop().create_future()
                self._launches.add(launch)
                browser = None
                try:
                    browser = await self._try_checkout(self._warm_proxy)
                    if browser is not None and not self._closing:
                        self._warm.add(browser)
                finally:
                    self._launches.discard(launch)
                    launch.set_result(None)
                if browser is None:
                    return
                if self._closing:
                    await self.release(browser)
                    return
        except Exception as exc:  # background task: nobody would retrieve it
            self.logger.warning("browser warm-up failed", extra={"error": type(exc).__name__})

    def _schedule_refill(self) -> None:
        if not self._warm_target or self._closing or self._idle:
            return
        if self._refill_task is None or self._refill_task.done():
            self._refill_task = asyncio.create_task(self._refill())

    async def refill_warm(self) -> None:
        """Launch the missing warm browsers, as far as free slots allow."""
        await self._refill()

    def warm_up(self) -> None:
        """Same, in the background."""
        self._schedule_refill()

    async def close_warm(self) -> None:
        """Destroy the warm browsers and stop replacing them until the next ``checkout``."""
        self._idle = True
        # Read again at each turn: a checkout may take a warm browser while another
        # one is closing, and that one is no longer ours to destroy.
        while self._idle and self._warm:
            await self.release(next(iter(self._warm)))

    async def _checkout_pinned(self, proxy: Proxy | None) -> Browser:
        """``checkout`` for a session: refuses rather than queues beyond the cap."""
        self._mark_active()
        if len(self._pinned) + self._pinning >= self._pinned_limit:
            raise EngineError("too many active sessions")
        self._pinning += 1
        try:
            browser = await self.checkout(proxy)
        finally:
            self._pinning -= 1
        self._pinned.add(browser)
        return browser

    @contextlib.asynccontextmanager
    async def acquire(self, proxy: Proxy | None = None) -> AsyncIterator[Browser]:
        browser = await self.checkout(proxy)
        try:
            yield browser
        finally:
            await self.release(browser)

    async def fetch(self, req: V1Request, ctx: SolveContext) -> Solution:
        proxy = request_proxy(req, ctx)
        session = ctx.session
        if session is None:
            async with self.acquire(proxy) as browser:
                return await drive(browser, req, ctx)
        if session.browser is None:
            session.browser = await self._checkout_pinned(proxy)
        browser = session.browser
        try:
            return await drive(browser, req, ctx)
        except EngineError:
            raise  # e.g. DNS failure: the browser is still usable
        except BaseException:
            # Timeout or crash: the browser state is unknown, start fresh next time.
            session.browser = None
            await self.release(browser)
            raise

    async def close(self) -> None:
        self._closing = True
        if self._refill_task is not None:
            self._refill_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._refill_task
        for browser in list(self._live):
            await self.release(browser)

    async def reap(self) -> int:
        """Kill browsers nobody tracks any more. Returns the number of processes."""
        return await asyncio.to_thread(reap_orphans, frozenset(self._profiles))

    async def _launch(self, proxy: Proxy | None) -> Browser:
        try:
            import nodriver as uc
        except ImportError as exc:
            raise EngineError("nodriver is not installed (install the 'browser' extra)") from exc

        profile = tempfile.mkdtemp(prefix=f"{_PROFILE_PREFIX}{os.getpid()}-")
        name = Path(profile).name
        self._profiles.add(name)
        driver: Any = None
        try:
            driver = await uc.start(
                headless=self.settings.headless,
                user_data_dir=profile,
                browser_executable_path=(
                    str(self.settings.browser_bin) if self.settings.browser_bin else None
                ),
                browser_args=[
                    "--disable-dev-shm-usage",  # /dev/shm is 64 MB in a container
                    "--disable-gpu",
                    *([f"--proxy-server={proxy.server}"] if proxy else []),
                    *shlex.split(self.settings.browser_args),  # TURNSOLVER_BROWSER_ARGS
                ],
                sandbox=not (
                    self.settings.no_sandbox or (hasattr(os, "geteuid") and os.geteuid() == 0)
                ),
            )
            browser = NodriverBrowser(driver, profile, proxy)
            await browser.prepare()
            return browser
        except BaseException as exc:
            try:
                await _destroy(driver, profile)
            finally:
                # Even if cancelled meanwhile: a tracked profile is never reaped.
                self._profiles.discard(name)
            if isinstance(exc, FileNotFoundError):
                raise EngineError("no Chrome/Chromium found (set TURNSOLVER_BROWSER_BIN)") from exc
            raise


class NodriverPage:
    def __init__(self, tab: Any, user_agent: str) -> None:
        self._tab = tab
        self._user_agent = user_agent
        self.status = 200
        self.headers: dict[str, str] = {}
        self.current_url = "about:blank"

    @property
    def url(self) -> str:
        # Not tab.target.url: CDP target info lags behind navigations.
        return self.current_url

    @property
    def user_agent(self) -> str:
        return self._user_agent

    async def content(self) -> str:
        """Current DOM, or "" while the document is being replaced."""
        for _ in range(3):
            try:
                return (
                    await self.eval_js(
                        "document.documentElement ? document.documentElement.outerHTML : ''"
                    )
                    or ""
                )
            except Exception:
                await asyncio.sleep(0.2)
        return ""

    async def screenshot(self) -> bytes:
        from nodriver import cdp

        data = await self._tab.send(cdp.page.capture_screenshot(format_="png"))
        return base64.b64decode(data)

    async def eval_js(self, script: str) -> Any:
        from nodriver import cdp

        result, error = await self._tab.send(
            cdp.runtime.evaluate(expression=script, return_by_value=True, await_promise=True)
        )
        if error:
            raise EngineError("JavaScript evaluation failed")
        return result.value

    async def click(self, x: float, y: float) -> None:
        from nodriver import cdp

        await self._tab.send(cdp.input_.dispatch_mouse_event("mouseMoved", x, y))
        for kind in ("mousePressed", "mouseReleased"):
            await self._tab.send(
                cdp.input_.dispatch_mouse_event(
                    kind, x, y, button=cdp.input_.MouseButton.LEFT, click_count=1
                )
            )

    async def wait(self, seconds: float) -> None:
        await asyncio.sleep(seconds)

    async def cookies(self) -> list[dict]:
        from nodriver import cdp

        cookies = []
        for c in await self._tab.send(cdp.storage.get_cookies()):
            item = {
                "name": c.name,
                "value": c.value,
                "domain": c.domain,
                "path": c.path,
                "expires": c.expires,
                "httpOnly": c.http_only,
                "secure": c.secure,
            }
            if c.same_site:
                item["sameSite"] = c.same_site.value
            cookies.append(item)
        return cookies


class NodriverBrowser:
    def __init__(self, driver: Any, profile: str, proxy: Proxy | None) -> None:
        self._driver = driver
        self._proxy = proxy
        self.profile = Path(profile).name
        self._profile_dir = profile
        self._tab: Any = None
        self._page: NodriverPage | None = None

    async def prepare(self) -> None:
        from nodriver import cdp

        tab = self._tab = self._driver.main_tab
        # The first command attaches the tab (which resets handlers): send it first.
        await tab.send(cdp.network.enable())
        await tab.send(cdp.page.enable())
        _, _, _, user_agent, _ = await tab.send(cdp.browser.get_version())
        if "HeadlessChrome" in user_agent:
            user_agent = user_agent.replace("HeadlessChrome", "Chrome")
            await tab.send(cdp.network.set_user_agent_override(user_agent=user_agent))
        page = self._page = NodriverPage(tab, user_agent)

        async def on_response(event: cdp.network.ResponseReceived) -> None:
            is_main = str(event.frame_id) == str(tab.target.target_id)
            if event.type_ == cdp.network.ResourceType.DOCUMENT and is_main:
                page.status = event.response.status
                page.headers = {k: str(v) for k, v in dict(event.response.headers).items()}

        async def on_navigated(event: cdp.page.FrameNavigated) -> None:
            if event.frame.parent_id is None and event.frame.url.startswith("http"):
                page.current_url = event.frame.url

        async def on_history(event: cdp.page.NavigatedWithinDocument) -> None:
            if str(event.frame_id) == str(tab.target.target_id):
                page.current_url = event.url

        tab.add_handler(cdp.network.ResponseReceived, on_response)
        tab.add_handler(cdp.page.FrameNavigated, on_navigated)
        tab.add_handler(cdp.page.NavigatedWithinDocument, on_history)
        if self._proxy and self._proxy.username:
            await self._enable_proxy_auth(self._proxy)

    async def _enable_proxy_auth(self, proxy: Proxy) -> None:
        from nodriver import cdp

        tab = self._tab

        async def on_auth(event: cdp.fetch.AuthRequired) -> None:
            from_proxy = event.auth_challenge.source == "Proxy"
            answer = cdp.fetch.AuthChallengeResponse(
                response="ProvideCredentials" if from_proxy else "Default",
                username=proxy.username if from_proxy else None,
                password=(proxy.password or "") if from_proxy else None,
            )
            await tab.send(cdp.fetch.continue_with_auth(event.request_id, answer))

        async def on_paused(event: cdp.fetch.RequestPaused) -> None:
            await tab.send(cdp.fetch.continue_request(event.request_id))

        tab.add_handler(cdp.fetch.AuthRequired, on_auth)
        tab.add_handler(cdp.fetch.RequestPaused, on_paused)
        await tab.send(cdp.fetch.enable(handle_auth_requests=True))

    async def set_cookies(self, cookies: list[dict], url: str) -> None:
        from nodriver import cdp

        params = [
            cdp.network.CookieParam(
                name=c["name"],
                value=c["value"],
                domain=c.get("domain"),
                path=c.get("path"),
                url=None if c.get("domain") else url,
                secure=c.get("secure"),
                http_only=c.get("httpOnly"),
            )
            for c in cookies
        ]
        await self._tab.send(cdp.network.set_cookies(params))

    async def goto(self, url: str) -> NodriverPage:
        from nodriver import cdp

        page = self._page
        assert page is not None, "prepare() was not called"
        page.status, page.headers, page.current_url = 200, {}, url
        _, _, error_text, _ = await self._tab.send(cdp.page.navigate(url))
        if error_text:
            raise EngineError(f"navigation failed: {error_text}")
        await self._wait_loaded(page)
        return page

    async def _wait_loaded(self, page: NodriverPage) -> None:
        """Wait for the real document (not about:blank nor the POST form page)."""
        loop = asyncio.get_running_loop()
        started = loop.time()
        while True:
            try:
                state, href = await page.eval_js("[document.readyState, location.href]")
            except Exception:  # document being replaced
                state, href = "loading", ""
            if href and not href.startswith(("data:", "about:")):
                # Pages that keep loading forever are accepted once usable.
                if state == "complete" or (state == "interactive" and loop.time() - started > 10):
                    page.current_url = href
                    return
            await asyncio.sleep(0.1)

    async def close(self) -> None:
        await _destroy(self._driver, self._profile_dir)


async def _destroy(driver: Any, profile_dir: str) -> None:
    """Stop a browser process and everything it left behind."""
    if driver is not None:
        with contextlib.suppress(Exception):
            await driver.aclose()
        process = getattr(driver, "_process", None)
        if process is not None:
            with contextlib.suppress(ProcessLookupError):
                process.terminate()
            try:
                await asyncio.wait_for(process.wait(), _CLOSE_TIMEOUT)
            except TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
                await process.wait()
        with contextlib.suppress(Exception):
            from nodriver.core import util

            util.get_registered_instances().discard(driver)  # otherwise grows forever
    name = Path(profile_dir).name
    await asyncio.to_thread(_kill_and_remove, name, profile_dir)


def _kill_and_remove(name: str, profile_dir: str) -> None:
    for pid, command in list_processes():
        match = _PROFILE_ARG.search(command)
        if match and match.group(1) == name:
            _kill(pid)
    shutil.rmtree(profile_dir, ignore_errors=True)


def list_processes() -> list[tuple[int, str]]:
    proc = Path("/proc")
    if proc.is_dir():
        processes = []
        for entry in proc.iterdir():
            if entry.name.isdigit():
                with contextlib.suppress(OSError):
                    raw = (entry / "cmdline").read_bytes()
                    command = raw.replace(b"\0", b" ").decode("utf-8", "replace")
                    processes.append((int(entry.name), command))
        return processes
    try:
        output = subprocess.run(
            ["ps", "-axww", "-o", "pid=,command="], capture_output=True, text=True, check=True
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    rows = (line.strip().split(None, 1) for line in output.splitlines())
    return [(int(row[0]), row[1]) for row in rows if len(row) == 2]


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _kill(pid: int) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.kill(pid, getattr(signal, "SIGKILL", signal.SIGTERM))


def reap_orphans(
    active: Iterable[str] = (),
    *,
    processes: Iterable[tuple[int, str]] | None = None,
    kill: Callable[[int], None] = _kill,
    alive: Callable[[int], bool] = _alive,
) -> int:
    """Kill turnsolver browsers whose owner is gone, or that this process lost track of.

    Only processes started with a ``turnsolver-<owner pid>-`` profile are touched.
    """
    active = set(active)
    killed = 0
    for pid, command in list_processes() if processes is None else processes:
        match = _PROFILE_ARG.search(command)
        if not match:
            continue
        name, owner = match.group(1), int(match.group(2))
        orphan = name not in active if owner == os.getpid() else not alive(owner)
        if orphan:
            kill(pid)
            killed += 1
    return killed
