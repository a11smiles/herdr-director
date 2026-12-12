#!/usr/bin/env bash
# Check a task PR's delivery text and commit messages before it is set Complete (#1481).
# Usage: delivery-check.sh <pr-number> [--red <red-sha> -- <test-command>...], run in a work tree that holds the PR's
# head commit. Prints one line per problem (a stale or missing Head line, a body SHA that isn't an ancestor of the
# head, a local path, closing keywords, the body's Lane and parent Refs lines, and each commit's Lane, Refs and closing
# keyword; the body needs exactly one closing keyword, for the task: rule 7 of
# .process/workflows/branching-and-queue.md, "One PR, one task"). With --red, for a behavior change, it also checks the red commit's place and stubs, and runs the test
# command in a scratch worktree: it must fail on its assertions at the red commit and pass at the head.
# The logic is in delivery_check.py; see its docstring for the exit codes.
exec python3 -I -B "$(dirname "$0")/delivery_check.py" "$@"
