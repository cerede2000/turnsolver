"""Loadix settings, read from ``LOADIX_*`` environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass, field

_SITE_URL = "https://loadix.cc"
_API_URL = "https://api.loadix.cc"
_SITE_KEY = "0x4AAAAAADTu9hM5h3O5lXFH"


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
    def from_env(cls) -> LoadixConfig:
        env = os.environ.get
        return cls(
            site_url=(env("LOADIX_URL") or _SITE_URL).rstrip("/"),
            api_url=(env("LOADIX_API_URL") or _API_URL).rstrip("/"),
            turnstile_site_key=env("LOADIX_TURNSTILE_SITE_KEY") or _SITE_KEY,
            mnemonic=(env("LOADIX_MNEMONIC") or "").strip() or None,
            email=(env("LOADIX_EMAIL") or "").strip() or None,
            password=env("LOADIX_PASSWORD") or None,
            username=(env("LOADIX_USERNAME") or "").strip() or None,
        )
