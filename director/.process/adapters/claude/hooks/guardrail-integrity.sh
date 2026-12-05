#!/usr/bin/env bash
# PreToolUse, PostToolUse and PostToolUseFailure (every tool) and SessionStart hook: stop the session when a guardrail
# file (.claude/hooks/**, .claude/settings*.json except settings.local.json, .githooks/**) differs from HEAD, a
# guardrail folder is a symlink, or core.hooksPath isn't .githooks once .githooks/ is in HEAD. The check is in
# guardrail-integrity.py and fails closed. Claude Code lets the session go on when a hook fails, so this wrapper
# prints the stop itself when python3 is missing or the core exits with an error. On PreToolUse the stop also denies
# the tool call, since continue: false alone doesn't stop it; without a readable event name it still stops.
input=$(cat)
stop() {
  reason="Guardrail integrity check: the check couldn't run ($1). Settings stay the user's; agents install guardrail builds only from a QA-passed scratch worktree, never the live paths."
  deny=""
  if [[ $input =~ \"hook_event_name\"[[:space:]]*:[[:space:]]*\"PreToolUse\" ]]; then
    deny=', "hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": "'"$reason"'"}'
  fi
  printf '{"continue": false, "stopReason": "%s", "systemMessage": "The guardrail integrity check stopped the session: fix the hook, or commit or restore the guardrail files."%s}\n' "$reason" "$deny"
  exit 0
}
command -v python3 >/dev/null 2>&1 || stop "python3 not found"
output=$(printf '%s' "$input" | python3 -I -B "$(dirname "$0")/guardrail-integrity.py")
status=$?
[ "$status" -eq 0 ] || stop "the Python core exited with status $status"
[ -z "$output" ] || printf '%s\n' "$output"
exit 0
