#!/bin/sh
# Bring the mounted database's schema up to date, then start the backend.
# Arguments are passed to backend/app/main.py.
set -eu

if [ ! -f "$HEATMAP_DATA_DB" ]; then
    echo "No database at $HEATMAP_DATA_DB." >&2
    echo "Mount the directory holding heatmap_data.db at /data (see README.md, \"Build the database\")." >&2
    exit 1
fi

cd /repo/backend/migrations
alembic upgrade head

cd /repo/backend/app
# 0.0.0.0: inside a container, 127.0.0.1 is unreachable from the host and
# from the frontend container.
exec python main.py --host 0.0.0.0 "$@"
