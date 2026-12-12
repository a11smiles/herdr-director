---
name: backlog-management
description: "Create, triage and remediate multipli GitHub issues: labels, native blocking dependencies, readiness and status. Use for new work, defects, backlog triage or cleaning up issues."
---

# Backlog management

Use the installed [project manager role](/run/process-kit/roles/project-manager.md) for issue creation,
triage and remediation. Apply the [issue lifecycle](/run/process-kit/workflows/issue-lifecycle.md)
and [question workflow](/run/process-kit/workflows/questions.md).
Use the [task template](/run/process-kit/templates/task-issue.md),
[ready definition](/run/process-kit/definitions/definition-of-ready.md),
[complete definition](/run/process-kit/definitions/definition-of-complete.md)
and [done definition](/run/process-kit/definitions/definition-of-done.md).
Project CLI commands, status helper and labels:
[issue-tracker](../../../.process/project/issue-tracker.md).

Change issues only through the three scripts of this `backlog-management` skill,
never with a typed `gh` write, REST or GraphQL: `.claude/scripts/new-issue.sh`
creates an issue, `.claude/scripts/edit-issue.sh` edits its body, comments,
labels, links (sub-issue, blocked-by), closes and reopens it, and
`.claude/scripts/set-status.sh` sets the Status and adds the issue to the
project. `gh issue list|view` and GET `gh api` reads stay. The command guard
refuses the typed forms; when it refuses one, report the refusal and use the
script, never route around it.

In a managed worker grant, report incidental findings with `process-worker incidental` and feature decisions with `process-worker product-question`. The owning broker invokes the project issue writer and verifies placement. Continue the assigned Task under its original criteria.
