#!/usr/bin/env bash
# PostToolUse hook (Agent|SendMessage): remind the architect to keep configured state and the event log current, naming
# the agent and whether it has a Running agents row. The logic is in registry-reminder.py.
# This launcher never blocks and always exits 0. Missing Python, a nonzero core exit, or nonempty malformed/multiline core output produces one generic context note. Successful empty core output is silent.
# Inputs: PATH/python availability and core stdout/exit; core stderr is suppressed. A closed or broken stdout is
# ignored.
trap '' PIPE
fallback='{"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": "registry-reminder hook: context unavailable."}}'
prefix='{"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": '
emit() {
  printf '%s\n' "$1" 2>/dev/null
  exit 0
}
command -v python3 >/dev/null 2>&1 || emit "$fallback"
output=$(python3 -I -B "$(dirname "$0")/registry-reminder.py" 2>/dev/null)
status=$?
[ "$status" -eq 0 ] || emit "$fallback"
[ -n "$output" ] || exit 0
[[ $output != *$'\n'* ]] || emit "$fallback"
[[ $output == "$prefix"* ]] || emit "$fallback"
emit "$output"
