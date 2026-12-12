#!/usr/bin/env bash
# Stub (#1771): the hook is .process/adapters/claude/hooks/message-times.sh. A missing adapter file blocks (exit 2).
kit=/run/process-kit
if [[ ! -d "$kit" ]]; then kit="$HOME/.process"; fi
adapter="$kit/adapters/claude/hooks/message-times.sh"
[ -f "$adapter" ] || { echo "message-times hook: .process/adapters/claude/hooks/message-times.sh not found; blocking" >&2; exit 2; }
exec "$BASH" "$adapter" "$@"
