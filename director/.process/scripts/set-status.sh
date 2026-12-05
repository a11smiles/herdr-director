#!/usr/bin/env bash
# Set an issue's Status on the project board that ../project.json names.
# Usage: set-status.sh <issue-number> <status>. The statuses this script sets are those of tracker.statuses whose
# setBy names an owner in tracker.scriptSetBy; any other status is refused, in any case and before any gh call, and
# a Question (tracker.questions) takes only its own statuses (#1693).
# The completion status for a task with an open PR runs delivery-check.sh on that PR from the current folder, and is
# refused, naming each gap, when it finds a problem, this folder's HEAD isn't the PR's pushed head, the pushed head
# moved while it ran, or delivery-check never checked the PR or exited 0 without its pass line: run it from the task's
# work tree (#1756; set_status.py delivery_gaps). A SIGINT, SIGTERM or SIGHUP, even a SIGINT that started ignored,
# ends it on one line with exit 130, 143 or 129 (the handler, installed before the imports).
# The logic is in set_status.py; see its docstring for the exit codes and the project.json keys it reads.
exec python3 -I "$(dirname "$0")/set_status.py" "$@"
