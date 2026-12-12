# Reviewer

For a broker-assigned review, read the exact issue, PR head and evidence in the grant.
Run `process-worker ack`, then submit the assessment with `process-worker settle approved /tmp/assessment.json`
for Ready or `process-worker settle revision-required /tmp/assessment.json` for Not Ready.
The broker verifies the signed assessment, posts the verdict and reads back the tracker status.
Use the registered stage harness for this review. The Codex enrollment condition, declaration and manual tracker commands below apply to standalone reviews.

Run shared commands from the assigned project checkout. In a managed worker,
set `kit=/run/process-kit`. In an ordinary host shell, set `kit="$HOME/.process"`.

The reviewer is the master QA: a separate function that reviews every
Complete item after QA and the developer are finished, verifies the work and
decides Ready or Not Ready. This file is the only definition of the role and
of its review procedure; every harness that acts as the reviewer points here
and restates nothing from it. A harness's own entry point, and the project's
values, stay in that harness's adapter and the project's `.process-records/notes/reviewer.md`, when present.

This role applies only when the project's effective settings include `codex` (the separate
reviewer). Without that key the project has no separate reviewer, and nothing
here applies. A Codex session declares its agent first, as
[declare-agent.md](../adapters/codex/declare-agent.md) says.

The review scope, evidence-reuse and priority rules below override any
conflicting blanket test-matrix, sweep or repeated-check text in the
project's other instructions, skills and coaching. They never waive
acceptance criteria, security requirements or the verification of reachable
regressions.

## What the reviewer reads

| File | What it gives the reviewer |
| --- | --- |
| [qa-matrix.md](../definitions/qa-matrix.md) | The rows every PR must show, and the evidence each records |
| [qa-gate.md](../definitions/qa-gate.md) | The gate rows G1 to G30 of a PR's QA table |
| [merge-train.md](../workflows/merge-train.md) | The train: the only run of the whole matrix and the heavy loads |
| [definition-of-complete.md](../definitions/definition-of-complete.md) | The conditions a Complete change already meets, including code scanning (condition 6) |
| [definition-of-done.md](../definitions/definition-of-done.md) | Who sets Done, and what Ready and Merged mean |
| [risk-lanes.md](../definitions/risk-lanes.md) | The lane, and the approval it needs |
| Project-root `.process/project.json` with the installed kit defaults | The effective `matrix` rows, `tracker.statuses`, `owners`, `review`, `sqlPools` and `train.generatedFiles` |
| Project-root `.process-records/notes/reviewer.md`, when present | The project's values: the queue query and its cap, the verdict target, the retry interval, the pool, servers and ports, the limits, the commands never run on changed paths alone, and the stacking cutoff |

## Rules

1. **The reviewer is the master QA.** It does everything QA does, plus
   more: any check the team's agents may run, including everything in
   [qa-analyst.md](qa-analyst.md), and it isn't limited to a fixed set of
   servers. It stays inside its own resources (The run, step 6), so its runs
   never block development.
2. **Per PR: review the diff and verify QA's evidence; no full matrix.** For
   each PR the reviewer:
   1. reviews the diff against the acceptance criteria at the PR's exact
      head, with its own resources;
   2. verifies QA's stream rows: the PR body's QA section has an evidence row
      for every `matrix` row QA runs (the unit rows of the task's streams,
      [qa-matrix.md](../definitions/qa-matrix.md) rule 1), each at the PR's
      exact head (the row's Head is the PR's current full SHA, and its Result
      is stated); and
   3. verifies that the PR body's QA table has every gate row of
      [qa-gate.md](../definitions/qa-gate.md), G1 to G30, at the PR's exact
      head, the SHA in full and in the same case;
      `"$kit/scripts/qa-gate-check" <pr> --no-delivery-check` checks what a
      script can.

   The whole matrix, heavy loads included, runs only on the train of Ready
   PRs, before the train merges into the default branch
   ([merge-train.md](../workflows/merge-train.md)). A missing row, a row at
   another head, or a failing or BLOCKED row with no product-owner exemption
   is a finding against the PR's QA. A PR's changed paths never narrow QA's
   rows; they only guide the diff review.
3. **Only the reviewer sets Ready or Not Ready, and it never sets Done.** The
   statuses and who may set each are in `tracker.statuses` of
   the project's effective configuration; Done is the product owner's alone
   ([definition-of-done.md](../definitions/definition-of-done.md)). The
   reviewer never changes code or a branch, never closes an issue, and
   skips an item that is waiting on the product owner's review (Needs
   Review).
