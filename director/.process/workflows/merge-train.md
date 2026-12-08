# Merge train

Run the shared commands from the train checkout. Set `kit=/run/process-kit`
in a managed worker or `kit="$HOME/.process"` on the host.

This file is the only definition of the merge train: how the separate
reviewer harness (Codex) builds a train of Ready pull requests on a branch cut
from the default branch, runs the whole QA matrix on it, and merges it into
the default branch. It has two parts: the **Build**, which adds each newly
Ready pull request to the next train so a conflict shows early and runs no
test, and the **Promotion**, which starts from the train the Build keeps,
runs every matrix row once on it and merges it. Each part's entry point in
`adapters/` names which part it follows; when each part starts is outside the
kit and outside this file.

This applies only to a project whose `project.json` has `codex` and `train`.
A project without them never uses this file, and nothing else in the kit
depends on it.

Every project value comes from `project.json` or the project's train file in
`project/`, never from this file: the rows (`matrix`), the default branch
(`repository.defaultBranch`), the statuses and their setters
(`tracker.statuses`), the train keys (`train.branchPrefix`,
`train.readyStatus`, `train.mergedStatus`, `train.mergeMethod`,
`train.generatedFiles`), the Bug label (`baselineCompare.bugLabel`) and the
labels (`labels`); and, in the project's train file, the promotion times and
the train names they give, the window in which a train under test is not
pushed, the tracker's IDs, the build commands, the regeneration command of
each generated file, the reviewer's pool setting, the temporary-container
exception, the load limit, the retry interval, the delivery check and the
issue-creation script. This file names none of them.

## Rules for both parts

1. **What the train never does.** The train run changes no code and fixes
   nothing. Never revert: a failing row or a broken build is reported, never
   repaired, retried until it passes, filtered or skipped. It never pushes to
   the default branch: the default branch changes only through the merge of a
   green train pull request
   ([branching-and-queue.md](branching-and-queue.md) rule 6). It never
   changes a pull request's branch, never sets Ready or Done, and never
   closes an issue. Its only status writes are Not Ready on a dropped pull
   request's issue and `train.mergedStatus` on each promoted one. It
   force-pushes only the train branch, and only when it rebuilds it. It never
   prints or files a password, token or other secret a row's output holds.
2. **Pull requests never build on each other.** A pull request joins the
   train at its own head, merged onto the default branch's head; a pull
   request whose head holds another open pull request's commits is reviewed
   by the reviewer, never taken apart here.
3. **The train pull request.** It is a draft pull request from the train
   branch to the default branch, titled as the project's train file says. It
   is exempt from the task-PR title, the one closing keyword and the
   project's change-opening tool
   ([branching-and-queue.md](branching-and-queue.md) rule 7). The train pull
   request's description is the record: `"$kit/scripts/train-record"`
   reads and writes its record block (included pull requests with their
   heads and any delivery exemption, dropped ones with their reasons, each
   run's build or matrix result, the matrix rows and each generated-text
   resolution). Nothing is committed to the train branch as a record, and no
   comment is posted anywhere else but on a dropped pull request's issue and
   the Bugs of a baseline failure.
4. **A train under test is not pushed.** A train whose draft pull request the
   Promotion has marked ready is never pushed by the Build within the window
   the project's train file gives.
5. **Provenance from the shared notes.** The run reads each commit's agent
   from the commit notes (`refs/notes/agent`, fetched from origin) and the
   pull requests' metadata blocks, never from anything on the machine; the
   Build's step 6 says how the run records and shares its own.
6. **Reads are batched.** Tracker reads are one GraphQL query each, with
   aliases for several items, never a per-item read in a loop and never a
   listing of the whole tracker.
