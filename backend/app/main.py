"""Command line for the backend: the FastAPI app with the payments generator.

By default this serves the REST API (``api.py``) with uvicorn, and the
payments generator (``generator.py``) runs inside the same process as a
periodic task, inserting a batch every 10 seconds. The OpenAPI docs are at
``http://<host>:<port>/docs``.

Usage (from the repo root):

    cd backend/app
    uv run python main.py                    # API + generator until Ctrl-C
    uv run python main.py --cors-origin http://localhost:8550  # web build
    uv run python main.py --api-only         # API without generating
    uv run python main.py --no-api           # generator only, no API
    uv run python main.py --once             # single batch, then exit
    uv run python main.py --once --seed 7    # repeatable batch
    uv run python main.py --backfill 60      # the last hour's payments, then exit

With the Docker stack up, backfill inside its container instead
(``docker compose exec backend python backend/app/main.py --backfill 60``): SQLite's
locks don't reach across Docker Desktop's file sharing, so a host process
writing the mounted database alongside the container corrupts it.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
import urllib.error
import urllib.request
from pathlib import Path

import uvicorn
from heatmap_shared.db import db_path

from api import create_app
from generator import (
    RETENTION_HOURS,
    DatabaseNotReady,
    backfill,
    check_schema,
    prepare_database,
    run,
)

logger = logging.getLogger("heatmap-backend")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Serve the payments heatmap API and run the payments generator."
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--once",
        action="store_true",
        help="insert a single batch, then exit (no API)",
    )
    mode.add_argument(
        "--backfill",
        type=float,
        metavar="MINUTES",
        help="insert the payments of the last MINUTES as if the generator had "
        "been running (only before any payments already there), then exit",
    )
    mode.add_argument(
        "--no-api", action="store_true", help="run the generator alone, without the API"
    )
    mode.add_argument(
        "--api-only", action="store_true", help="serve the API without generating"
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="address to bind (default 127.0.0.1, enough for the simulators)",
    )
    parser.add_argument(
        "--port", type=int, default=8000, help="port to bind (default 8000)"
    )
    parser.add_argument(
        "--cors-origin",
        action="append",
        default=[],
        metavar="ORIGIN",
        help="browser origin allowed to call the API (repeatable; only a static web build needs it)",
    )
    parser.add_argument(
        "--seed", type=int, default=None, help="seed for repeatable batches"
    )
    parser.add_argument(
        "--retention-hours",
        type=float,
        default=RETENTION_HOURS,
        help=f"delete payments older than this (default {RETENTION_HOURS:g}; 0 keeps all)",
    )
    return parser.parse_args(argv)


def backend_running(port: int) -> bool:
    """Whether a backend answers on ``port`` of this machine."""
    url = f"http://127.0.0.1:{port}/api/v1/health"
    try:
        with urllib.request.urlopen(url, timeout=2):
            return True
    except urllib.error.HTTPError:
        return True  # something answers; treat it as the backend
    except OSError:
        return False


def in_container() -> bool:
    return Path("/.dockerenv").exists()


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    path = db_path()
    try:
        if args.backfill is not None:
            if args.backfill <= 0:
                sys.exit("--backfill needs a positive number of minutes")
            # Inside the container, the backend's process shares this
            # kernel and SQLite's locks work; from the host they may not.
            if not in_container() and backend_running(args.port):
                sys.exit(
                    f"A backend is running on port {args.port}. Writing the "
                    "database from here at the same time can corrupt it when "
                    "that backend runs in Docker. Backfill inside its "
                    "container instead:\n\n"
                    f"    docker compose exec backend python backend/app/main.py --backfill {args.backfill:g}\n\n"
                    "or stop the backend first."
                )
            asyncio.run(backfill(path, args.backfill, seed=args.seed))
            return
        if args.once or args.no_api:
            asyncio.run(
                run(
                    path,
                    once=args.once,
                    seed=args.seed,
                    retention_hours=args.retention_hours,
                )
            )
            return
        # Check before starting uvicorn, for a plain message instead of a
        # failed-startup traceback. The app's lifespan checks again.
        if args.api_only:
            check_schema(path)
        else:
            prepare_database(path)
    except DatabaseNotReady as error:
        sys.exit(str(error))
    except KeyboardInterrupt:
        logger.info("stopped")
        return
    app = create_app(
        path=path,
        generate=not args.api_only,
        seed=args.seed,
        retention_hours=args.retention_hours,
        cors_origins=args.cors_origin or None,
    )
    logger.info("API docs: http://127.0.0.1:%d/docs", args.port)
    logger.info(
        "App base URL: http://127.0.0.1:%d (desktop, web, iOS Simulator); "
        "http://10.0.2.2:%d (Android emulator)",
        args.port,
        args.port,
    )
    # One worker only: each worker would run its own generator. log_config
    # None sends uvicorn's logs through the root logger configured above.
    uvicorn.run(app, host=args.host, port=args.port, log_config=None)


if __name__ == "__main__":
    main()