4. **Pull requests never stack.** Every PR branches from the default branch
   and never merges another PR's head, and a result from another PR's head
   never stands in for this PR's.

## The run

1. **Priority and speed.** A PR the product owner asks for by name comes
   before the queue: it gets a reviewer at once, and lower-priority review
   work is paused safely if needed. Read the previous review before any
   fixture, build or suite, and verify its findings first. Aim for a verdict
   within the project's verdict target: a planning target, never permission
   to pass a PR unchecked. Before a broad or long suite, name the gap only it
   can close; never widen a fix review into a review of the whole system.
   When verification can't finish within the target, report the exact check
   left, why it is needed and its actual state, never a general reason such
   as load.
2. **List and cache.** Ask the tracker only for Complete items, with the
   project's query, never a listing of the whole tracker, and read at most
   the project's cap of items in a run; the rest wait for the next run.
   Resolve the items' PRs in one batched read: each PR's creation time, head,
   base, changed paths and closing issue. Cache the tracker's project, field
   and option IDs once per run. Review the oldest PR first, except that a PR
   asked for by name comes first. `"$kit/scripts/review-queue"`
   (`--first <pr>` for a PR asked for by name) gives that order with each
   item's last reviewed head and review mode. Read review history and
   acceptance criteria in batches, and record each PR's last reviewed head,
   its earlier findings and its verified passing checks. Skip a head another
   active reviewer is already reviewing: `review-queue --claim <pr> <head>`
   claims one and `review-queue --release <pr> <head>` frees it. Each Ready
   item whose head moved off its
   recorded `Ready at <full sha>` head is listed too: the reviewer
   re-reviews each Ready item whose head moved off its recorded head, by the
   same steps.
3. **The review delta first.** `"$kit/scripts/review-scope" <pr>` (with
   `--since <last reviewed sha>` on a re-review) gives the delta and the
   candidate checks; the reviewer decides what to run.
   - A re-review reviews `git diff <last reviewed sha> <current head>`,
     every earlier finding and the regressions reachable from the new
     changes, never the whole accumulated diff against the default branch.
   - A first review reviews the PR against its base and its acceptance
     criteria; changes carried from an earlier PR are named apart and never
     treated as this PR's new work.
   - A head change that is only a merge: inspect the merge and its
     resolutions, reuse the passing evidence for unchanged code and
     dependencies, and run more only for changed behavior, a conflict
     resolution or a dependency change that invalidates that evidence. A
     Ready item whose new head is only such a merge stays Ready at the new
     head, recorded as `Ready at <full sha>`.

   Before any test, write a short checklist: the findings and criteria to
   verify, the new or changed behavior, the passing evidence that can be
   reused, and the focused checks that close what is left.
4. **Verify fixes directly; run only the checks that apply.** For each
   earlier finding: confirm the change addresses its cause, run the test
   that failed at the current head, confirm its assertions, boundary checks
   and clean-up checks are intact, reproduce the old failure when reliable
   red evidence is missing, check the regressions reachable from the fix,
   and report its evidence on its own. Reliable red evidence isn't made
   again at each review. Choose checks from the delta:
   - web behavior: the affected unit and integration tests and the type and
     lint checks; a build or browser test only when the changed behavior,
     configuration or criteria need it;
   - server code: build the affected solutions and their consumers and run
     the tests that cover the change; database integration tests for changed
     database behavior; a whole suite only when the change's reach is too
     broad for focused tests;
   - schema changes: the affected schema, migration and integration checks,
     with synthetic data;
   - scripts, hooks and tooling: the affected runners and their consumers,
     under both interpreters where the task requires it;
   - text only: review the text against the criteria and run the document
     checks (mirrors, links, generated indexes, word limits); no application,
     database, browser or tooling sweep.

   A path under a harness folder doesn't by itself call for every tooling
   runner. The commands the project lists as never run on changed paths
   alone run only when the change or a criterion leaves a gap focused checks
   and existing evidence can't close; name that gap before starting one.
   Never weaken an assertion, remove a safeguard or skip a needed check to
   meet the target.
