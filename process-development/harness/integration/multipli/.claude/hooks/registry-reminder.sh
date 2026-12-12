#!/usr/bin/env bash
# Stub (#1771): the hook is .process/adapters/claude/hooks/registry-reminder.sh. It never blocks: a missing adapter
# file prints a note and exits 0.
kit=/run/process-kit
if [[ ! -d "$kit" ]]; then kit="$HOME/.process"; fi
adapter="$kit/adapters/claude/hooks/registry-reminder.sh"
[ -f "$adapter" ] || { echo '{"systemMessage": "registry-reminder hook: .process/adapters/claude/hooks/registry-reminder.sh not found; reminder skipped"}'; exit 0; }
exec "$BASH" "$adapter" "$@"
