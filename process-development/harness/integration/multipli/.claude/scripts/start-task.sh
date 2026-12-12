#!/usr/bin/env bash
# Set a task and each open ancestor to In Progress on org project 2, through set-status.sh, only from Todo, Planned
# or no Status. Usage: start-task.sh <task-number>. A Question ancestor gets no Status (#1693).
# A Question task is refused before any Status read (#1693).
# A closed or Done task is refused. A task whose parent Requirement or Bug has an open Question sub-issue (type
# Question or label `question`, exact case) whose last comment isn't `Closed YYYY-MM-DD.` is refused, each such Question named
# by number and title; nothing is changed. A task whose parent or grandparent has an open blocker that isn't in the
# merge train is refused, each blocker named (#2309). A closed ancestor is skipped; a Done ancestor is skipped and named; any
# other Status is kept and named ("Kept #N: <Status>.").
# A Task that would be set In Progress is refused while 10 other Tasks are In Progress (#2307); the refusal names them.
# A task with no Codex-approved plan record is refused (#2321): plan-review's gate runs in the current worktree, and
# its line is printed unchanged.
# The logic is in start_task.py; see its docstring for the exit codes.
exec python3 -I -B "$(dirname "$0")/start_task.py" "$@"
