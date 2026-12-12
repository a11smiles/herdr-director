#!/usr/bin/env bash
# Select the next Requirement for an agent by a fixed rule, or validate one (#2317). Usage:
#   select-requirement.sh next --agent <name> [--ledger <path>]
#   select-requirement.sh adopt <issue-number> --agent <name> [--ledger <path>]
#   select-requirement.sh validate <issue-number>
# `next` names the Requirement in the oldest eligible iteration with no open blocker and each skipped one's reason;
# it refuses an agent that holds an unfinished Requirement. `validate` refuses a Requirement spanning iterations.
# The logic is in select_requirement.py; see its docstring for the exit codes.
exec python3 -I -B "$(dirname "$0")/select_requirement.py" "$@"
