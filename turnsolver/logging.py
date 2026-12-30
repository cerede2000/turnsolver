"""JSON line logging that never emits cookies or credentials.

Redaction is a safety net: callers must still not put secrets in messages.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

_SENSITIVE_KEY = re.compile(
    r"cookie|authorization|passw|password|secret|token|access_?token|refresh|credential"
    r"|postdata|proxy|api_?key|user_?name|mnemonic|e_?mail|signature|challenge",
    re.I,
)
_URL_CREDENTIALS = re.compile(r"(\w[\w+.-]*://)[^/\s'\"@]+@")
_URL_QUERY = re.compile(r"(\w+://[^\s'\"?#]+)[?#][^\s'\"]*")
_SENSITIVE_PAIR = re.compile(
    r"\b(cf_clearance|__cf_bm|password|passwd|token|secret|api_?key)=[^;&\s'\"]+", re.I
)
_HEADER_LINE = re.compile(r"\b((?:set-)?cookie|authorization)(['\"]?\s*:\s*)[^\r\n]+", re.I)

# These libraries log raw protocol frames (cookies included) below WARNING.
_NOISY = ("nodriver", "uc", "websockets")

_RESERVED = set(vars(logging.makeLogRecord({}))) | {"message", "asctime", "taskName"}


def redact_text(text: str) -> str:
    text = _URL_CREDENTIALS.sub(r"\1***@", text)
    text = _URL_QUERY.sub(r"\1?***", text)
    text = _HEADER_LINE.sub(r"\1\2***", text)
    return _SENSITIVE_PAIR.sub(r"\1=***", text)


def redact(value: Any, key: str = "") -> Any:
    if key and _SENSITIVE_KEY.search(key):
        return "***"
    if isinstance(value, dict):
        return {k: redact(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [redact(v) for v in value]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return redact_text(str(value))


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S"),
            "level": record.levelname,
            "logger": record.name,
            "msg": redact_text(record.getMessage()),
        }
        for key, value in record.__dict__.items():
            if key not in _RESERVED and key != "color_message":
                payload[key] = redact(value, key)
        if record.exc_info:
            payload["exc"] = redact_text(self.formatException(record.exc_info))
        return json.dumps(payload, ensure_ascii=False, default=str)


def setup_logging(level: str = "INFO", *, root: bool = False) -> None:
    """Attach the JSON handler to the ``turnsolver`` logger (or the root logger)."""
    target = logging.getLogger() if root else logging.getLogger("turnsolver")
    # Reuse the root handler if __main__ installed one, else lines come out twice.
    candidates = [*target.handlers, *logging.getLogger().handlers]
    if not any(getattr(h, "_turnsolver", False) for h in candidates):
        handler = logging.StreamHandler()
        handler._turnsolver = True  # type: ignore[attr-defined]
        handler.setFormatter(JsonFormatter())
        target.addHandler(handler)
    target.setLevel(level.upper())
    package = logging.getLogger("turnsolver")
    package.setLevel(level.upper())
    if root:
        for existing in list(package.handlers):
            if getattr(existing, "_turnsolver", False):
                package.removeHandler(existing)
    for name in _NOISY:
        logging.getLogger(name).setLevel(logging.WARNING)


def get_logger(name: str) -> logging.Logger:
    if name != "turnsolver" and not name.startswith("turnsolver."):
        name = f"turnsolver.{name}"
    return logging.getLogger(name)
