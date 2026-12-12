#!/usr/bin/env bash
# Stub (#1771): the hook is .process/adapters/claude/hooks/session-state.sh. A missing adapter file goes on with a note.
kit=/run/process-kit
if [[ ! -d "$kit" ]]; then kit="$HOME/.process"; fi
adapter="$kit/adapters/claude/hooks/session-state.sh"
[ -f "$adapter" ] || { echo "session-state hook: .process/adapters/claude/hooks/session-state.sh not found, so the session state wasn't loaded."; exit 0; }
exec "$BASH" "$adapter" "$@"
