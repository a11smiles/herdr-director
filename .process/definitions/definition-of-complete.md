# Definition of complete

No one sets a task Complete, and no one hands it to review, until every
condition below holds at the change's final pushed head. This file is the
only definition; every role, skill and harness points here. A task that fails
any condition stays In Progress, and the failing condition is named.

Complete applies only to a child task's change: one task, one change, built
against the task's acceptance criteria and nothing more.

## Conditions

| # | Condition | How it's checked |
| --- | --- | --- |
| 1 | **Every acceptance criterion met, with exact counts.** Each criterion in the task is met as written, no more and no less. | QA's report quotes each criterion and the evidence that meets it, with exact counts (tests passed, failed and skipped; rows; files; lines), never "all", "about" or "most". QA has ticked every criterion's box in the task (`criteria check <task>` exits 0); `set-status.sh` refuses Complete otherwise, naming each unticked criterion. |
| 2 | **Red then green, per behavior.** Every behavior change has its own one-behavior test that fails on its assertion, for the expected reason, in the round's failing commit before the passing commit. In every round (the first build, and each fix round for QA, reviewer or code-review findings), every failing test of the round is written first and committed together as one failing commit, then all of the round's implementation is committed as the passing commit. Alternating test, implementation, test, implementation within a round is not allowed. The passing commit holds the minimal code; a red shown only after the code exists ("retrospective red") doesn't count. | The developer's hand-back quotes each test's red and green output. QA checks per round that one failing commit holding every new test of the round is followed by the passing commit holding the implementation; a round whose commits alternate test and implementation fails condition 2, and QA names the commits. Each failing commit is an ancestor of its passing commit and fails on its assertions when run. |
| 3 | **Independent approval for the lane.** The task's lane comes from [risk-lanes.md](risk-lanes.md), and the change has the approval that lane needs. | The lane's checks in risk-lanes.md, and, where the lane needs it, independent QA's completion recommendation. |
| 4 | **QA's matrix evidence.** Every `matrix` row QA runs ran at the final head, apart from carry-forward as [qa-matrix.md](qa-matrix.md) G30 allows, and is reported as [qa-matrix.md](qa-matrix.md) says. Which rows are QA's is in [qa-matrix.md](qa-matrix.md) rule 1. A failing or BLOCKED row holds Complete, unless the product owner exempted that row (qa-matrix.md rule 4; the project records exemptions in project-root `.process-records/notes/qa-matrix-exemptions.md`). | The change's QA section: one evidence row per `matrix` entry QA runs, each at the final head's full SHA, apart from carry-forward as qa-matrix.md G30 allows. |
| 5 | **Reviewer-form checks run.** When the project has a separate reviewer (`codex` in `project.json`), QA lists every check in the reviewer's checklist that QA runs (condition 4's rows and the gate), plus every opt-in or separately enabled test the change adds, touches or reaches in those rows, each with its gate at file:line, and runs each in the reviewer's documented form at the final head. Settings for those runs reach the scripts as their arguments, never as a variable typed on the command or exported process-wide. This applies only when `project.json` has `codex`. | QA's report holds that list with each check's result; a report without it doesn't count and is sent back. |
| 6 | **Code scanning passes and its findings are resolved.** Every code-scanning check run on the final head has finished and passes. Every code-scanning alert and every review-bot comment on the change is read, and each is either fixed on the same task branch (red-first for a behavior change, QA as usual) or answered with a one-line justification, then marked resolved, fixed or not. After any fix push, this repeats at the new head. A head with no code-scanning runs at all hasn't passed; push a new head to start them. This applies only when the effective project configuration names a code-scanning tool or review bot; project-root `.process-records/notes/complete-checks.md`, when present, gives the project's procedure and exceptions. | The change's checks at the final head; each alert and review thread resolved, with its fix commit or justification. |
| 7 | **Delivery check clean at the final pushed head.** The project's delivery check reports no problems at the head that was last pushed, with the red-commit check for a behavior change. A later push needs a new clean run. | The developer's hand-back quotes the clean run at the head SHA; a hand-back without one is sent back before QA starts. QA reruns it before PASS. |
| 8 | **Creation-order merge replay passes.** Replaying every open change onto the default branch in creation order (the kit's queue simulator, `scripts/queue-sim`) merges this change without conflict. | The replay's output, at this change's final head, showing each merge up to and including this one. |
| 9 | **The change closes exactly its child task.** Its description closes the one child task it fully delivers, with one closing keyword (rule 7 of [branching-and-queue.md](../workflows/branching-and-queue.md), "One PR, one task"), and refers (never closes) every parent. It never closes a parent (a Feature, Requirement, Bug or Task with children) or a Question. A change that only partly delivers its task refers to it instead of closing it. | The description's closing and reference lines, and the tracker's list of issues the change closes, which matches the closing lines exactly. A change based on another open change's branch, rather than the default branch, shows no closing list in the tracker; its description's closing lines count instead. |
| 10 | **Nothing else outstanding.** The change's dependencies are complete, and its decision records and documentation are written. Every check that wasn't run, or was blocked, is reported as such. | The task's blocked-by list, the decision records and documentation the change needs, and the report's list of unexecuted or blocked checks. |
| 11 | **QA gate passed.** Where the lane needs independent QA, QA's verdict passes the gate in [qa-gate.md](qa-gate.md), its only copy, at the final head. | QA's verdict holds the gate table that qa-gate.md requires. |

## Rules

1. **Checked at the final pushed head.** Every condition holds at the same
   head: the one last pushed. Evidence from an earlier head doesn't carry
   over, apart from carry-forward as [qa-matrix.md](qa-matrix.md) G30 allows;
   a new push reruns the checks at the new head.
2. **A merge-only head change on a Ready change leaves its Status alone.**
   When a change already accepted by review (Ready, where the project's
   tracker has that status: `tracker` in `project.json`) gets a new head only
   by merging another branch in, with no other edit, its Status isn't
   changed. The new head is reported to the product owner, who decides
   whether it's reviewed again.
3. **A Complete change that stops meeting condition 6 goes back.** A change
   already Complete but not yet accepted by review that fails condition 6
   returns to In Progress until it passes.
4. **Complete is the hand-off to review, not the end.** After every
   condition holds, the owner of the tracker's status (`owners` in
   `project.json`) sets Complete with the project's status tool, and review
   follows.

