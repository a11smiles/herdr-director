#!/usr/bin/env bash
# Save a non-writing role's report byte for byte from its transcript, and record the path against the agent.
# Usage: save-report.sh <agent-id> [--turn <k>]
# The logic is in save_report.py; see its docstring for the rules and the exit codes.
exec python3 -I -B "$(dirname "$0")/save_report.py" "$@"
