"""Runtime settings, read from ``TURNSOLVER_*`` environment variables."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="TURNSOLVER_", extra="ignore")

    host: str = "127.0.0.1"
    port: int = Field(8191, ge=1, le=65535)
    log_level: str = "INFO"
    # "*" loads every in-tree addon. Env form: "*", "turnstile,loadix" or a JSON list.
    addons_enabled: Annotated[Literal["*"] | list[str], NoDecode] = "*"
    # Browsers that may exist at once. Sessions keep theirs, so they are limited to
    # max_browsers - 1 to leave one slot to requests without a session. With
    # max_browsers = 1, sessions and other requests share the only slot.
    max_browsers: int = Field(2, ge=1)
    # Lifetime of a session created without session_ttl_minutes.
    session_ttl_minutes: int = Field(30, ge=1)
    # Upper bound of a request's maxTimeout.
    max_timeout_ms: int = Field(180000, ge=1000)
    headless: bool = True
    # Start the browser with --no-sandbox even when not root (e.g. in a container).
    no_sandbox: bool = False
    # May embed credentials, hence excluded from repr.
    proxy_url: str | None = Field(None, repr=False)
    browser_bin: Path | None = None
    # Flags Chromium supplémentaires passés à nodriver, séparés par des espaces ;
    # ex. --single-process. Avancé/expérimental.
    browser_args: str = ""
    # Idle browsers launched ahead of the requests, at most max_browsers - 1.
    # 0: no warm-up at all, every browser is launched on demand.
    warm_browsers: int = Field(1, ge=0)
    # Close the warm browsers after this long without any browser in use, to free their
    # memory; the next request waits for a launch. 0: never, they stay for ever.
    warm_idle_seconds: int = Field(300, ge=0)
    # dl-protect cache of resolved links. An empty directory also turns it off.
    dlprotect_cache_enabled: bool = True
    dlprotect_cache_dir: Path | None = Path("/data/dlprotect-cache")
    dlprotect_cache_ttl_hours: int = Field(24, ge=0)  # 0: entries never expire
    dlprotect_cache_max_entries: int = Field(0, ge=0)  # 0: unlimited
    # Shared cache server, opt-in: the links resolved are sent to it.
    dlprotect_remote_cache_enabled: bool = False
    # May embed credentials, hence excluded from repr.
    dlprotect_remote_cache_url: str | None = Field(None, repr=False)
    dlprotect_remote_cache_timeout_s: float = Field(5.0, gt=0)
    # In-memory cache of Cloudflare clearance cookies, keyed by (host, proxy). After a
    # browser solve, a later GET to the same host replays cf_clearance on the fast path
    # instead of launching a browser. Bound to the user agent that earned it; never used
    # for POST. Nothing is written to disk and nothing survives a restart.
    clearance_cache_enabled: bool = True
    clearance_cache_ttl_seconds: int = Field(1800, ge=0)  # 0: entries never expire
    clearance_cache_max_entries: int = Field(1000, ge=0)  # 0: unlimited
    # How the Turnstile checkbox is located before the click. False (default): visual
    # detection with OpenCV, robust and the only path validated live (dl-protect and
    # loadix). True: click at DOM coordinates (getBoundingClientRect) first, vision as a
    # fallback — opt-in and experimental (can click left of the real checkbox, which
    # leaves dl-protect's #subButton disabled), validate before enabling in production.
    turnstile_dom_click: bool = False

    @field_validator("addons_enabled", mode="before")
    @classmethod
    def _parse_addons(cls, value: Any) -> Any:
        if not isinstance(value, str):
            return value
        value = value.strip()
        if value == "*":
            return "*"
        if value.startswith("["):
            return json.loads(value)
        return [name.strip() for name in value.split(",") if name.strip()]

    @field_validator(
        "proxy_url",
        "browser_bin",
        "dlprotect_cache_dir",
        "dlprotect_remote_cache_url",
        mode="before",
    )
    @classmethod
    def _empty_is_none(cls, value: Any) -> Any:
        return None if value == "" else value
