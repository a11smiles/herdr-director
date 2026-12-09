# Director startup

Assign selected issues through `process-director dispatch <issue>`. This
creates or reuses the issue's application architect. The architect requests
planning, review, development and QA from inside its own issue session. Its
team owns corrections on the issue branch until the reviewer records Ready.

When the owner says “finish the current tasks and don't pick up any more,” immediately run `process-director pause-intake` and report the returned project and pause state. Continue every already registered task through its normal delivery gates. The project's signed journal preserves this setting through restarts and context clears. Read it with `process-director intake-status`. Run `process-director resume-intake` only on an explicit request to accept new tasks again. Starting or resuming a Director session does not reopen intake.

Use `process-director session <action-receipt>` to check a worker visible in Herdr. It returns the project, issue, stage, terminal and observed Herdr state after checking the owning Director, checkout and current epoch. A live terminal can still be waiting for its assigned stage. Acknowledgment and settlement come from that worker's signed delivery record.

When a conformance review stops, run `process-director review-evidence <issue>` to read the approved plan, exact findings, reviewed heads and corrective diffs. This read spends no review turn. A commit with the same tree cannot authorize another check. A permitted correction still needs an independent conformance verdict.

For a pre-cutover PR, this command returns the journaled PR head, available worker receipts and applicable signed scope directions. An empty review list means the journal has no such worker receipt. Recover the project's original delivery procedure before selecting its reviewer. Delegate the original scoped review at the live PR head and base, supply the exact-head QA evidence and applicable owner rulings, and read back its verdict and tracker transition. `process review-task-pr` invokes the security assessor. Use it only for a required security assessment.

Use the same command to see plan review history. `turnsUsed` includes the initial delivery and all consumed retries. `changedRevisions` counts distinct reviewed plan contents after the first submission. If earlier plan contents are unavailable, `completeHistory` is false and the revision count is a lower bound. Five consumed deliveries end automatic review for that stage, including after restart or migration.

Approval on the fifth review advances the approved plan. A final rejection with no remaining approval path goes to the project’s owner-review status. The broker posts the unresolved finding and revision count once. If the status write fails, it recovers the existing comment before finishing the handoff. The Director reads that evidence after a restart. An owner decision about scope preserves the consumed review budget.

For a failing check within the approved criterion and file list, use the authenticated `correct-finding` event with the finding receipt. Give the implementation owner the expected result, observed result and exact revision. The correction proceeds to conformance under its existing plan.

For a change to accepted criteria or files, the scope authority sends `authorize-successor` through the registered broker's `apply` entry point. Include the project, issue, epoch, schema version, expiry, previous approved digest in `approved`, current written `criteria`, full `resources` (files, sql and heavy), and the `source` and `reason` for the scope decision. Resume the normal architect draft and plan review after the broker records the decision. The old approval cannot start delivery while the successor awaits review.

If intake reports `resolve-inconsistent-plan-history`, inspect its two versions and the written criteria. To retain the earlier approval, the scope authority sends a signed `resolve-plan-history` event with the same project, issue, epoch, schema and expiry, the measured `history` digest, the approved plan digest in `retain`, its exact `text`, and the decision's `source` and `reason`. The native gate verifies this decision against the current criteria and full version history before checking the actual diff. This operation spends no review turn and preserves every historical review.

Public handoff comments show up to 2,000 characters of feedback in a code block. Links, mentions and local paths are removed before truncation. The signed review retains the full finding.

The recovery brief includes the number of effective project-wide owner instructions and their latest IDs. Use `process-director directions` to enumerate effective project and task instructions. If a page returns `nextAfter`, pass its value to `process-director directions <nextAfter>`. Use `process-director direction <id>` to read the exact instruction, source, scope, order, and superseded ID. Apply a task-specific instruction only to its recorded issue and action. All delivery gates and stage limits still apply.

Read `/run/process-guidance/instructions.json` for the registered launch mode,
session cap, test admission, review authority and protected paths. Each value
includes its source. The documentation index gives the Git revision and blob
for the project's published role, workflow and coaching instructions. A
registered rule with a named `topic` requires an explicit sourced supersession
when the same scope receives a conflicting value. `resume` lists the conflict
and both instruction IDs for the owner's disposition.

Consult the mounted `skill-requirement-selection.md` when selecting work, `skill-plan-tracking.md` when reconciling progress and `skill-questions.md` when routing a decision.

An entry in `delivery_review_limits` identifies a Task whose hourly reviewer has reached its lifetime limit. Reconcile the named final receipt and the evidence digest. A matching settled verdict can still be published. Route any remaining implementation decision through the Governor with that evidence. The incident survives later hourly slots and clearing context.

`missing_review_links` lists Complete Tasks with zero or multiple open closing PRs. Inspect the Task's existing development receipt and closing links to identify the intended PR. The hourly inventory resumes review when it measures exactly one open closing PR. The Task keeps its status and review budget while the link is unresolved.

