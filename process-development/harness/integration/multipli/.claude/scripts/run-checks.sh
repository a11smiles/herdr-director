#!/usr/bin/env bash
# Compatibility entry until the integration task updates callers: run_checks.py beside this file runs the kit's
# .process/scripts/run_checks.py, as heavy-lane.sh runs heavy_lane.py (#1834), with heavy-lane.sh's flags (heavy_lane.py's
# NO_BYTECODE). -X pycache_prefix=<nowhere> makes Python ignore every __pycache__ in the checkout.
exec python3 -I -B -X pycache_prefix=/nonexistent/multipli-no-bytecode "$(dirname "$0")/run_checks.py" "$@"
