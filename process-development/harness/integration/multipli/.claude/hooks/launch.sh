#!/usr/bin/env bash
# Stub (#1771): the launcher is .process/adapters/claude/hooks/launch.sh (`launch.sh <hook> block|open`). A missing
# adapter file refuses (exit 2) for block, and for open prints the skip note and exits 0 (exit 2 on Stop keeps the
# session running).
kit=/run/process-kit
if [[ ! -d "$kit" ]]; then kit="$HOME/.process"; fi
adapter="$kit/adapters/claude/hooks/launch.sh"
if [ ! -f "$adapter" ]; then
    if [ "${2-}" = open ]; then
        printf '{"systemMessage": "launch.sh hook failed; check skipped"}\n'
        exit 0
    fi
    echo "launch.sh hook: .process/adapters/claude/hooks/launch.sh not found; blocking" >&2
    exit 2
fi
exec "$BASH" "$adapter" "$@"
