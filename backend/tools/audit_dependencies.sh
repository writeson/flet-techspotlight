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

# Advisories accepted until a fix is released. Give each one a reason and a
# removal condition, and delete it as soon as a fixed version is locked.
#
# GHSA-rr9w-vmjp-9cg9 (CVE-2026-137940): Pillow ImageMath crashes (SIGFPE)
#   on INT32_MIN divided by -1. Pillow is only in frontend/tests (pulled in
#   by flet's test tooling), not in the shipped app, and nothing here uses
#   ImageMath. No fixed release as of 2026-12-26 (latest: 13.0.0). Remove
#   once a fix ships: `uv lock --upgrade-package pillow`.
ignored=(
    --ignore-vuln GHSA-rr9w-vmjp-9cg9
)

for project in backend/app backend/migrations backend/tests backend/tools frontend/app frontend/tests; do
    echo "== pip-audit: $project"
    req="$(mktemp)"
    uv export --project "$project" --format requirements-txt \
        --no-emit-project --no-emit-package heatmap-shared \
        --no-hashes --no-dev -o "$req"
    uv run --project backend/tools pip-audit --no-deps --strict "${ignored[@]}" -r "$req"
    rm -f "$req"
done