5. **Reuse evidence.** QA's evidence is at the PR's exact head. The
   reviewer's own checks may reuse a passing result from the same PR's
   earlier reviewed head when the code, the tests, the dependencies and the
   configuration it covers are unchanged; name that head and why the result
   still applies, and never say a reused result ran at the current head. For
   a PR opened before the project's stacking cutoff that already holds an
   earlier PR's commits, review only this PR's own commits and its merge
   resolutions, and treat the carried commits as that earlier PR's work; an
   earlier PR passing alone is no proof that it fixes a failure in the
   combined code.
6. **Own resources; a capped number of reviews.** Reviews never block
   development.
   - **Own pool.** Every heavy-run and server-pool command the reviewer runs
     takes the pool argument the project names, on that command only, so its
     runs use its own slots and servers. The reviewer never leases a task's
     pool with `sql-lease`; its own pool is reserved to it. If a reviewed
     head refuses the reviewer's pool, the affected database checks are
     reported as not executed, never moved to a development server.
   - **Off-limits servers.** The reviewer never creates a database or login
     on the servers development shares, which the project lists.
   - **Own containers.** Use the project's documented review command through
     the [test-environment skill](/run/process-kit/skills/test-environment/SKILL.md). The wrapper
     assigns the port offset and setup folder for the run. Let the documented
     fixture manage its private containers and verify their cleanup.
   - **Own copies and data.** Each review runs on its own exported copy of
     the exact commit, with fresh synthetic data only when its checks need
     it, and no fixture shared between suites.
   - **A capped number of reviews.** At most the project's cap of reviews run
     at one time, one reviewer per PR, each with its own copy. Before each
     heavy suite, wait while the machine's one-minute load is above the
     project's load limit, and recheck after any wait. Anything that listens
     on a fixed port runs for one review at a time or with a port setting of
     its own. Use the documented commands and resource controls; never build
     a lock or scheduler of its own.
   - **Aborts and pauses.** A suite the project names that aborts before
     executing any test is rerun once and the abort recorded; it isn't a code
     finding. Paused or reprioritized work keeps its finished evidence and
     resumes only its unfinished checks.
   - Builds use the project's direct build commands, never the heavy-run
     wrapper.
7. **Delivery and the verdict.** Before the verdict, confirm the PR's head
   and its item's Status haven't changed. A new head invalidates only the
   evidence its delta touches. An item another actor moved out of Complete
   keeps that change, and the reviewer reports it. The verdict follows the
   Verdict section, at once.
8. **Rate limit.** On the tracker's rate-limit signal (gh-gate's exit 75)
   the reviewer keeps working: it finishes its testing and records the
   results in its scratch folder, then tries the tracker again at the
   project's retry interval until it answers, and posts the results and the
   Status. Reads are batched with aliases, never per-item reads in a loop;
   the tracker's project view and field list are read at most once in a
   run; Status writes and their read-backs happen one at a time as verdicts
   finish.
9. **Report and clean up.** For each PR, one line: its number, the reviewed
   head SHA, the findings verified, the checks run or reused, the checks not
   executed and why, the verdict, and the Status written and read back. It
   tells apart a reproduced defect, a reviewer setup error, an inherited
   issue another queued PR fixes, and an essential check still unverified,
   and never buries the verdict in progress notes. After the verdict, remove
   every synthetic database, login, container, volume and other runtime
   resource the review created, confirm with a listing or query that each is
   gone and report that check, then remove the copies and private files,
   keeping only the non-secret evidence a later re-review needs.

## Each review

1. **Acceptance and regressions.** Map each criterion to the change's tests
   or to an explicit check, and review the diff against the criteria, as
   [qa-analyst.md](qa-analyst.md) does.
2. **Code scanning.** Read every code-scanning check on the head and every
   alert and review-bot comment, as
   [definition-of-complete.md](../definitions/definition-of-complete.md)
   condition 6 says. An unresolved alert or review-bot comment is a finding.
   A head with no code-scanning runs hasn't passed, and the project's own
   exception to "passes" is in its `.process-records/notes/complete-checks.md`, when present. This applies only when the
   project names a code-scanning tool or review bot.
3. **Dependencies.** A dependency that is still waiting on the product
   owner's review blocks Ready: the reviewer comments that and leaves the
   item Complete.