5. **Who edits the criteria boxes.** A task's acceptance criteria are
   `- [ ] <n>.` checkboxes under `### Acceptance criteria`, followed by this
   paragraph, word for word: "The developer implements these criteria and
   does not tick them. QA ticks a box only after independently validating
   that criterion; an unticked box means not validated." This rule
   is the only statement of who edits them; every role file points here.
   - Only QA ticks or unticks a box, and only after independently validating
     that criterion, through `criteria tick` (which needs evidence) or
     `criteria untick`. An unticked box means not validated; QA unticking
     one is allowed, and the criterion counts as not validated again.
   - The developer never edits a box.
   - The business analyst keeps owning the rest of the issue's content. When
     the analyst changes the text of a criterion QA already ticked, the
     analyst runs `criteria refresh <task>`: that tick is cleared and the
     criterion is flagged for QA to validate again.
   - `criteria check <task>` refuses a task with no checkbox criteria, an
     unticked box, a box ticked by hand (no QA record), a box ticked by
     anyone but QA, a tick whose criterion text changed since QA ticked it,
     a criterion that has gone missing since QA ticked, and a list line under
     the heading that isn't a well-formed criterion. `criteria refresh`
     clears a changed criterion's tick, brings the ledger's list of criteria
     up to date after a removal, and comments on the task that QA must
     validate again. `criteria edit-check` refuses an edit by any role but QA
     that changes a box; nothing runs it on its own, so `check` at Complete is
     what catches a box changed outside `criteria tick`.
   - A tick's provenance isn't authenticated: the ledger records the role the
     caller names, and every agent acts as the same GitHub user. QA validates
     each criterion whoever ticked it, and Complete also needs QA's passing
     verdict at the head (conditions 1 and 11).

6. **QA's part, in full.** QA's responsibility in this definition is exactly
   these four, each stated where this file points:
   1. the developer has implemented every acceptance criterion of the task;
   2. QA has checked, independently, that every criterion is implemented
      (condition 1);
   3. when QA has verified a criterion, it ticks that criterion's box in the
      task (rule 5);
   4. QA runs the unit tests of the streams the task's labels name, the
      matrix rows [qa-matrix.md](qa-matrix.md) rule 1 gives it (condition 4).
   Every other condition stays as written.

