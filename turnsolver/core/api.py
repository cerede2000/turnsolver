"""HTTP routes of the core: ``POST /v1``, ``GET /health`` and ``GET /metrics``."""

from __future__ import annotations

import asyncio
import json
import time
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
from turnsolver.core.engine.base import EngineError, merge_cookies, parse_proxy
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
    return {"status": "ok", "version": __version__, "addons": request.app.state.addons}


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
        solution, path = await state.engine.fetch(req, ctx), "browser"
    await ctx.hooks.emit("on_response", ctx=ctx, request=req, solution=solution)
    return solution, path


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
