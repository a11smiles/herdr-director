---
name: requirement-selection
description: Select an eligible requirement through the project's current readiness and capacity checks.
---

# Requirement selection

In projects with requirement coverage enabled, the native status command checks the Requirement assessment before moving a Requirement to Planned. For a Task it checks the parent assessment and the Task's Definition of Ready before either Planned or In Progress. Resolve the named gap before repeating the transition.

Use `process assess-requirement --project <checkout> --requirement <number> --check` for the Business Analyst's coverage decision. Each criterion needs an observable expected result plus implementation and verification coverage. The result names the issue and criterion that need attention. After editing scope, use the same command to assess the change. Repeated checks of unchanged scope reuse the signed result. To inspect its inputs, run `process requirement-context --project <checkout> --requirement <number>`.

Before preparing a Requirement for its iteration, run `process requirement-size --project <checkout> --requirement <number> --check ready`. Before creating a direct Task, use `--adding new --check link`. Before linking an existing Task, use its number with `--adding`. A refusal identifies the parent and measured reason. Open and closed Tasks count toward ten. Questions are reported separately.

The tracker permits 100 direct children of all types. At that limit, creating or attaching another Task sends one placement decision to the product owner through Herdr. Existing children can proceed. Check actual Project iteration and native dependency relationships when considering a prerequisite. The native In Progress command checks the Director's selected iteration.

Read `capacity` and `workload` in the Requirement context when assessing fit. The board's Task cap measures available slots across repositories sharing that board. A Task already assigned to the iteration occupies its slot. The workload lists unknown estimates and the longest known sequence of dependent Tasks. An explicit unmeasured budget stays unmeasured. Preparation and pre-start checks use the same signed scope assessment.

When splitting an existing Task, retain the original assessment receipt. The next review receives its original outcomes, written criteria and prerequisites. Map each outcome to one atomic delivery Task and cite the target criteria covering every original criterion. The original Task can keep one narrowed outcome. If all work transfers, the broker records the delivery Task numbers and refuses dispatch for the aggregate, including after a Director restart.

Use a complete paginated board snapshot and native blocker relationships. Prefer finishing work on an active requirement, subject to the existing Not Ready queue, current iteration, holds, scope, open-session cap and real resource availability. Keep work atomic, independently verifiable and runnable. Reserve capacity before dispatch and require the assigned worker's acknowledgment. Returned capacity triggers another eligibility check.

Handle eligible Not Ready work first. For new work in the selected iteration, prefer an already active Requirement. Among equally eligible Requirements, choose the lowest issue number, then use Task creation order and issue number within that Requirement. An unready sibling does not reserve a slot. Recompute eligibility on every pull so a newly unblocked sibling can use the next slot.

When planned file edits are known, list each repository-relative path as a backticked bullet under the Task's Write scope heading. Selection checks those paths against existing assignments. The architect supplies the full write scope in the plan. Development admission checks that scope again, including ordinary files and hot files.
