#!/usr/bin/env bash
# Stub (#1771): the hook is .process/adapters/claude/hooks/no-scripted-replace.sh. A missing adapter file blocks (exit 2).
kit=/run/process-kit
if [[ ! -d "$kit" ]]; then kit="$HOME/.process"; fi
adapter="$kit/adapters/claude/hooks/no-scripted-replace.sh"
[ -f "$adapter" ] || { echo "no-scripted-replace hook: .process/adapters/claude/hooks/no-scripted-replace.sh not found; blocking" >&2; exit 2; }
exec "$BASH" "$adapter" "$@"
