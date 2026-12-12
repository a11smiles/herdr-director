#!/usr/bin/env bash
# Open a task's PR. Usage: open-pr.sh <task-number> <title> <body-file>. There is no base option (ruling Q4).
# One PR closes one task, and a task with a sub-issue that isn't a Question gets no PR, by design: rule 7 of
# .process/workflows/branching-and-queue.md, "One PR, one task". A Question sub-issue is context (#2748).
# Refused before any PR call unless the task is open and has no sub-issue that isn't a Question, the body closes the
# task or refers to it with Refs #<task>, closes no issue twice and none in another repository, and each other issue
# it closes is an open Task without the question label and without a sub-issue that isn't a Question (#1418). On a
# branch in a gh stack it refuses --base. A branch that already has an open or merged PR gets no new PR (ruling Q10).
# Otherwise, on a stacked branch it refuses while another stack branch has no PR, and then runs gh stack submit
# --auto --open, then gh pr edit with the title and body file (ruling Q8); on a branch outside any gh stack it always
# opens the PR on main (Q-branching, #1776: the branch starts from main, or from another open PR's head when it
# needs that PR's code), refused when the branch
# conflicts with main's head, and prints the PR's base and mergeable state (open_pr.py:256 create_pr(title, body_file,
# "main"); conflict_refusal :253; merge_state :369). A task's branch must be issue-<task-number>-<name>, or it is
# refused before any PR call (open_pr.py:359 branch_refusal, before stack_view :362). Then
# it reads back the PR's closing references (exactly the issues the body closes, possibly none, or none on a queued
# PR whose body closes them, #1486; otherwise the PR is left open and its number printed: ruling Q7), prints each
# unresolved review thread with its path, line, author and first comment's body (rulings Q10 and N3), and sets no
# Status (#1811; open_pr.py:378-381): the task stays In Progress, and Complete is set only through set-status.sh after
# QA passes, which runs delivery-check.sh at the pushed head (.process/scripts/set_status.py:660).
# A performance review, which has no issue, uses open-pr.sh --review <title> <body-file> (spec check GS-5): refused
# unless the title starts with "[performance review] " and the body has no closing keyword. A branch with an open or
# merged PR gets no new PR; otherwise it opens the PR on main, as above (open_pr.py:403 main_pr; merge_state :406),
# and its branch name isn't checked (only open_pr calls branch_refusal, :359). It reads no issue, makes no stack call,
# does no closing read-back and sets no Status.
# The logic is in open_pr.py; see its docstring for the exit codes.
exec python3 -I -B "$(dirname "$0")/open_pr.py" "$@"
