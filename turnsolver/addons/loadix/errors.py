from __future__ import annotations


class LoadixLoginError(RuntimeError):
    """``code`` is machine readable. Neither field may carry a secret."""

    def __init__(self, code: str, message: str | None = None) -> None:
        super().__init__(message or code)
        self.code = code
