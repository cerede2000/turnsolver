FROM python:3.12-slim-bookworm

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates chromium fonts-liberation tini xvfb xauth \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.14 /uv /usr/local/bin/uv

ENV UV_PYTHON_DOWNLOADS=never \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy
WORKDIR /app

# Dependencies first, so that code changes do not reinstall them.
COPY pyproject.toml uv.lock .python-version README.md ./
RUN uv sync --frozen --no-dev --no-install-project --no-cache \
    --extra browser --extra vision --extra loadix
COPY turnsolver ./turnsolver
RUN uv sync --frozen --no-dev --no-editable --no-cache \
    --extra browser --extra vision --extra loadix

# Chromium needs a writable HOME; /data receives the optional dl-protect cache.
RUN useradd --create-home --uid 10001 turnsolver \
    && install -d -o turnsolver -g turnsolver /data /data/dlprotect-cache
USER turnsolver

ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    TURNSOLVER_HOST=0.0.0.0 \
    TURNSOLVER_HEADLESS=false \
    TURNSOLVER_NO_SANDBOX=true \
    TURNSOLVER_BROWSER_BIN=/usr/bin/chromium

EXPOSE 8191
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/health' % os.environ.get('TURNSOLVER_PORT', '8191'), timeout=4)"]

# tini reaps the processes Chromium leaves behind.
ENTRYPOINT ["tini", "--"]
CMD ["xvfb-run", "-a", "--server-args=-screen 0 1280x1024x24", "python", "-m", "turnsolver"]
