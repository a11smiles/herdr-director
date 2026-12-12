#!/usr/bin/env bash
# Select the next issue to work on from org project 2: every Not Ready issue before any new issue (#2300).
# The logic is in select_next.py; see its docstring for the output and the exit codes.
exec python3 -I -B "$(dirname "$0")/select_next.py" "$@"