7. **A rate limit keeps the run going.** On the tracker's rate-limit signal
   (gh-gate's exit 75), the run finishes its git work and its testing and
   records the results in its scratch folder. Keep the same job slot and
   operation receipt. When the gate supplies a reset time, wait for its release
   before retrying the pending tracker operation. Post the recorded results once.
8. **Its own scratch clone.** Each run works in a fresh clone of its own,
   which nothing else uses, and removes it when it ends.
9. **An empty train.** When the train includes no pull request after any
   assembly or rebuild (none was Ready, or every one was left out or
   dropped), its head can equal the default branch's, so the run opens no
   train pull request, runs no build, matrix, security review or promotion,
   and merges nothing. It reports the empty train with each left-out or
   dropped pull request and its reason, then cleans up (Promotion step 7).
   An existing draft train pull request is left open and unchanged, with its
   branch, for the next run's rebuild.

## Build

1. **List the Ready pull requests.** The run lists, with one batched GraphQL
   query, the tracker items whose Status is `train.readyStatus` and their open, non-draft
   pull requests: number, head SHA, base, createdAt and closing issue, and the
   reviewer's latest `Ready at <sha>` comment on that issue. Keep the pull
   requests whose base is the default branch and whose head is the recorded
   `Ready at <sha>` head, ordered by createdAt, oldest first. A pull request
   whose head moved off that head is left out with no status change; the
   reviewer reviews it again.
2. **Delivery exemptions.** Run the project's delivery-exemption check, which
   sets Not Ready itself, over the listed pull requests before any joins (the
   project's train file names it; its procedure is the project's
   delivery-exemption file's). A dropped pull request gets one comment on its
   issue and its item is set Not Ready by the check. The record entry for a
   pull request with a verified exemption names the comment as
   `delivery exemption verified: <comment link>`. On exit 0 or 2, rebuild the
   train from the default branch's head with exactly the `include:` pull
   requests whose heads still match their verified SHAs, in order by steps
   3 and 4. On exit 3, stop
   the train step and report the error. An exemption never covers a build or
   test failure.
3. **Load the train.** In the run's clone, fetch the default branch and the
   train branch named for the next promotion, as the project's train file
   says. Start the new train head at the default branch's current head for
   every rebuild from step 2. A new train has no record (`train-record read`
   exits 2 and prints no base), so it skips the replay.
   When the train has a record, replay what it holds before any merge: run
   `"$kit/scripts/merge-replay" --base <recorded-base> --main <main-head> <included>...`
   where `<recorded-base>` is the base commit the train's record holds
   (`train-record read` prints it), `<main-head>` is the default branch's
   current head, and `<included>...` are the numbers of the pull requests the
   record lists as included that are merged. The base is the record's, never
   the default branch's current head: with that as the base every merge is
   already in it and nothing could apply. An unmerged pull request is not an
   input, because an input with no merge commit on the default branch makes
   the replay refuse (exit 2), naming it, and print nothing else. The replay
   applies only merges that landed on the default branch after the base, once
   and in merge order. Its result is the `landed:` line, which is recorded
   apart and is never the Included PRs: the new train starts at the default
   branch's current head, so what landed since the record is already in its
   history. Every input it does not apply is listed as skipped with the
   reason it prints: `already in base` (an earlier train already put it in
   the default branch, so merging it again says `Already up to date.`),
   `contained in #<n>`, `main into train`, `not a PR merge` or `duplicate`.
4. **Add the pull requests from `include:`, in order.** Each entry from
   step 2 is `#<pr>@<verified SHA>`. Check the pull request's current head
   against that SHA. If the head still matches, merge the listed SHA with
   `git merge --no-edit <verified SHA>`. Leave out a pull request whose
   head moved, with no status change. The reviewer reviews it again.
   The record lists each pull request whose head merge changed the train. A merge that
   changes nothing (git says `Already up to date.`, because the head is
   already an ancestor of the train) is listed as skipped `already in base`,
   never as included.
   - A clean merge joins the train; its record entry holds the pull request,
     its head and its issue.
   - A conflict only in generated or combined text is resolved and kept: a
     file in `train.generatedFiles` is regenerated with the command the
     project's train file gives, and change-history rows of a decision record
     keep both sides. The record entry says exactly what was done.
   - Any other conflict: abort the merge, leave the pull request out, post
     one comment on its issue, "Conflicts with <train> in <files> against PR
     #<n>. Merge the default branch into your branch after PR #<n>'s
     promotion.", and the run sets its item Not Ready.

   After every assembly or rebuild of the train, whether or not a merge
   conflicted, regenerate each file in `train.generatedFiles` with the
   command the project's train file gives, and commit the result on the
   train when it changed, before the train head is recorded and before any
   check runs: a task pull request never edits those files, so a clean merge
   can leave them stale. When the train includes no pull request, the run
   ends as rule 9 says.
5. **Check with the build commands only.** The project's build commands run
   at the train head, with no tests. When a build breaks, the run bisects the
   pull requests added in this run by rebuilding without them, finds the
   culprit, comments on its issue with the error, sets its item Not Ready and
   drops it.
6. **Push and record.** After each commit the run makes on the train, run
   `agent-note record`. Push the train branch with a plain push, or with
   force-with-lease only after a rebuild, and push the notes with
   `agent-note push-notes origin`. On a train's first run, open a draft pull
   request from the train branch to the default branch, titled as the
   project's train file says. Then write the record with
   `train-record write`, run `pr-metadata --train <pr> --notes-only --write`
   and the [train-provenance.md](train-provenance.md) check, after each
   update of the train pull request and before its merge.
7. **Report.** One block: the train head, the pull requests added in this
   run, the pull requests dropped with their reasons, and the build result.
   Pass `--report <run scratch folder>/exemptions.md` in step 2 and paste the
   file's contents unchanged into the run's report.

## Promotion

1. **List.** As the Build's step 1, and also leave out a pull request whose
   closing issue isn't at `train.readyStatus`. Delivery exemptions are
   verified as the Build's step 2 says. On exit 0 or 2, rebuild the train from
   the default branch's head with exactly the `include:` pull requests. On
   exit 3, stop the train step and report the error.
2. **The train.** Use the Build's steps 3 and 4 to check that each included
   pull request's current head still matches its `include:` SHA. In order,
   merge the listed SHAs that still match and leave out pull requests whose
   heads moved. Record the train head's full commit SHA.
   Every row and every Bug below names that SHA.
3. **Every row, once.** This is the only run of the whole matrix and of the
   heavy loads, and it happens before the train merges into the default
   branch; per pull request, the reviewer runs none of it. Run every row of
   `project.json`'s `matrix`, in its order, by the rules of
   [qa-matrix.md](../definitions/qa-matrix.md), at the train head, with no
   row filtered, sampled, carried over from another head or left out; an
   exempt row still runs and keeps its own result.
   Run every row through
   `"$kit/scripts/row-runner" run --record <record>` from the
   checkout's root. It starts rows that share no resource at the same time and
   rows that share one in the matrix's order, never more heavy rows at once
   than `codex.heavyRows`. `<checkout>` is the absolute path of the run's
   checkout, so the script is found from a row's own folder too. `<record>` is
   an absolute path to one `.jsonl` file in the run's own scratch folder for
   this train head; each rebuilt train starts a new one. `row-runner` runs
   each row's command from the row's folder through
   `"$kit/scripts/row-timing" run --record <record> --row <id> -- <command>`
   (with `--output` naming the row's own log before `--row`), which runs the
   command as given and exits with its exit code: a heavy row's command inside
   the heavy-run wrapper, and a SQL row's inside the project's test
   environment under the outer wrapper, which holds one heavy slot for the row's whole life (`../scripts/row-runner.py:238–242`, `../scripts/heavy-lock.py:1031–1041`). Ordinary SQL rows and the paired companion
   run in the fixture clone with its environment (`../scripts/qa-matrix.py:658–671` and `../scripts/row-runner.py:199–223`).
   Split builds and `--in-place` workers keep their checkout (`../scripts/suite-split.py:280–291`).
   `row-timing` records each row's start, end and wall time, and
   `row-runner` writes every row's Evidence fields to `results.json` beside
   the record, and each row once.
   A row `codex.splitRows` names is split: `row-runner` runs it through
   `"$kit/scripts/suite-split" run`, which runs its build first
   and then its workers at the same time, as processes inside that one row,
   as many as `codex.heavyRows` allows, each on its own heavy slot and a SQL
   row's each on its own task pool. The row keeps its one `id`, its one
   record line and its one result.
   The split's evidence is one pinned commit: on one train head that holds
   the split, record its full SHA, then (1) run
   `"$kit/scripts/row-runner" run --whole --record <record A>`,
   which runs every split row unsplit and keeps what each one ran; (2) run
   `"$kit/scripts/row-runner" run --record <record B>` on the
   same checkout and head, `<record B>` in another scratch folder; (3) for
   each split row, run
   `"$kit/scripts/suite-split" check --row <id> --before <manifest> --worker <manifest>...`
   with the first run's manifest of that row and the second run's worker
   manifests, both under the checkout's `.row-manifests/<scratch folder name>`.
   It prints that every test ran exactly once across the workers, or each
   test that didn't. Post the SHA, both timing tables, both `run wall` lines,
   both folders' manifest lists and each `check` output with the run's final
   message.
   Every row that isn't a SQL row (one of `matrixFixture.rows`) runs with the
   reviewer's pool and a port offset of the reviewer's, never a variable
   typed on the command: a heavy row through the pool and port-offset
   arguments the project's heavy-run wrapper takes, and any other row with
   them set in its environment by `row-runner`; the project's reviewer file
   gives the pool. A SQL row instead leases one of the project's task
   pools (`sqlPools`) for its whole run, through the project's test
   environment, which never takes a pool a session holds. The
   temporary-container exception the project's train file gives is the only
   other place a row creates a database. Before each heavy row, wait while
   the machine's one-minute load is above the load limit the project's train
   file gives, where it gives one. A row that can't run, or needs a pool it
   can't get this way, is BLOCKED with its reason.
4. **Baseline failures.** To preview the bisection for measured NEW or TRAIN-ONLY
   rows, run `~/.process/scripts/train-bisect --record <record.json> --rows <id,...> --dry-run`.
   The first line gives the maximum remaining prefix runs for this train head and
   estimated minutes using measured row wall time. Supply `--evidence <evidence.md>`
   for an offline preview when the train record lacks its row timings. With an
   active promotion the command can read its archived evidence. Dry-run exits
   after the estimate. Scheduled promotion records the same estimate before probing.
   For each failing row, rerun it with the project's
   qa-matrix command (`baselineCompare.qaMatrix`) in its
   `--ref <train head> --rows <id>` form, then run
   `"$kit/scripts/baseline-compare" --evidence <folder>` on that evidence
   folder. A row that fails on the train counts as passing for the
   promotion only when it also fails on the default branch's head in the
   same environment, the train's failing tests are a subset of the default
   branch's by name, and each of those tests is tracked by an open Bug; its
   line in the record is
   "baseline (fails on <default branch> <sha>): <tests> — #<issue>". For a
   failing test on the default branch that no open Bug tracks, the run
   creates one Bug with the project's issue-creation script: issue type Bug
   and the `baselineCompare.bugLabel` label; the failing row, its command,
   the failing test names, the default branch's SHA, an output excerpt and
   the commit that introduced it when `git log -S` or a bisect finds it; and
   Task children, each an hour or less with testable acceptance criteria
   that start with a failing test, on one branch each. The Bug and each Task
   carry the stream label of the code the failure is in and the area and
   type labels similar issues use, and go on the tracker at Status Todo in
   the iteration two iterations after the current one, the current one read
   at run time from the tracker's iteration field (the one whose start is on
   or before today and whose start plus duration is after today); each
   Iteration is read back. The train is never worse than the default branch:
   a test that fails only on the train, or a row that passes on the default
   branch and fails on the train, is a failure (step 6).
5. **Pass: merge.** When every row passes or is a baseline failure, push the
   train branch and record it as the Build's step 6 says, with the matrix
   rows and their times in the record. Before merging, confirm the default branch hasn't moved
   since the train was built; if it has, rebuild the train on its new head,
   rerun only the rows the new commits affect, then push and record it again
   as the Build's step 6 says, with the rebuilt base and head and the
   updated matrix results, since `train-promote` reads the record on the
   train pull request and refuses a base that isn't the default branch's
   head. When the assembled train holds a pull request whose risk floor
   (`"$kit/scripts/pr-metadata" <pr> --notes-only --evidence`, `risk.floor`) is at or
   above `prMetadata.security.principalMinLevel`, run the principal
   security review ([pr-metadata rubric](../pr-metadata-rubric.md#security-review-levels)):
   the promotion service dispatches the registered principal security actor,
   verifies its signed assessment on the assembled train head, then applies the
   findings through `"$kit/scripts/pr-metadata" --train <train pr> --notes-only --write --security-findings <file>`.
   Each pull request it prints as `pr-metadata: drop #<n>: ...` (exit 4: a
   finding at or above `prMetadata.security.blockAtLevel`) is dropped from
   the train as for a failed check; the other findings stay recorded in the
   train-metadata block for the product owner. Then run
   `"$kit/scripts/train-promote" <pr>` (managed path `/run/process-kit/scripts/train-promote`) for promotion and the `backlog-management` status update (`../scripts/train-promote.py:586–627,663–698`). It retitles the pull request, marks
   it ready, sets its description from the record, merges it with
   `train.mergeMethod` at the recorded head, confirms the default branch
   holds each included pull request's head and that the host shows each one
   merged, then sets `train.mergedStatus` on each included closing issue
   that was at `train.readyStatus` and reads each back. Never Done: only the
   product owner sets Done.
6. **Fail: find the pull request.** For each row that fails on the train and
   is no baseline failure, the run finds the pull request whose merge breaks
   it, by rerunning only that row on the train rebuilt from the default
   branch with half of its pull requests, in merge order, and halving again
   until one is left. A failure the default branch has too is no pull
   request's (step 4). The run removes it from the train, sets its item Not
   Ready, and posts one comment on its issue with the failing row, its
   command, an output excerpt and the train head's SHA. Then it rebuilds the
   train without it and runs every row again (step 3), until every row
   passes, then goes to step 5; an empty train ends as rule 9 says. Nothing
   is reverted.
7. **Clean up.** Remove every synthetic database, login, container and
   volume the run created and confirm each is gone; delete the scratch
   clones; keep the train branch only while its pull request is open.
8. **Report.** One block: the train pull request's number and head, the
   included pull requests, the left-out ones with their reasons, each
   culprit with its failing rows, the timing table
   (`"$kit/scripts/row-timing" table --record <record>`, run from the
   checkout's root on the record of the last pass of step 3: one line per
   row with its start, end and wall time, slowest first, equal wall times by
   `id`, a row with no record showing `unknown` after every timed row; under
   the table comes the last line `row-runner` printed,
   `run wall: <seconds> s (<start> to <end>)`, the run's own start and end,
   fixture setup and cleanup included), and each row not executed with its
   reason. Pass `--report <run scratch folder>/exemptions.md` in step 1 and
   paste the file's contents unchanged into the run's report.

## Sources

- The two parts, their steps and the rules for both: the product owner's
  Hourly Train Build and Twice-Daily Merge Train prompts and the rulings on
  #2456, received by 12:40, 12:50 and 12:49 EST on 2026-11-24, which replace
  the train run of #1761 (with #2103's row timing, #2104's concurrent rows,
  #2105's split rows and #2305's replay) that this file takes over.
- One rule in one file, with the values in `project/`: the agreed file
  layout on #2456, received by 12:54 EST on 2026-11-24.
- The baseline rule and its Bugs: #2361 and #2362.
- The promotion script and the merged status: `scripts/train-promote`.
