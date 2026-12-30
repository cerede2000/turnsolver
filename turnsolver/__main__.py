"""``python -m turnsolver``: serve on TURNSOLVER_HOST:TURNSOLVER_PORT."""

from __future__ import annotations

import uvicorn

from turnsolver.app import build_app
from turnsolver.config import Settings
from turnsolver.logging import get_logger, setup_logging


def main() -> None:
    settings = Settings()
    setup_logging(settings.log_level, root=True)
    if settings.host not in {"127.0.0.1", "localhost", "::1"}:
        get_logger("core").warning(
            "listening beyond loopback: the API has no authentication",
            extra={"listen_host": settings.host},
        )
    uvicorn.run(build_app(settings), host=settings.host, port=settings.port, log_config=None)


if __name__ == "__main__":
    main()
