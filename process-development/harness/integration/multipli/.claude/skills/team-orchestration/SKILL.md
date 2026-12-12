---
name: team-orchestration
description: Coordinate Multipli's assigned specialists, claims, tests and handoffs in Herdr.
---

# Team orchestration

Use the installed [team orchestration procedure](/run/process-kit/skills/team-orchestration/SKILL.md) and [architect role](/run/process-kit/roles/architect.md). The broker owns dispatch and supplies the worker's issue, stage and receipt. Reconcile an existing terminal against that receipt before requesting new work.

Read the assigned role's current coaching in `.coaching/<role>.md`. Use `.claude/scripts/issue-iteration.sh` for the iteration, `.claude/scripts/preflight.sh` for tool admission, and the project's [QA](/run/process-kit/roles/qa-analyst.md), [heavy-run](../../../.process/project/heavy-runs.md) and [SQL pool](../../../.process/project/sql-pools.md) rules when preparing the handoff. Record scoped files and verify the worktree branch before committing. Report the observed check and failing row in the handoff. Use the [tracker guide](../../../.process/project/issue-tracker.md) for project status and [complete checks](../../../.process/project/complete-checks.md) for code scanning.
## Project checks and evidence

Get the current timestamp from `date '+%H:%M:%S %Z'`. Verify the latest coaching commit is an ancestor of the assigned checkout. Before starting the plan's checks, verify Docker, project SQL fixtures, a writable temporary directory and the duplicate-code checker with preflight.

Follow [QA in this project](../../../.process/project/qa.md) for tools and interpreters. Pass `-m:1` on .NET restore, build and test. Record baseline TRX or logs by level and commit. Use the assigned SQL lease and its private fixture metadata for service tests. Keep fixture passwords out of logs and PRs. Stop a detached heavy test using `.claude/scripts/heavy-lane.sh stop <group>` with the group printed by that run. The developer runs the assigned streams. QA cites that evidence and the independent run at the reviewed head.

Use `.claude/scripts/save-report.sh` for the non-writing role's report. Run `.claude/scripts/save-verdict-comment.sh` with the item number to save the latest marked Not Ready review, its head and its SHA-256 hash. Check the task's registry branch, compare the merged stack with its base, and use the documented PR and queue operations in the [branching workflow](/run/process-kit/workflows/branching-and-queue.md).

On a GitHub rate-limit response, save stderr and run `.claude/scripts/rate-limit-wakeup.sh <line-file>`. The owning broker releases the same assignment at its recorded reset time. On resume, `--at-start` reads the hold. If the capture lacks a time, specify `--bucket rest` or `--bucket graphql` for the recovery read. A scheduled review that returns exit 75 retries at its next eligible slot.

For an existing session handoff, inspect the original registry with `.claude/scripts/state.sh show`.
The owning Director records new actions in the signed journal. Use the [Director role](/run/process-kit/roles/director.md)
to recover that journal after a context clear. Herdr's project entry selects the Director independently of personal harness settings.

Use the [project schedule](../../../.claude/scheduled-jobs.md) for active jobs. The progress job reads the project's queue
and records a receipt for its slot. Use `.claude/scripts/timer-plan.sh` only to compare an archived schedule listing.
Developers obtain their assigned database fixtures from `.process/project/test-environment` and run their assigned
streams with `bash .process/project/test-stream.sh task` under the heavy-run procedure above. Use the complete checks above
for the project's `.claude/scripts/open-pr.sh` and `.claude/scripts/delivery-check.sh` contracts.