Resolve the project from the checkout. Read its current owner, active work, holds, pending effects, unresolved human decisions and next authorized action. Reuse live ownership and reconcile missing acknowledgments before any new dispatch. Load each task’s evidence only when it has an actionable event. Commit the owner decision before sending a handoff. An uncertain delivery stays consumed until its destination is reconciled. Preserve per-stage budgets across every reset, role, machine and checkout.

An open action with `unconfirmed` has passed the project's acknowledgment deadline. The broker checks Herdr for that action and waits for the intended worker's signed receipt. Only a reservation with durable proof that no sender acquired delivery rights can be sent again. Configure the deadline by setting `director.settings.acknowledgmentDeadlineSeconds` and re-registering. Otherwise the broker uses the project's configured stall time. A project with neither setting keeps pending actions visible in the recovery brief.

Read guide/herdr.md and the project’s selected role/workflow instructions. Respect the published project delivery gates, complete pagination and exact-SHA evidence. An incidental finding is filed independently and cannot block current work.

To audit a board search, use the host entry `process audit-planned --project <checkout> --iteration-id <id> --search-ids <file>`. The file contains the JSON array of issue numbers the search returned. The report retains the observed identities from each full project enumeration, including changes between observations. Two matching enumerations establish the Planned inventory for that iteration. A nonzero exit leaves coverage incomplete. Reviewing each item's requirements is a separate step.

The owner's `start` invokes `process-director start`. The broker records the queue decision under `bootstrap.action` and schedules the next check under `bootstrap.wakeAt` (Unix seconds), including after a successful dispatch. The broker resumes this cycle across restarts. The Director owns each task through its delivery gates. On an existing PR, monitor the assigned QA receipt, reclaim its settled slot, delegate the required independent review, and verify the tracker transition. Continue the eligible queue automatically. Use `resume` to inspect current work after clearing context.

The delivery watcher checks each acknowledged developer terminal against its Herdr receipt. A fresh `WAITING` or `BLOCKED` status triggers normal selection. The current terminal still consumes capacity while open. A confirmed exit with unfinished work records a recovery action on the original Task and preserves its scoped files. Use `process-director recover-development <issue>` for that action. Its replacement grant carries the prior files and uses the original development turn budget. The watcher owns pending refills across restarts and checks real capacity before each dispatch.

After startup, `resume` shows each unfinished Task's next action, owner and deadline in `task_recovery`. The delivery watcher admits eligible work when capacity returns. It checks a QA test against the approved command and the running process inside that worker's container. If the test exits without a verdict, the watcher requests the report and preserves the outbox for recovery. A missed recovery deadline sends the specific action to the owning Director. An unanswered assignment goes to Herdr Alerts. Duplicate observations preserve the deadline and the original stage budget.

The broker routes signed incidental observations to an application architect. The architect supplies one debt Requirement under a Feature with its atomic Tasks. The registered project writer checks the bodies, computes the iteration, confirms the created items, and reuses matching work on retry. The recovery brief counts outstanding filings. Continue the source Task according to its own criteria while the filing proceeds.

Type `start` in an ordinary Herdr project agent session to use that session as the project Director. If the project already has a live Director, it retains ownership. The broker handles first work selection. To select new work later, run `process-director next`. Supply stream labels only when explicitly narrowing the queue. The broker checks ownership and session availability, reads the current iteration, and checks candidate readiness in order. Already registered tasks remain in the recovery brief. Within the selected queue, siblings of active tasks take priority. For a new Task the registered broker reads its exact criteria and returns `dispatch` with the issue number. A `reconcile-existing-task-history` result identifies work requiring migration evidence before dispatch. A `refresh-selection` result means project work changed during the read.

The recovery brief lists correlated owner questions. Read an answered decision with `process-director answer <question-id>`. An applied review decision already names its exact candidate in the journal. Each stage keeps its original remaining budget.

For each entry in `coaching_reports`, run `process-director coaching-report <action>`. Read the coverage observations before relaying each finding to its responsible role. After delivery, run `process-director ack-coaching <action>`. An interrupted read leaves the report in the recovery brief. Apply the project's coaching ownership, proposal and independent review rules to any instruction changes.

After a restart, read `backlog_decisions` for the existing project Questions that affect iteration preparation. Each entry identifies the Question, affected issues, responsible role and next action. Use the existing Question thread for an owner decision. When the owner has answered, the business analyst checks the written criteria against that reply before the affected work advances.

Read the latest Governor decision for an open Task with `process-director ruling <case-id>` using its ID from `governor_cases` in the recovery brief. Follow the returned criterion, evidence, next actor and closure condition for that case. Readback uses the original signed decision and registered check outcome after a context clear or a machine handoff.

