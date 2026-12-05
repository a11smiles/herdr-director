#!/usr/bin/env bash
# Run discovered script tests, then the optional project gate and end-to-end check.
# Usage: run-checks.sh [--gate] [--e2e]. The Python runner owns validation and logs.
# Ignore planted bytecode even when Python's -B prevents writing new bytecode.
exec python3 -I -B -X pycache_prefix=/nonexistent/kit-no-bytecode "$(dirname "$0")/run_checks.py" "$@"