7. **Complete comes before the train; the merge is cited at Done.** A task
   is Complete before it reaches the train (the project's merge run that
   takes Complete changes to the default branch; where a project has no
   train, the merge itself). If it isn't Complete, the train never picks it
   up. So no acceptance criterion's Complete condition may require the train
   merge: each criterion is met at the change's final pushed head (for
   red-first evidence, each criterion's test or recorded run that failed
   before the change and passes at that head). The train-merge evidence,
   the merge commit, is cited at Done
   ([definition-of-done.md](definition-of-done.md), condition 1), never at
   Complete.

8. **A Requirement's own criteria are verified after its Tasks land.** A
   Requirement's boxes are never ticked by QA or by hand. When every direct
   Task of a Requirement has merged, its acceptance review (stage
   `requirement-acceptance`, the business analyst, beside the teams) judges
   each written criterion from the merged default branch and the Tasks'
   recorded evidence, and the process ticks the satisfied ones from that
   signed verdict with `criteria accept` (ledger role `requirement-acceptance`;
   `criteria.requirement_problems` is the check). The review runs at most twice
   for one state of the Requirement and its Tasks and again when a Task lands
   or a criterion changes.
9. **A criterion that is not satisfied gets a Task, in the current iteration.**
   For each not-satisfied or cannot-verify criterion the business analyst files
   one atomic Task under the Requirement (criterion, gap, citation, one
   verifiable criterion). The ten-Task limit on Tasks agents create under one
   Requirement does not apply to these Tasks and only to these: each is marked
   `acceptance-gap` in the record with the acceptance identity and criterion.
   The Requirement completes in its current iteration, so each gap Task takes
   the Requirement's iteration, never the standard placement of a new issue and
   never the backlog, even when the iteration's limits would refuse it; the
   process says so in one log line.
10. **An accepted Requirement is marked Done by the business analyst.** When
   every criterion is ticked, the business analyst's confirming turn (at most
   two) is followed by the process marking the Requirement Done and closing it
   (`set-status.sh --requirement-done`); the record keeps who and when
   ([definition-of-done.md](definition-of-done.md) condition 2).

## Sources

- Complete before the train, the merge cited at Done (rule 7): an item must
  be Complete before it reaches the train; if it is not Complete, the train
  never picks it up.
- QA's part and the full matrix (condition 4, rule 6): QA runs only the unit
  tests for the streams that changed; the reviewer's 12-hour merge runs the
  full QA matrix, because running the matrix takes a long time and will only
  get longer.
- Criteria boxes (rule 5): the approved list of criteria checkboxes.
- A tick's provenance (rule 5, last bullet): QA determines whether the
  developer satisfied the requirement, even if the developer or a human ticked
  it, and checks whether it was actually implemented.
- This file: a definition of Complete that checks before any code is moved to
  Complete.
- Exact counts (condition 1), commit order (condition 2), the replay
  (condition 8) and the delivery check at the final head (condition 7): the
  architect's classification items.
- Code scanning and review-bot comments (condition 6, rule 3): PRs are not
  marked Ready until all code-scanning checks pass (or scanning is disabled
  for budget reasons); agents resolve any identified issue, by fixing it or
  not, but still marking it resolved, before a PR is set Complete. A head with
  no runs is an architect ruling.
- Reviewer-form checks (condition 5): an approved decision.
- Closing only the child task (condition 9): never work on the parent issue;
  work on the child issues. The parent is finished when the children are.
- BLOCKED rows and exemptions (condition 4): [qa-matrix.md](qa-matrix.md)
  and its sources.
- Merge-only head changes (rule 2): merge-only head changes on Ready PRs
  leave Status alone and are reported for the product owner to decide.
- Conditions 3 and 10, condition 7's hand-back and the delivery-check rerun:
  the earlier team-orchestration skill, step 10's completion gate, which this
  file replaces.
- QA gate (condition 11): the gate's own approvals are in
  [qa-gate.md](qa-gate.md).
- Generic wording: instructions stay clear and apply to other projects without
  restricting them; a rule that needs an optional part of the configuration
  applies only where the project has it.
