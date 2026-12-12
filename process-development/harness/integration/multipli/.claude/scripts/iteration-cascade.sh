#!/usr/bin/env bash
# Preview the iteration moves an issue's parent chain needs (issue-lifecycle.md status rule 3), from read-only gh calls.
# Usage: iteration-cascade.sh <issue-number> --dry-run
# The logic is in iteration_cascade.py; see its docstring for the output and the exit codes.
exec python3 -I -B "$(dirname "$0")/iteration_cascade.py" "$@"
