#!/usr/bin/env bash
# Save the reviewer's latest Not Ready comment on an item word for word, and record its path with state.sh.
# Usage: save-verdict-comment.sh <n>
# The logic is in save_verdict_comment.py; see its docstring for the rules and the exit codes.
exec python3 -I -B "$(dirname "$0")/save_verdict_comment.py" "$@"
