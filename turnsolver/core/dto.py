"""FlareSolverr-compatible ``/v1`` contract."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, ValidationError, field_validator

from turnsolver import __version__

DEFAULT_MAX_TIMEOUT_MS = 60000
MIN_TIMEOUT_MS = 1000
MAX_WAIT_SECONDS = 10


class V1Request(BaseModel):
    cmd: str
    url: str | None = None
    session: str | None = None
    session_ttl_minutes: int | None = None
    maxTimeout: int = DEFAULT_MAX_TIMEOUT_MS
    cookies: list[dict] | None = None
    proxy: dict | None = None
    postData: str | None = None
    returnOnlyCookies: bool = False
    forceBrowser: bool = False  # skip the browserless fast path
    waitInSeconds: float = 0  # browser path only, before the page is read

    @field_validator("maxTimeout")
    @classmethod
    def _positive_timeout(cls, value: int) -> int:
        return value if value > 0 else DEFAULT_MAX_TIMEOUT_MS

    # These two never fail a request: an unusable value (null included) means absent.
    @field_validator("forceBrowser", mode="wrap")
    @classmethod
    def _lenient_flag(cls, value, handler) -> bool:
        try:
            return handler(value)
        except ValidationError:
            return False

    @field_validator("waitInSeconds", mode="wrap")
    @classmethod
    def _bounded_wait(cls, value, handler) -> float:
        try:
            seconds = handler(value)
        except ValidationError:
            return 0
        return min(MAX_WAIT_SECONDS, max(0, seconds))  # in this order, NaN gives 0


class Solution(BaseModel):
    url: str
    status: int
    headers: dict
    response: str
    cookies: list[dict]
    userAgent: str


class V1Response(BaseModel):
    status: Literal["ok", "error"]
    message: str = ""
    solution: Solution | None = None
    session: str | None = None
    sessions: list[str] | None = None
    startTimestamp: int
    endTimestamp: int
    version: str = Field(default=__version__)
