"""FlareSolverr-compatible ``/v1`` contract."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator

from turnsolver import __version__

DEFAULT_MAX_TIMEOUT_MS = 60000
MIN_TIMEOUT_MS = 1000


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

    @field_validator("maxTimeout")
    @classmethod
    def _positive_timeout(cls, value: int) -> int:
        return value if value > 0 else DEFAULT_MAX_TIMEOUT_MS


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
