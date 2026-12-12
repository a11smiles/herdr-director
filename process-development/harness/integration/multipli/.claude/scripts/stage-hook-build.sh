#!/usr/bin/env bash
# Stage a QA-passed hook build from a scratch worktree, or write the day's single install request (#2485).
# Usage: stage-hook-build.sh <commit> | stage-hook-build.sh --request
# Run in the checkout. Writes only under its git-ignored .plans/hook-builds/ and never the live hook or settings
# paths; the install itself stays the product owner's. The logic is in stage_hook_build.py; see its docstring for
# the folders, the request and the exit codes.
exec python3 -I -B "$(dirname "$0")/stage_hook_build.py" "$@"
