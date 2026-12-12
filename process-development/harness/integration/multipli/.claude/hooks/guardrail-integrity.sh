#!/usr/bin/env bash
# Stub (#1771): the hook is .process/adapters/claude/hooks/guardrail-integrity.sh. A missing adapter file stops the
# session, as the hook does when its check can't run (on PreToolUse the stop also denies the call).
kit=/run/process-kit
if [[ ! -d "$kit" ]]; then kit="$HOME/.process"; fi
adapter="$kit/adapters/claude/hooks/guardrail-integrity.sh"
if [ ! -f "$adapter" ]; then
  input=$(cat)
  reason="Guardrail integrity check: the check couldn't run (.process/adapters/claude/hooks/guardrail-integrity.sh not found). Settings stay the user's; agents install guardrail builds only from a QA-passed scratch worktree, never the live paths."
  deny=""
  if [[ $input =~ \"hook_event_name\"[[:space:]]*:[[:space:]]*\"PreToolUse\" ]]; then
    deny=', "hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": "'"$reason"'"}'
  fi
  printf '{"continue": false, "stopReason": "%s", "systemMessage": "The guardrail integrity check stopped the session: fix the hook, or commit or restore the guardrail files."%s}\n' "$reason" "$deny"
  exit 0
fi
exec "$BASH" "$adapter" "$@"
