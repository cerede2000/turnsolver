"""HTTP routes of the core: ``POST /v1``, ``GET /health`` and ``GET /metrics``."""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)
from pydantic import ValidationError
from starlette.datastructures import State

from turnsolver import __version__
from turnsolver.core.dto import MIN_TIMEOUT_MS, Solution, V1Request, V1Response
from turnsolver.core.engine.base import (
    EngineError,
    SolveContext,
    merge_cookies,
    parse_proxy,
    request_proxy,
)
from turnsolver.logging import get_logger, redact_text

router = APIRouter()
logger = get_logger("api")

_REQUEST_COMMANDS = {"request.get", "request.post"}
_COMMANDS = _REQUEST_COMMANDS | {"sessions.create", "sessions.list", "sessions.destroy"}


class Metrics:
    """One registry per app, so several apps can live in one process."""

    def __init__(self, browsers_in_use, browsers_ready) -> None:
        self.registry = CollectorRegistry()
        self.requests = Counter(
            "turnsolver_requests",
            "Handled /v1 commands",
            ["cmd", "status", "path"],
            registry=self.registry,
        )
        self.duration = Histogram(
            "turnsolver_request_duration_seconds",
            "Duration of /v1 commands",
            ["cmd"],
            buckets=(0.1, 0.25, 0.5, 1, 2.5, 5, 10, 20, 40, 60, 120),
            registry=self.registry,
        )
        Gauge(
            "turnsolver_browsers_in_use",
            "Browsers serving a request or pinned to a session",
            registry=self.registry,
        ).set_function(browsers_in_use)
        Gauge(
            "turnsolver_browsers_ready", "Warm browsers waiting", registry=self.registry
        ).set_function(browsers_ready)


class RequestError(ValueError):
    """Invalid request; the message is returned to the caller."""


def _now_ms() -> int:
    return int(time.time() * 1000)


@router.get("/health")
async def health(request: Request) -> dict:
    return {
        "status": "ok",
        "version": __version__,
        "addons": request.app.state.addons,
        "max_browsers": request.app.state.settings.max_browsers,
    }


@router.get("/metrics")
async def metrics(request: Request) -> Response:
    registry = request.app.state.metrics.registry
    return Response(generate_latest(registry), media_type=CONTENT_TYPE_LATEST)


@router.post("/v1")
async def v1(request: Request) -> JSONResponse:
    state = request.app.state
    started, clock = _now_ms(), time.perf_counter()
    cmd, path, host = "invalid", "none", None
    try:
        req = _parse(await request.body())
        req.maxTimeout = max(MIN_TIMEOUT_MS, min(req.maxTimeout, state.settings.max_timeout_ms))
        cmd = req.cmd if req.cmd in _COMMANDS else "invalid"
        if req.cmd in _REQUEST_COMMANDS:
            host = _check_request(req)
            solution, path = await asyncio.wait_for(_solve(state, req), req.maxTimeout / 1000)
            message = "Challenge solved!" if path == "browser" else "Challenge not detected!"
            fields = {"message": message, "solution": solution}
        elif cmd != "invalid":
            fields = await _sessions(state, req)
        else:
            raise RequestError(f"Request parameter 'cmd' = '{req.cmd}' is invalid.")
        status = "ok"
    except TimeoutError:
        status = "error"
        seconds = req.maxTimeout / 1000
        message = f"Error: Error solving the challenge. Timeout after {seconds} seconds."
        fields = {"message": message}
    except (RequestError, EngineError) as exc:
        status, fields = "error", {"message": f"Error: {redact_text(str(exc))}"}
    except Exception as exc:
        status = "error"
        fields = {"message": f"Error: {type(exc).__name__}: {redact_text(str(exc))[:500]}"}

    elapsed = time.perf_counter() - clock
    state.metrics.requests.labels(cmd, status, path).inc()
    state.metrics.duration.labels(cmd).observe(elapsed)
    logger.info(
        "v1 %s %s",
        cmd,
        status,
        extra={"host": host, "path_taken": path, "seconds": round(elapsed, 3)},
    )
    body = V1Response(status=status, startTimestamp=started, endTimestamp=_now_ms(), **fields)
    # FlareSolverr answers errors with HTTP 500; its clients expect that.
    code = 200 if status == "ok" else 500
    return JSONResponse(body.model_dump(exclude_none=True), status_code=code)


def _parse(body: bytes) -> V1Request:
    try:
        return V1Request.model_validate(json.loads(body))
    except ValidationError as exc:
        # Field names and reasons only: never echo submitted values.
        details = "; ".join(
            f"{'.'.join(map(str, e['loc'])) or 'body'}: {e['msg']}" for e in exc.errors()
        )
        raise RequestError(f"invalid request: {details}") from None
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise RequestError("invalid request: body is not JSON") from None


def _check_request(req: V1Request) -> str:
    if not req.url:
        raise RequestError(f"Request parameter 'url' is mandatory in '{req.cmd}' command.")
    parts = urlsplit(req.url)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        # file://, data:, ... would read local resources.
        raise RequestError("only http and https URLs are accepted")
    if req.cmd == "request.post" and req.postData is None:
        raise RequestError("Request parameter 'postData' is mandatory in 'request.post' command.")
    if req.cmd == "request.get" and req.postData is not None:
        raise RequestError("Cannot use 'postData' in 'request.get' command.")
    return parts.hostname