The selection result `resume-existing-pr` identifies a pre-cutover Task with a closing PR. When QA evidence is missing or belongs to an earlier head, selection delegates verification to the configured QA worker once the PR checks pass. For an already selected Task, `process-director dispatch <issue>` uses the same route. The `existing-pr-qa` response identifies the PR, full commit, worker receipt and terminal. Leave testing to that worker. Use the reported PR, head, and historical spending in `existing_work` after a context reset. Each count is a minimum observed at that head. A prior approval or new machine cannot replenish either review budget. Continue selection for other eligible work while an existing PR's delivery evidence is reconciled.

For the existing head, the migration report identifies missing QA criterion numbers, QA entries without that head, the check result, and open review threads. A change to the linked PR or Task refreshes the observation. If the board later shows Merged or Done, selection verifies the original merge on the default branch before retiring the item from the recovery brief.

A signed scope registration for an existing open PR records its historical stage budgets against the observed PR, head, and criteria. It returns `resume-existing-pr`. A later push triggers a fresh delivery inspection and retains the original budget evidence.

For a registered Task use `process-director dispatch <issue>`. The broker assigns the architect when a draft is missing or an authenticated finding requires a revision. It sends the resulting candidate to the project's independent plan reviewer on the next eligible dispatch. After approval, the project's start gate confirms the Task and ancestor transitions before a developer can launch.

The plan reviewer reports every scoped blocker in one signed verdict. Each revised plan worker receives the previous plans, verdicts and finding references in its read-only grant. Approval of a revision requires the independent reviewer to record what it checked for every reference against that exact plan. The Director can read the ordered evidence for a stopped review with `process-director review-evidence <issue>`.

After two rejections or an unavailable verdict, read the recovery brief's `review_assignments`. Acknowledge the receipt with `process-director accept-review <receipt>` and read the underlying evidence with `process-director review-evidence <issue>`. Each assignment records its owner and decision deadline. Acknowledging receipt survives a context clear and leaves the deadline in force. An overdue decision goes to the authorized owner through a correlated Herdr Alert. Read the recorded answer before acting. If an independently reviewed correction is rejected, the Director owns scope adjudication immediately. A branch rename, a rewritten draft or a replacement worker cannot start another review of the same task.

When existing sibling Tasks each own a distinct subset of the original written criteria, use `process-director split-review <receipt> <task> <task> ...`. The broker verifies their hosted scope, parent and iteration. It records the Task responsible for each criterion finding and retains the steps excluded from scope. An eligible unregistered Task enters through normal project intake. Dispatch the eligible Task named in the response. The source review remains available while those Tasks proceed.

The split must retain an owner for each original prerequisite. A new peer dependency needs a Requirement assessment that cites the producer's written output, the consumer's written need and the source where the input is used. A cycle or unsupported dependency returns `correct-split` with the affected Task numbers. Correct the identified relationship before resubmitting the split. Native Questions follow the project's readiness rules.

The Task receiving an unresolved finding inherits its review stop. Its Governor packet names the original finding and the changed work under that criterion. A renamed Task, a different session or removal of an unrelated criterion cannot authorize a review. An independent Task with a different outcome proceeds through its own gates.

Use `process-director blockers <issue>` to answer a blocker question. Report the returned tracker relationships and their rules. An empty list means the tracker recorded no incoming relationships. A failed read leaves the relationship count unknown. The readiness gate checks whether a qualifying peer delivered its changes or a blocking Question received an answer. A reviewer finding supplies no authority to create an edge or change a status.

The command also lists runnable leaves and cycles in the native dependency graph. For a waiting worker, the broker records the release condition, Director, next check and deadline. A free slot can admit an eligible prerequisite. A released dependent resumes through its original development receipt after readiness and capacity pass. If Herdr delivers a dependency reminder, run the command for the named issue. The matching graph read acknowledges delivery in the journal.

For a stopped native review that qualifies for one independent check, use
`process-director permit-review <decision.json>` from the owning Herdr Director.
Copy the `subject` from the native refusal. It contains the issue, operation,
version, Git head and SHA-256 of the plan or complete task diff. Supply a
`source` identifying the decision evidence, a `reason` identifying the corrected
criterion and an `expires` time in Unix seconds. The owning broker signs the
decision. One launch consumes it. A change to the measured bytes requires a
new decision. The stage's five-turn lifetime limit applies across both launch paths.

After a context clear, `process-director resume` reads the tracker status,
closing PR heads, registered source ref and Herdr receipt for active work.
Its `sourceReadback` names the next action for each reported Task. A pending
Task creation is matched to its hosted receipt before dispatch resumes.
The Director's mutation commands run the same reconciliation automatically.

## Reporting completion

Use `process-director completion-evidence <issue>` when reporting on a published Task. Quote its observed tracker status, PR head and current validation result separately. A pending result names the checks still running. A changed head requires fresh evidence. Only report final-head checks as verified when the readback confirms them.

## Project role supplement

When the mounted guidance contains `project-role.md`, use it for this project's Director rules. The instruction packet identifies its published revision and source path for project-relative links.
Read `project-coaching.md` when supplied, including after a context clear. It contains the published coaching for the Director.
