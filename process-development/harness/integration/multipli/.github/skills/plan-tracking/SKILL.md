---
name: plan-tracking
description: "Show a task's Codex-approved plan in the Herdr plan tab and mark each step pending, in progress or done through scripts/plan-tab. Use after plan-review gate passes and as each plan step changes."
---

# Plan tracking

Run one script, `.process/scripts/plan-tab`, with one of its three modes.
Agents never call `director-plan` directly; only the script does, with its
`step` and `clear` subcommands.

1. `.process/scripts/plan-tab submit <n>`, after `plan-review gate <n>` exits 0
   ([plan-approval](../plan-approval/SKILL.md)): clears the plan tab, then sends
   every step of the approved plan as pending. Step N is the plan record's Nth
   criterion, its title that criterion's text. Run it again after a revision
   is re-approved, so no stale step is left.
2. `.process/scripts/plan-tab update <n> <step> <state>` as a step changes;
   `<state>` is `pending`, `"in progress"` or `done`. It prints the step's old
   and new state; the same update run twice prints the same line.
3. `.process/scripts/plan-tab clear <n>` clears the plan tab.

Run submit and every update from the same agent terminal (the developer's),
since the plan tab belongs to the terminal that runs the script. Each run
prints one line: exit 0 done or skipped, 1 bad arguments, 2 refused (an
unknown state, a step not in the plan record, a missing or unapproved record,
or no submit from this terminal), 3 a `director-plan`, `gh` or `git` call
failed.

In a plain terminal without `HC_TERMINAL_ID`, the line
`plan-tab: skipped: not in Herdr (HC_TERMINAL_ID is not set)` is expected:
the plan is still created, approved through `plan-review` and followed.
`plan-tab` is never a gate, and it never touches the plan record.