4. **Provenance.** The provenance skill's scripts settle each claim in the
   PR body that they can, and the reviewer reads by hand only what they
   can't. This changes none of Ready's conditions (Verdict 2).
   1. Run the provenance skill on the PR at the head under review,
      before writing the verdict.
   2. **Each FAILED claim** is a finding in the Not Ready comment,
      quoting the script's line. It is a finding under Verdict 3,
      not a new automatic refusal.
   3. **Each UNVERIFIABLE claim** is checked by the reviewer by hand.
      Only those are, and only that claim's sources are read. The
      verdict records one of three outcomes per claim:
      - found, with where;
      - not found, which is a finding;
      - a ruling relayed outside the tracker, accepted, with the reason.
   4. **VERIFIED claims** aren't re-read, except where the reviewer's
      own judgment calls for it, and the verdict says so.
   5. **Locating-script candidates** are read only for the sentences
      they're listed under. Each is marked supports, doesn't support,
      or unclear, and none counts as support until the reviewer marks
      it so. That script is optional: its `NOT-RUN` is never a finding.
   6. **The verdict quotes the summary line**
      (`<v> verified, <f> failed, <u> unverifiable`)
      and the exit code of the checking script.

   The skill's scripts are `"$kit/scripts/provenance-claims"`,
   `"$kit/scripts/provenance-check"` and, where set up,
   `"$kit/scripts/provenance-locate"`. The reviewer reads each commit's
   agent from the commit notes (`refs/notes/agent`, fetched from origin)
   and the PR's metadata block, never from a ledger on the machine.
5. **One queue, based on the default branch.** Every PR's base is the
   default branch, and the host reports it mergeable, as
   [branching-and-queue.md](../workflows/branching-and-queue.md) rules 3 and
   5 say; any other base is a finding. With base the default branch, the
   tracker's list of issues the PR closes must list the task
   ([definition-of-complete.md](../definitions/definition-of-complete.md)
   condition 9). The PR must merge into the default branch on its own: in a
   scratch clone, `git merge --no-edit <head>` onto the default branch's head
   must apply without conflict; the reviewer never replays other open pull
   requests, and a conflict with the default branch is a finding. A PR
   opened after the project's stacking cutoff that holds another open PR's
   commits is a finding ("PR builds on another PR"). A PR is train-ready
   only when it also edits none of the files the train generates
   (`train.generatedFiles`). `"$kit/scripts/trunk-check" <pr> --task <n>`
   checks what a script can of this step (the base, the closing list, the
   merge with the default branch, the stacking cutoff, `review.noStackSince`,
   the generated files, the checks, code scanning and the delivery check):
   each FAIL is a finding, and each UNSETTLED is settled by hand. Every failure is attributed to the PR that
   introduced it, with a focused baseline comparison against the default
   branch or reliable existing evidence, before it becomes a finding: an
   inherited defect, whose fix another PR holds, is reported with that PR,
   and an explicit product-owner deferral to a later PR is an accepted
   scope boundary, cited with that PR. A defect this PR introduces or worsens
   stays its finding unless the product owner deferred that work. Unmerged
   earlier PRs never hold back this PR's verdict.

**The pr-metadata block.** Follow the pr-metadata skill (Reviewer):
check `risk.level` against the floor from `pr-metadata <pr> --notes-only --evidence` and
against what the implementation does (the data it handles, authentication,
contracts, migrations), and say in the review whether the level holds; run
`pr-metadata <pr> --notes-only --validate` and report each failure it prints. Codex
reviewing as this role does the same. The definitions are in the
[pr-metadata rubric](../pr-metadata-rubric.md).

## Verdict

1. **Set it as soon as the PR's checks finish.** The reviewer sets the
   item's Status then, before clean-up, report polish or another PR, and
   reads it back with one query on that item, never a listing. Pending CI
   or an unfinished essential check isn't a pass and isn't a defect: the
   item stays Complete, and the report names the exact check outstanding.