async def _solve(state: State, req: V1Request) -> tuple[Solution, str]:
    if not req.session:
        return await _run(state, req, None)
    async with state.sessions.lease(req.session, req.session_ttl_minutes, req.proxy) as session:
        solution, path = await _run(state, req, session)
        session.cookies = merge_cookies(solution.url, session.cookies, solution.cookies)
        if path == "browser":
            # cf_clearance is bound to the user agent that obtained it.
            session.user_agent = solution.userAgent
        return solution, path


async def _run(state: State, req: V1Request, session) -> tuple[Solution, str]:
    ctx = state.make_context(session)
    solution, path = None, "fast"
    if not req.forceBrowser:
        solution = await state.fast.fetch(req, ctx)
    if solution is None:
        # The plain fast path hit a challenge. Before paying for a browser, try a
        # cached cf_clearance earned earlier for this host; if it is gone or stale the
        # browser solves, and its clearance is stored for next time (GET only).
        # forceBrowser asks for the browser itself: no replay, but the store still runs.
        cached = None if req.forceBrowser else await _replay_clearance(state, req, ctx)
        if cached is not None:
            solution, path = cached, "cache"
        else:
            solution, path = await state.engine.fetch(req, ctx), "browser"
            await _store_clearance(state, req, ctx, solution)
    await ctx.hooks.emit("on_response", ctx=ctx, request=req, solution=solution)
    return solution, path


@dataclass
class _ClearanceReplay:
    """A stand-in session carrying just what the fast path reads, so a replay sends
    the exact cookie and user agent the clearance was issued for."""

    user_agent: str
    cookies: list[dict] | None
    proxy: dict | None


def _clearance_key(state: State, req: V1Request, ctx: SolveContext) -> tuple[str, str] | None:
    """``(host, proxy_id)`` for the cache, or None when it does not apply.

    ``proxy_id`` is the proxy server only (never its credentials), so an entry is
    bound to its host and proxy and cannot leak across either.
    """
    cache = getattr(state, "clearance", None)
    if cache is None or not cache.enabled or req.cmd != "request.get":
        return None
    host = urlsplit(req.url or "").hostname or ""
    if not host:
        return None
    try:
        proxy = request_proxy(req, ctx)
    except EngineError:
        return None
    return host, (proxy.server if proxy else "")


def _fixed_ua(ctx: SolveContext) -> str | None:
    """A session's pinned user agent, if any: the cache must respect it."""
    session = ctx.session
    return session.user_agent if session and session.user_agent else None


async def _replay_clearance(state: State, req: V1Request, ctx: SolveContext) -> Solution | None:
    """Replay a cached clearance on the fast path; None on miss or a fresh challenge."""
    key = _clearance_key(state, req, ctx)
    if key is None:
        return None
    host, proxy_id = key
    cache = state.clearance
    entry = await cache.get(host, proxy_id, _fixed_ua(ctx))
    if entry is None:
        return None
    replay_ctx = SolveContext(
        ctx.settings,
        ctx.logger,
        ctx.hooks,
        ctx.solvers,
        _ClearanceReplay(
            user_agent=entry.user_agent,
            # Keep the session's cookies (auth, etc.); the cached cf_clearance wins on
            # its own key, so a re-challenged session is not sent back logged out.
            cookies=merge_cookies(
                req.url or "", ctx.session.cookies if ctx.session else None, [entry.cookie]
            ),
            proxy=ctx.session.proxy if ctx.session else req.proxy,
        ),
    )
    solution = await state.fast.fetch(req, replay_ctx)
    if solution is None:  # the cached clearance no longer passes: drop it
        await cache.invalidate(host, proxy_id)
    return solution


async def _store_clearance(
    state: State, req: V1Request, ctx: SolveContext, solution: Solution
) -> None:
    """Keep the cf_clearance a browser solve earned, bound to its user agent (GET only)."""
    key = _clearance_key(state, req, ctx)
    if key is None:
        return
    cookie = next(
        (c for c in solution.cookies if c.get("name") == "cf_clearance" and c.get("value")),
        None,
    )
    if cookie is None:
        return
    fixed = _fixed_ua(ctx)
    if fixed is not None and fixed != solution.userAgent:
        return  # never cache a clearance whose UA conflicts with the session's
    host, proxy_id = key
    await state.clearance.put(host, proxy_id, cookie, solution.userAgent)


async def _sessions(state: State, req: V1Request) -> dict:
    store = state.sessions
    if req.cmd == "sessions.create":
        parse_proxy(req.proxy, None)  # fail now rather than on first use
        session, created = await store.create(req.session, req.session_ttl_minutes, req.proxy)
        message = "Session created successfully." if created else "Session already exists."
        return {"message": message, "session": session.id}
    if req.cmd == "sessions.list":
        return {"message": "", "sessions": await store.list()}
    if not req.session:
        raise RequestError("Request parameter 'session' is mandatory in 'sessions.destroy'.")
    if not await store.destroy(req.session):
        raise RequestError("The session doesn't exist.")
    return {"message": "The session has been removed."}
