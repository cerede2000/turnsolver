"""Loadix settings of one request.

Public values have built-in defaults. Credentials come from the caller, are used
for that call only and are never stored; nothing is read from the environment.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from urllib.parse import urlsplit

from turnsolver.addons.loadix.errors import LoadixLoginError

_SITE_URL = "https://loadix.cc"
_API_URL = "https://api.loadix.cc"
_SITE_KEY = "0x4AAAAAADTu9hM5h3O5lXFH"


def _check_url(url: str) -> None:
    try:
        parts = urlsplit(url)
        valid = parts.scheme in {"http", "https"} and bool(parts.hostname)
    except ValueError:  # e.g. an unclosed IPv6 bracket
        valid = False
    if not valid:
        # file://, data:, ... would read local resources.
        raise LoadixLoginError("invalid_request", "only http and https URLs are accepted")


@dataclass(frozen=True)
class LoadixConfig:
    site_url: str = _SITE_URL
    api_url: str = _API_URL
    turnstile_site_key: str = _SITE_KEY  # used when the site bundle does not give one
    # Credentials are kept out of repr.
    mnemonic: str | None = field(default=None, repr=False)
    email: str | None = field(default=None, repr=False)
    password: str | None = field(default=None, repr=False)
    username: str | None = field(default=None, repr=False)

    @property
    def method(self) -> str | None:
        if self.mnemonic:
            return "bip39"
        if self.email and self.password:
            return "email"
        return None

    @classmethod
    def from_caller(
        cls,
        *,
        site_url: str | None = None,
        api_url: str | None = None,
        site_key: str | None = None,
        mnemonic: str | None = None,
        email: str | None = None,
        password: str | None = None,
        username: str | None = None,
    ) -> LoadixConfig:
        """Blank values count as absent. Raises ``invalid_request`` for a non-web URL."""
        for url in (site_url, api_url):
            if url:
                _check_url(url)
        return cls(
            site_url=(site_url or _SITE_URL).rstrip("/"),
            api_url=(api_url or _API_URL).rstrip("/"),
            turnstile_site_key=site_key or _SITE_KEY,
            mnemonic=(mnemonic or "").strip() or None,
            email=(email or "").strip() or None,
            password=password or None,
            username=(username or "").strip() or None,
        )
