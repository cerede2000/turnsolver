"""Heuristic detection of anti-bot challenge pages."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping

# Present only on interstitial challenge pages: enough on their own.
_STRONG = re.compile(
    r"<title>\s*(?:just a moment|attention required!\s*\|\s*cloudflare|checking your browser"
    r"|ddos-guard)"
    r"|_cf_chl_opt"
    r"|orchestrate/chl_page"
    r"|cf-browser-verification"
    r"|id=[\"'](?:cf-challenge-running|cf-please-wait|challenge-running|challenge-error-text)[\"']",
    re.I,
)
# Also found on normal pages (Turnstile widgets, Cloudflare JS detections),
# so only trusted together with a blocking status.
_WEAK = re.compile(r"just a moment|cf-chl|challenge-platform|challenge-form", re.I)
# Cloudflare also sets __cf_bm, __cflb and __cfruid on normal traffic: they are no signal.
_CLEARANCE_COOKIE = "cf_clearance"
_CHALLENGE_COOKIE_PREFIX = "cf_chl_"
_BLOCKING_STATUSES = {403, 429, 503}


def is_challenge(
    html: str,
    status: int = 200,
    headers: Mapping[str, str] | None = None,
    cookie_names: Iterable[str] = (),
) -> bool:
    lowered = {str(k).lower(): str(v).lower() for k, v in (headers or {}).items()}
    if lowered.get("cf-mitigated") == "challenge":
        return True
    if _STRONG.search(html):
        return True
    if status not in _BLOCKING_STATUSES:
        return False
    return bool(_WEAK.search(html)) or any(
        name == _CLEARANCE_COOKIE or name.startswith(_CHALLENGE_COOKIE_PREFIX)
        for name in cookie_names
    )
