# syntax=docker/dockerfile:1
#
# Images for the payments heatmap, built from the uv workspace at the repo
# root. One Dockerfile, two targets:
#
#   backend   FastAPI REST API + payments generator (backend/app), with the
#             Alembic migrations (backend/migrations) applied at startup.
#   frontend  The Flet app (frontend/app) served as a web page. Flet runs the
#             Python side in the container; the browser only renders.
#
# docker-compose.yml builds both. To build one by hand:
#
#   docker build --target backend -t heatmap-backend .
#   docker build --target frontend -t heatmap-frontend .
#
# Neither image contains the database. Mount the directory holding
# heatmap_data.db at /data (compose mounts ./database).

ARG PYTHON_VERSION=3.15

# ---------------------------------------------------------------------------
# base: Python, uv, and the workspace metadata uv needs to read uv.lock.
# ---------------------------------------------------------------------------
FROM python:${PYTHON_VERSION}-slim AS base

COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /usr/local/bin/uv

ENV PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH=/opt/venv/bin:$PATH

WORKDIR /repo

# uv resolves the whole workspace from uv.lock, so every member's
# pyproject.toml must be present, even for members this image doesn't install.
COPY pyproject.toml uv.lock ./
COPY backend/app/pyproject.toml backend/app/
COPY backend/migrations/pyproject.toml backend/migrations/
COPY backend/tests/pyproject.toml backend/tests/
COPY backend/tools/pyproject.toml backend/tools/
COPY frontend/app/pyproject.toml frontend/app/
COPY frontend/tests/pyproject.toml frontend/tests/
# heatmap-shared is installed (not editable), so it needs its source.
COPY shared shared

# ---------------------------------------------------------------------------
# backend
# ---------------------------------------------------------------------------
FROM base AS backend

RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev \
        --package heatmap-data-generator \
        --package heatmap-migrations

COPY backend/app backend/app
COPY backend/migrations backend/migrations
COPY docker/backend-entrypoint.sh /usr/local/bin/backend-entrypoint.sh

ENV HEATMAP_DATA_DB=/data/heatmap_data.db
VOLUME /data
EXPOSE 8000

HEALTHCHECK --interval=10s --timeout=3s --start-period=20s --retries=5 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health', timeout=2)"]

ENTRYPOINT ["backend-entrypoint.sh"]
# Extra arguments go to main.py, e.g. `--api-only` or `--seed 7`.
CMD []

# ---------------------------------------------------------------------------
# frontend
# ---------------------------------------------------------------------------
FROM base AS frontend

# The web group adds flet-web (the web server) without the dev group's
# desktop client and CLI.
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --group web --package flet-techspotlight-app

COPY frontend/app frontend/app
WORKDIR /repo/frontend/app

# FLET_FORCE_WEB_SERVER makes ft.run() serve the app over HTTP instead of
# opening a desktop window. The app's Python runs here, so it reaches the
# backend by its compose service name, not 127.0.0.1.
ENV FLET_FORCE_WEB_SERVER=true \
    FLET_SERVER_IP=0.0.0.0 \
    FLET_SERVER_PORT=8550 \
    HEATMAP_API_URL=http://backend:8000
EXPOSE 8550

CMD ["python", "main.py"]
