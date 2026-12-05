#!/usr/bin/env bash
# SessionStart hook (startup|resume|compact): print configured state, with its age, and the architect's coaching as
# context. Read-only. The logic is in session-state.py; without python3 the session goes on with a note.
# Inputs: PATH/python availability and core exit/stdout; core stderr is suppressed. Empty successful output
# is silent; interpreter/core failure emits one generic nonblocking note.
command -v python3 >/dev/null 2>&1 || { echo "session-state hook: context unavailable."; exit 0; }
output=$(python3 -I -B "$(dirname "$0")/session-state.py" 2>/dev/null)
status=$?
if [ "$status" -ne 0 ]; then
  echo "session-state hook: context unavailable."
elif [ -n "$output" ]; then
  printf '%s\n' "$output"
fi
exit 0
