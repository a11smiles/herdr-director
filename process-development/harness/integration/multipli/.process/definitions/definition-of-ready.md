# Definition of ready

No developer starts a task, and no one dispatches it, until every condition
below holds. This file is the only definition; every role, skill and harness
points here. Readiness is checked before the task's status moves to In
Progress; a task that fails any condition stays where it is, and the failing
condition is named.

Work happens only on child tasks. Developers build against the task's
acceptance criteria and nothing more, and tests still run red-first.

## Conditions

| # | Condition | How it's checked |
| --- | --- | --- |
| 1 | **It's a child task.** The issue has no sub-issues, Questions aside. A parent (a Feature, Requirement, Bug or Task with children) is never worked on; it's finished when its children are. PRs are opened only against Tasks, as rule 10 of [branching and queue](../workflows/branching-and-queue.md) says. | The tracker's sub-issue list for the task: empty, or only Questions. |
| 2 | **No open Questions under the task or its parent.** A Question is open until it's resolved (below). | The tracker's sub-issue lists for the task and for its parent: every Question in them is resolved. |
| 3 | **Rulings settled.** Every product-owner ruling the criteria depend on is recorded in the task or its parent, quoted with the time it was received, and none is still awaited. | The task's and parent's body and comments; the task doesn't carry the blocked label (when `project.json` has `labels.blocked`). |
| 4 | **Criteria clarified.** The acceptance criteria are complete and testable, written as `- [ ] <n>.` checkboxes under `### Acceptance criteria`, followed by the ticking paragraph from [the task template](../templates/task-issue.md), word for word. | The task's body: each criterion is a checkbox and names its expected result. |
| 5 | **Dependencies ready.** Every issue the task is blocked by has delivered what the task needs: merged, or in the open change the task's branch starts from. | The task's blocked-by list in the tracker, and each blocker's change. |
| 6 | **Lane worked out.** The task's lane comes from [risk-lanes.md](risk-lanes.md) (the highest lane any part matches) and is stated in the task issue in the `Lane:` line form that file gives. | The task's body: exactly one `Lane:` line, matching the highest lane in risk-lanes.md. |
| 7 | **Branch named for the child task.** The branch name carries the child task's own number (for example `issue-<task>-<short-name>`), never a parent's. | The branch name against the task's number: it contains that number, not a parent's. |
| 8 | **Files claimed.** Every file the task will edit is listed in its brief, and no other active task's claim overlaps it. | The brief's file list against every other active brief's file list: no path appears in both. |
| 9 | **QA's probes handed over.** QA's probe inputs and planned mutants, written from the criteria alone, are in the developer's brief. | The brief: a probe list and a mutant list, each tied to a criterion. |

## Rules

1. **Questions come before work.** Questions are asked and answered before
   any work on the issue they concern starts. Because work waits for the
   answers, an open Question never holds back Complete.
   - **Resolved:** a Question whose last comment is `Closed YYYY-MM-DD.`
     (status Resolved, where the project's tracker has statuses: `tracker`
     in `project.json`) counts as answered. Closing the issue stays with the
     product owner.
   - **Higher up:** a Question above the task's parent (under a Feature
     above a Requirement, say) holds the task back only when its criteria
     depend on the answer.
   - **Filed during work:** a Question filed while a task is In Progress
     pauses that task only if its criteria depend on the answer; otherwise
     the task continues.
2. **The business analyst clarifies the criteria before dispatch, never
   after a verdict.** Once a task is dispatched, its criteria aren't
   reworded to fit a QA or review verdict.
3. **QA first.** Before the developer starts, QA writes probe inputs (the
   cases it will try, including error paths and boundaries) and planned
   mutants (the changes to production code a test must catch) from the
   acceptance criteria alone, and hands them to the developer in the brief.
   The developer knows exactly what will be checked from the start.

## Sources

- Readiness, I-ready: the product owner, approved at 19:34:30 EST on
  2026-11-12: "I-ready: approved   Also, save it in a "definition-of-ready.md"
  so that it can be referenced."
- Building against the criteria, I-qa-first: the product owner, approved at
  19:34:30 EST on 2026-11-12: "Yes, tests should still run red-green, but
  developers should know exactly what the acceptance criteria is from the
  beginning. Developers should be building against the acceptance criteria
  and nothing more."
- Child tasks only: the product owner, received by 18:37:29 EST on
  2026-11-12: "for future reference **NEVER** work on the parent issue
  (Feature, Bug, Requirement, or Task). Always work on the child issues. The
  parent is finished when the children are finished."
- Questions before work: the product owner, received by 02:16:43 EST on
  2026-11-12: "it's not before a PR starts, it's before any work on the
  requirement starts. thereby, if work on the requirement is prevented until
  all questions are answered, the blocking of a Complete is a moot point".
  This replaced the rule received by 18:03:01 EST on 2026-11-11 that held an
  item back from Complete while a Question was open. Rule 1's three bullets
  are architect defaults (time not given).
- Criteria before dispatch: the architect, from the Q-classify results,
  19:43:34 EST on 2026-11-12.
- Conditions 4 and 5: this repository's team-orchestration skill, step 2
  ("dependency-ready issues" and "clarified acceptance criteria"), which this
  file replaces.
- Generic wording: the product owner, received by 20:00:14 EST on
  2026-11-12: "make sure the instructions are clear but also can be applied
  to (and not restrict) other projects that don't have the same constraints
  or implications".
