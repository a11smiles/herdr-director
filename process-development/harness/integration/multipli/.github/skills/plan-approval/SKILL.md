---
name: plan-approval
description: "Use before initial development to obtain plan approval for the written acceptance criteria. Route a later failure of an approved criterion through the Director's correction handoff."
---

# Plan approval

Follow [plan approval](/run/process-kit/workflows/plan-approval.md) for the plan
record, the loop and the exit codes. Run every step through the script; never
write the record or launch a reviewer yourself.

1. `.process/scripts/plan-review path <n>` prints the record path.
2. Write the plan with the project's assigned architect from the issue's acceptance criteria: one
   `## Criterion k` section per criterion, quoting it verbatim.
3. `.process/scripts/plan-review check <n> <plan.md>` names any missing criterion.
4. `.process/scripts/plan-review submit <n> <plan.md>` requests the registered plan reviewer and records
   the version and verdict. Check the exit status of every submit or revise first.
5. On exit 5, stop automatic review immediately. Leave the issue in Needs Review for human review.
   On exit 4, preserve the unavailable verdict and hand the evidence to the Director. Keep development gated.
   On a completed rejection within the automatic allowance, correct the specific counterexample and
   use `.process/scripts/plan-review revise <n> <plan.md>` once. Follow the same exit checks.
6. `.process/scripts/plan-review store <n>` stores an approval the script has
   not stored yet (submit and revise already store on approval).
7. `.process/scripts/plan-review gate <n>` must exit 0 before the first code
   change. Commit the record with the task's work.
8. Once the gate passes, show the plan in the Herdr plan tab with [plan-tracking](../plan-tracking/SKILL.md).
