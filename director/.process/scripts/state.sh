#!/usr/bin/env bash
# Read and write the session state file, .plans/STATE.md.
# Usage: state.sh show | received | log | stalled | set-section | agent-start | agent-stop | queue-add | queue-remove | report | stack-refresh [<TREE>].
# The logic is in state.py; see its docstring for the sections, the line cap and the exit codes.
exec python3 -I -B "$(dirname "$0")/state.py" "$@"
