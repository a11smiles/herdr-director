# Definition of done

An issue is Done when its change has been merged into the default branch, and
not before. This file defines Done and who sets it; the skills' Done and
Ready status rows point here.

Done is set after Complete
([definition-of-complete.md](definition-of-complete.md)) and, where
`project.json` has `codex`, after the reviewer accepts the change.

## Conditions

| # | Condition | How it's checked |
| --- | --- | --- |
| 1 | **The change is merged.** The change that closes the issue has been merged into the default branch (`repository.defaultBranch`, where `project.json` has `repository`). An open, closed-unmerged or missing change isn't Done. Citing the train merge commit (the commit that merged the change; where the project has no train, the merge commit) on the issue is part of Done; it's never required at Complete ([definition-of-complete.md](definition-of-complete.md), rule 7). | The tracker's closing change for the issue, its merged state, and the merge commit cited on the issue. |
| 2 | **Set by the product owner.** Only the product owner sets Done. No agent, whether developer, coordinator or reviewer, sets it. | The status's history in the tracker; the roles allowed to set Done in `project.json` (`tracker.statuses`, the `setBy` of the entry that `tracker.doneStatus` names, default Done), where `project.json` has `tracker`. |
| 3 | **A parent is finished when its children are.** A parent (a Feature, Requirement, Bug or Task with children) has no change of its own and is never worked on directly. It's finished when every one of its children is finished. | The tracker's sub-issue list for the parent. |

## Rules

1. **Done only after the merge.** Marking an item Done closes it, so Done
   comes only after its change merges. Setting it earlier closes an issue
   whose work isn't on the default branch.
2. **Ready is the reviewer's acceptance, not Done.** Where `project.json` has
   `codex` and its tracker has a Ready status, Ready means the reviewer
   accepted the change. Only the reviewer sets Ready and Not Ready (named in
   `codex.sets`); no other agent does. A Ready change still isn't Done until
   it merges and the product owner sets Done. This rule applies only when
   `project.json` has `codex` and the tracker has those statuses.
3. **Finding a premature Done.** A Done item whose change isn't merged, or
   that has no change, is premature. Where `project.json` has `tracker`, the
   kit's done-guard, `scripts/done-guard` (#1762), finds them. Report each one
   to the product owner.
4. **Names come from `project.json`.** The product owner, the reviewer and
   every other role are named here by role. The people or harnesses that
   fill each role are in `owners`, and, where `project.json` has `tracker`,
   who may set each status is in `tracker.statuses`.
5. **Merged is the train's record that the change is on the default
   branch, not Done.** Where `project.json` has `train.mergedStatus` (Merged)
   and its tracker has that status, the merge train's run sets it, and no
   other role does, on each closing issue that was Ready, only after the
   train merges and the run verifies that the default branch holds the
   change's head and that the host shows the change merged
   ([merge-train.md](../workflows/merge-train.md)). A Merged issue meets
   condition 1 and still waits for the product owner to set Done
   (condition 2). This rule applies only when `project.json` has
   `train.mergedStatus` and the tracker has that status.

## Sources

- Done means merged, set only by the product owner, and Ready as the
  reviewer's acceptance (conditions 1 and 2, rule 2): this project's
  backlog-management skill, "Status", whose Done and Ready rows this file
  replaces, and its team-orchestration skill, step 10.
- Done closes the item, so it comes only after the merge (rule 1): the
  product owner's observation, relayed by the architect for this task.
- Parents (condition 3): the product owner, received by 18:37:29 EST on
  2026-11-12: "for future reference **NEVER** work on the parent issue
  (Feature, Bug, Requirement, or Task). Always work on the child issues. The
  parent is finished when the children are finished."
- The done-guard (rule 3): the product owner, approved at 19:34:30 EST on
  2026-11-12: "I-done-guard: approved", a check that lists Done items whose
  change isn't merged.
- The merge commit cited at Done, never required at Complete (condition 1):
  the product owner, received by 12:18:59 EST on 2026-11-24: "it must be
  Complete *before* it reaches the train. If it's not complete, the train
  never picks it up" (#2450).
- Merged, set only by Codex after the train merge is verified (rule 5): the
  product owner's rulings on #2456, received by 12:49 EST on 2026-11-24; and
  2026-11-17: "for all Ready issues that are successfully merged into
  `main`, their status should be updated to "Merged"".
- Generic wording: the product owner, received by 20:00:14 EST on
  2026-11-12: "make sure the instructions are clear but also can be applied
  to (and not restrict) other projects that don't have the same constraints
  or implications".
