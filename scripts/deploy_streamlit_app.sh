#!/usr/bin/env bash
# =============================================================
# Serving Layer (app) | Deploy the Avelto Rental Ops Streamlit app (container runtime)
# 1) src/streamlit/01_app_infra.sql   : compute pool + stage (IF NOT EXISTS)
# 2) upload src/streamlit/avelto_ops_app/* to @RENTAL_OPS.GOLD.streamlit_src/avelto_ops_app/
# 3) src/streamlit/02_avelto_ops_app.sql : CREATE OR REPLACE STREAMLIT + ADD LIVE VERSION
# Rerun to deploy code changes (steps 2 + 3 re-copy the files into a new live version).
# Usage: scripts/deploy_streamlit_app.sh [--skip-infra]
# Cost: the pool starts when the app is first opened; suspend it after review:
#   snow sql -c rental-dev -q "ALTER COMPUTE POOL AVELTO_APP_POOL SUSPEND"
# =============================================================
set -euo pipefail

CONNECTION="${SNOW_CONNECTION:-rental-dev}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
APP_DIR="$ROOT/src/streamlit/avelto_ops_app"
STAGE="@RENTAL_OPS.GOLD.streamlit_src/avelto_ops_app"

if [[ "${1:-}" != "--skip-infra" ]]; then
    snow sql -c "$CONNECTION" -f "$ROOT/src/streamlit/01_app_infra.sql"
fi

# Mirror the repo: clear the stage folder first, because CREATE STREAMLIT copies EVERYTHING in it
# (a deleted local uv.lock stayed on the stage and broke a deploy on 2026-11-27).
snow sql -c "$CONNECTION" -q "REMOVE ${STAGE}/"

# Upload every app file (skip caches and local venvs), keeping sub-folders.
cd "$APP_DIR"
find . -type f ! -path '*/__pycache__/*' ! -path './.venv/*' ! -name '*.pyc' -print0 |
while IFS= read -r -d '' f; do
    rel="${f#./}"
    dir="$(dirname "$rel")"
    target="$STAGE/"
    [[ "$dir" != "." ]] && target="$STAGE/$dir/"
    snow stage copy "$APP_DIR/$rel" "$target" -c "$CONNECTION" --overwrite --no-auto-compress
done

snow sql -c "$CONNECTION" -f "$ROOT/src/streamlit/02_avelto_ops_app.sql"
