#!/usr/bin/env bash
# Prepare, check, restore, build and run mutant workspaces: scratch copies of a commit outside the repository (#2482).
# Usage: mutant-workspace.sh prepare <commit> | check <path> | restore <path> | build <solution> [--marker <text>]
#        | run <timeout> --clean <seconds> --in <path> -- <command> [<arg>...]
# The logic is in mutant_workspace.py; see its docstring for the layout, the isolation and the exit codes.
exec python3 -I -B "$(dirname "$0")/mutant_workspace.py" "$@"
