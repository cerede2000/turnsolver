import json
import logging

import pytest

from turnsolver.logging import JsonFormatter, redact, setup_logging


def test_secrets_are_not_logged():
    record = logging.makeLogRecord(
        {
            "msg": "proxy http://bob:hunter2@proxy:1 failed for http://x/a?token=T0K Cookie: a=S1",
            "cookies": [{"name": "cf_clearance", "value": "S2"}],
            "details": {"postData": "password=S3", "note": "cf_clearance=S4; ok"},
            "solver": "turnstile",
        }
    )
    line = JsonFormatter().format(record)
    for secret in ("hunter2", "T0K", "S1", "S2", "S3", "S4"):
        assert secret not in line, secret
    assert json.loads(line)["solver"] == "turnstile"


@pytest.mark.parametrize(
    "key",
    [
        "mnemonic",
        "email",
        "password",
        "signature",
        "challenge",
        "token",
        "access_token",
        "accessToken",
        "refresh",
    ],
)
def test_sensitive_keys_are_redacted(key):
    assert redact({"outer": {key: "S3CRET"}}) == {"outer": {key: "***"}}


def test_no_duplicate_handler_when_root_is_configured(monkeypatch):
    root, package = logging.getLogger(), logging.getLogger("turnsolver")
    monkeypatch.setattr(root, "handlers", [])
    monkeypatch.setattr(package, "handlers", [])
    monkeypatch.setattr(root, "level", root.level)
    setup_logging(root=True)
    setup_logging()
    assert len(root.handlers) == 1 and package.handlers == []
