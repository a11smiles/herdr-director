# QA matrix

The full QA matrix is the one row list that QA, developers, the reviewer and
the scripts use. This file is its only definition; every other file points
here.

## Rows

- The matrix's single source is `.process/project.json`'s `matrix`. Its
  entries, in their order, are the rows, each named by its `id`. For a pull
  request, `qa-matrix.sh <pr number>` reads the `matrix` at the PR's base
  commit (GitHub's `baseRefOid`, read once when the run starts) and runs
  each of its rows, with the base's command, against the PR's exact head, so
  the head's own `project.json` can't drop, empty, replace or add a row
  (the project's earlier matrix definition). This file names the source and
  the rules for running it; it names
  no project-specific row, and no other file lists them.
- A row's command is its `command`, run from its `cwd` (the repository root
  when `cwd` is left out), exactly as written. A `note` says how to run or
  read the row. No field of an entry, `note` included, removes the row or
  limits the PRs, paths or lanes it runs on.
- A row's optional `stream` names the stream whose task labels make the row
  QA's (rule 1). A row with no `stream`, in a matrix where any row has one,
  is the reviewer's alone.
- A row marked `heavy` runs through the project's heavy-run wrapper
  (`heavyRuns.wrapper`). This applies only when `project.json` has
  `heavyRuns`; without it, every row runs directly.
- Where a row needs a server pool, it uses the session's pool from
  `sqlPools`. This applies only when `project.json` has `sqlPools`.
- The project's own notes on meeting a row's constraints are in
  project-root `.process-records/notes/qa.md`, when present.

## Rules

1. **QA runs its rows on every PR, every lane; the reviewer runs the rest.**
   QA's rows are the rows whose `stream` the task's labels name
   (`labels.stream`, as `stream:<name>`), or every row when no matrix row
   names a stream. QA runs them at the PR's exact head, whatever paths the PR
   touches and whatever its risk lane, Trivial included, except for
   carry-forward under G30 of [qa-gate.md](qa-gate.md) or an explicit
   product-owner exemption under rule 4. Every other row, the whole suite and
   end-to-end runs and heavy loads included, is run only by the reviewer, on
   the train before it merges into the main branch
   ([the merge train](../workflows/merge-train.md)); QA never runs it
   (the reviewer is the only one that runs the full QA matrix, and the train is
   the only time the full matrix with heavy load runs).
2. **Full evidence, never a subset.** Each row runs as `project.json` gives
   it: never a filtered, sampled or hand-picked part of it, and never a
   result carried over from another head, except under G30 of
   `.process/definitions/qa-gate.md` (an approved exception for documentation-only carry-forward). qa-gate.md holds G30's only
   text; this file doesn't restate it. The train's rows are at the train's
   own head, as [merge-train.md](../workflows/merge-train.md) says.
3. **A row that can't run is BLOCKED.** It is reported as BLOCKED with its
   reason, never skipped, passed or left out. A BLOCKED or failing row holds
   the task out of Complete until it is fixed and passes.
4. **Only the product owner exempts a row.** An exemption from a result
   still requires the row to run; record its actual PASS, FAIL, or BLOCKED
   result and reason with the ruling beside it. Only a ruling that explicitly
   excuses running the row permits `not run`; record no exit code or test
   counts and identify that ruling, never PASS. An exemption covers only the
   result or run and conditions its ruling names; every other result follows
   rule 3. The project records each exemption, with the product owner's
   words, the time received and the condition that ends it, in
   project-root `.process-records/notes/qa-matrix-exemptions.md`. A project with no exemptions leaves
   that file out. An exemption ends when its condition is met; the row then
   follows rule 3 again.
5. **Heavy rows run to completion under the slot ceiling.** A heavy row
   starts only when the project's heavy-run slots (`heavyRuns.slots`) have
   room, and once started it runs to the end, never capped (in workers,
   threads or parallelism) or stopped early. Only a load generator, a run
   made to add load, is capped. This applies only when `project.json` has
   `heavyRuns`.

## Evidence

Each row records:

| Field | What it holds |
| --- | --- |
| Row | Its `id` |
| Command | The exact command run, with its folder when not the root; for an explicit run exemption, the row's command that was not run |
| Head | The full commit SHA it ran at (or the assessed head for a run exemption); G30 carry-forward also identifies the earlier result head and its required diff evidence |
| Exit | The exit code, or `none` for an explicit run exemption |
| Summary | The runner's summary line, with its counts (passed, failed, skipped), or `not run` for an explicit run exemption |
| Result | PASS, FAIL, or BLOCKED with its reason; a result exemption adds EXEMPT and its ruling. An explicit run exemption records `EXEMPT: <ruling, who gave it and when it was received>`, never PASS. A row only measurable after the PR is published is `PENDING-PUBLICATION` until then (the process has QA record its measured result after publication, and a published PR that still has one fails G13); a row the delivery reviewer runs itself at review time is `REVIEWER` |

The PR body's QA section carries one such row for every `matrix` row QA runs
(rule 1).

Both the evidence file and PR block also carry a timing table with each row's
id, UTC start and end (including the time zone), minutes waited, minutes run,
and result. Times describe the measured row attempt, including a BLOCKED
attempt; an EXEMPT annotation preserves that attempt's result and timing.
Never invent execution times for a command that was not attempted.

Waiting comes from an exact completed wrapper `waited` record in the row's
raw output, including a row that invokes a wrapper internally. Read the
raw output once; do not rescan summaries or child logs. A row with no
recorded wait shows zero. A `refused after waiting N s` record reports the
configured limit, not measured elapsed time; waiting and running remain
unknown while retaining BLOCKED. An unfinished admission or multiple records without
event identities leaves waiting and running unknown; neither sum nor
deduplicate ambiguous records. Minutes run are the measured row duration
minus waiting. Values are
displayed to three decimal places; totals sum the unrounded measurements.
When recorded waiting exceeds measured row wall time, waiting and running
are unknown, and the aggregate totals are marked unknown rather than
presenting negative or invented durations.

The final timing-table row reports automatic round wall time, total row
waiting and total row running. Round wall spans script-controlled setup,
rows and cleanup, so it can exceed the sum of row durations.

Record manual or external waits in a separate **External waits** section:
reason, observed start/end and time zone when known, duration, and evidence
source. Unknown times remain unknown. These waits are excluded from the
automatic row measurements and round totals.