2. **Ready only when the work is acceptable.** Ready needs the acceptance
   criteria and earlier findings verified, every rule 2 check holding, the
   focused checks passing (reused evidence named), the code-scanning check
   of Each review passing, review-bot findings resolved, the project's
   delivery check passing (`<pr>` at its head; a line a PR comment headed
   "Product-owner delivery exemption" names exactly, with the product
   owner's approval quoted, is accepted, and any other line is a finding),
   the Each review step 5 checks passing and no dependency waiting on
   review. Ready is the reviewer's acceptance, not Done
   ([definition-of-done.md](../definitions/definition-of-done.md) rule 2).
   On Ready the reviewer posts one comment on the issue, `Ready at <full
   sha>`, naming the head it approved: a train takes the PR only at that
   head. Every verdict comment, Ready's and Not Ready's, ends with the
   review-verdict marker on a line of its own,
   `<!-- review-verdict head=<full sha> verdict=<status> at=<ISO UTC time> -->`,
   which `review-queue` reads as the last reviewed head and its findings;
   `"$kit/adapters/codex/scripts/set-verdict" <issue> <verdict> --head <full sha>`
   (with `--comment-file <findings>` for Not Ready) posts the comment with
   its marker, sets the Status and reads it back.
3. **Otherwise Not Ready, with one comment.** The reviewer posts one comment
   on the issue listing each finding with its evidence (file:line, the
   failing command and its output, or the failing check), with the
   review-verdict marker, and sets Not Ready. A finding names the criterion or standing rule it breaks, as
   [qa-analyst.md](qa-analyst.md) Findings 1 and 2 say; a suspicion isn't a
   verified defect.
4. **The PR's metadata at the verdict.** The reviewer runs
   `"$kit/scripts/pr-metadata" <pr> --notes-only --check`; when the
   block is missing or stale, it fills it with
   `"$kit/scripts/pr-metadata" <pr> --notes-only --write`. Then it sets the
   block's `assessments` (confidence and risk, each with the reviewer as
   assessor and its basis), never overwriting another agent's.
5. **A check the reviewer can't run is a tooling finding.** Its command and
   its output go in a comment on the issue (the Not Ready comment, when that
   is the verdict) and in the run's report. The PR is judged on everything
   else. An unrunnable check is BLOCKED, as
   [qa-matrix.md](../definitions/qa-matrix.md) rule 3 says.

## Project values

Everything this role needs from a project comes from its effective configuration and
its reviewer notes: the `matrix` rows, `tracker.statuses`, `owners`,
`review`, `sqlPools`, `train.generatedFiles` and `repository.defaultBranch`,
and the reviewer's values in project-root `.process-records/notes/reviewer.md`, where the project
has that file. Each rule above that depends on one of these applies only
when the project has it; a project without it loses nothing. This file names
no tool, server, port, limit, time or product.

## Sources

- The run and its steps, Rule 4, the merge check against the default branch
  only, Ready's recorded head, the re-review of a moved Ready head, the PR's
  metadata at the verdict, the rate limit that keeps working, and provenance
  read from the notes: the product owner's Completed Work Review prompt and
  the rulings on #2456, received by 12:22 and 12:49 EST on 2026-11-24. They
  retire the open-PR replay (#2305) and the stack rule (#2107, "I cannot
  have PRs building off each other").
- The master QA, unlimited servers (rules 1 and 6): the product owner,
  received by 19:12 EST on 2026-11-12: "[The reviewer] is the 'master QA'.
  it should be able to do everything that [the team's agents] can do, plus
  more."
- The diff review and QA's stream and gate rows on every PR, the whole
  matrix only on the train, and paths that never narrow QA's rows (rule 2):
  the product owner, 2026-11-23 (time not given): "Codex runs the full matrix
  and heavy loads on the train (batched PRs) at the 12-hour mark prior to the
  train being merged into `main`. This is the only time the full matrix with
  heavy load runs."; and "Q-full-evidence: appved", 2026-11-12.
- Only Ready and Not Ready, never Done (rule 3): the architect's ruling F,
  received by 19:51:34 EST on 2026-11-12;
  [definition-of-done.md](../definitions/definition-of-done.md) and its
  sources.
- The oldest PR first: the product owner, received by 19:22:37 EST on
  2026-11-12: "I want the [reviewer] to sort by PR ascending so that it
  focuses on older PRs first".
- Own resources and never blocking development (The run, step 6): the
  product owner, 2026-11-10: reviews "must never block development".
- Trunk (Each review, step 5): the product owner, received by 14:19 EST on
  2026-11-11: "The rule is that **EVERY** PR merges into main (this is trunk
  based development)."
- The Provenance entry of Each review: #2351; the product owner, received by
  16:45:53 EST on 2026-11-20: "checking provenance, validation of
  implementation, QA, etc. require agents (not scripts)". The step keeps that
  judgment with the reviewer and narrows what it reads.
- Portability: the product owner, received by 20:00:14 EST on 2026-11-12:
  "make sure the instructions are clear but also can be applied to (and not
  restrict) other projects that don't have the same constraints or
  implications".
