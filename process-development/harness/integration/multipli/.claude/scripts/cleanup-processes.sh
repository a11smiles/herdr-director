#!/usr/bin/env bash
# Stop orphaned or stale processes, from one ps snapshot, and never live work. Usage: cleanup-processes.sh [--dry-run].
# --dry-run prints the project cleanup plan and stops nothing (#1375).
# The logic is in cleanup_processes.py; see its docstring for the rules and the exit codes.
exec python3 -I -B "$(dirname "$0")/cleanup_processes.py" "$@"
