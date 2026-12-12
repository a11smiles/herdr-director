#!/usr/bin/env bash
# Print the hourly status report from .plans/STATE.md, the project's Not Ready and Needs Review items and the open
# issues, or "No change since HH:MM:SS." (and any Not Ready or Needs Review items) when nothing changed.
# Usage: status-report.sh
# The logic is in status_report.py; see its docstring for the record it keeps and the exit codes.
exec python3 -I -B "$(dirname "$0")/status_report.py" "$@"
