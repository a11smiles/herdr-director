#!/usr/bin/env bash
# Run the full QA matrix on a pull request's exact head and write its evidence.
# Usage: qa-matrix.sh <pr number> | qa-matrix.sh --ref <sha> --rows <id,...> (the chosen rows at a commit; see qa-matrix.py)
# The rows are the matrix entries of the head's .process/project.json, each run in a scratch clone under $TMPDIR; a
# heavy row runs through .process/scripts/heavy-lock. Prints the QA block for the PR body, then the evidence file's path.
# A native broker launches the isolated matrix issuer; heavy rows verify that issuer before receiving QA admission.
# Exit codes: 0 every row passed; 1 a row failed, was blocked or is pending; 2 refused, running no row; 130 interrupted.
# The logic is in qa-matrix.py; see its docstring.
# -X pycache_prefix=<nowhere> makes Python ignore every __pycache__ in the checkout (-B only stops writing them).
exec python3 -I -B -X pycache_prefix=/nonexistent/qa-matrix-no-bytecode "$(dirname "$0")/qa-matrix.py" "$@"
