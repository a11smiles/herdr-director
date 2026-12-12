#!/usr/bin/env bash
# Compare a saved CronList listing with .claude/scheduled-jobs.md and print what to create.
# Usage: timer-plan.sh <listing-file> [--stream <label>]
# Prints one line per Claude job (present, differs, create) and one per listed job the file doesn't define.
# The logic is in timer_plan.py; see its docstring for the exit codes.
exec python3 -I -B "$(dirname "$0")/timer_plan.py" "$@"
