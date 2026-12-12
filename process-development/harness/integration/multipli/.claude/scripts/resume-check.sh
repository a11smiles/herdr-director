#!/usr/bin/env bash
# The resume check (#2304) alone: list each In Progress Task that has blockers, with whether each blocker is merged
# into the train, and refuse (exit 2) while one is resumable. Usage: resume-check.sh. Exit 0 new work is allowed, 2
# refused, 3 a read failed (the item is named). The logic is in resume_check.py; see its docstring.
exec python3 -I -B "$(dirname "$0")/resume_check.py" "$@"
