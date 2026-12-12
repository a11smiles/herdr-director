#!/usr/bin/env bash
# Wait for the owning broker to release an existing rate-limited assignment.
# Usage: rate-limit-wakeup.sh [--at-start] [--bucket rest|graphql] <line-file>
# The logic is in rate_limit_wakeup.py; see its docstring for the output and the exit codes.
exec python3 -I -B "$(dirname "$0")/rate_limit_wakeup.py" "$@"
