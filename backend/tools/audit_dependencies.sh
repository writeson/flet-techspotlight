#!/usr/bin/env bash
# Audit the locked dependencies of the six uv app projects for known
# vulnerabilities using pip-audit (PyPI JSON API / OSV). Exits non-zero on
# the first project with a finding, so it can run directly as a pre-commit
# hook or in CI.
#
# Usage (from the repo root, as pre-commit does):
#
#     backend/tools/audit_dependencies.sh
#
# Requires: uv (for export) and pip-audit (installed in backend/tools/.venv).

set -euo pipefail

cd "$(dirname "$0")/../.." # repo root

for project in backend/app backend/migrations backend/tests backend/tools frontend/app frontend/tests; do
    echo "== pip-audit: $project"
    req="$(mktemp)"
    uv export --project "$project" --format requirements-txt \
        --no-emit-project --no-emit-package heatmap-shared \
        --no-hashes --no-dev -o "$req"
    uv run --project backend/tools pip-audit --no-deps --strict -r "$req"
    rm -f "$req"
done
