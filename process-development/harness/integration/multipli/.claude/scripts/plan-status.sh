#!/usr/bin/env bash
# Set each listed issue to Planned on org project 2, through set-status.sh.
# Usage: plan-status.sh <issue-number>...
# An issue that is In Progress, Ready, Not Ready, Complete, Needs Review or Done is skipped and named.
# The logic is in plan_status.py; see its docstring for the exit codes.
exec python3 -I -B "$(dirname "$0")/plan_status.py" "$@"
