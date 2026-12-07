#!/usr/bin/env bash
# Edit an issue in the registered repository: body, comment, label, sub-issue and blocked-by links, milestone, iteration,
# status, close and reopen. The command guard refuses raw gh and GraphQL for these.
# Usage: edit-issue.sh body <n> <file|->; comment <n> <file|->; label <n> add|remove <label>; sub-issue <parent> <child>;
# blocked-by <n> <blocker>; milestone <n> <title>|none; iteration <n> <title>|none; status <n> <status>; close <n>;
# reopen <n>. Each verb makes one gh write and reads the result back.
# The logic is in edit_issue.py; see edit_issue.py's docstring for the exit codes.
exec python3 -I -B "$(dirname "$0")/edit_issue.py" "$@"
