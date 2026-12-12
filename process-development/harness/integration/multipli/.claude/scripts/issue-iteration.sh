#!/usr/bin/env bash
# Print an issue's iteration on org project 2, from one read-only gh call.
# Usage: issue-iteration.sh <issue-number>
# Prints "#<n> Iteration: <title> <start> <days>d (current|past|future)", or "#<n> Iteration: none (backlog)".
# The logic is in issue_iteration.py; see its docstring for the exit codes.
exec python3 -I -B "$(dirname "$0")/issue_iteration.py" "$@"
