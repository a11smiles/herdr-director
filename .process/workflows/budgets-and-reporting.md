# Budgets and reporting

How tasks are sized and budgeted, how overruns are handled, how waiting time
is recorded apart from working time, and what each scheduled report holds. This
file is the only definition; every role, skill and harness points here and
restates none of it.

## Task size

- Every task is sized when it is created in the backlog: 1 hour or less, 1.5
  hours at most.
- A task has one branch (branching-and-queue.md (`.process/workflows/branching-and-queue.md`)).
- A task that does not fit is split before it is created.

## Budgets

- Every activity of a task has its own budget: build, red and green, probes,
  QA, security review and delivery. The task's budget is the sum.
- A budget comes from durations measured in this or earlier sessions. An
  activity with no measured duration is "unmeasured" and gets no estimate.
- A hygiene change (a comment, a rename, a one-line cleanup that changes no
  behavior) has a development ceiling of at most 10 minutes. The ceiling
  needs no measured duration; it is a cap, never an estimate or a target.
- A budget is a ceiling, never a target: a task that is done early stops
  early.
- Size every brief, budget and QA round to the change
  ([risk-lanes.md](../definitions/risk-lanes.md) decides which checks a change needs).
- Give each piece of work needed to complete an issue (code, tests, each QA
  round, each security round, delivery) one estimate: a 10-minute range, the
  piece's estimate plus or minus 5 minutes, labeled "estimate". When a piece
  is still running at the end of its range (more than 5 minutes past its
  estimate), report it then, with a new range.
- Every estimate is built from the list of remaining steps, each with its
  measured duration, shows that list, and is derived again after every
  milestone, never carried forward.
- Estimate remaining tasks from the QA rounds measured for their kind
  (guardrail or parser, tooling, docs), times the measured round
  length, plus build time; show the rounds in each row. Remaining rounds are
  the median for that kind minus rounds already used, never fewer than two
  while a FAIL or fix remains open, except a small delta's single recheck.
- A small delta's review gets 5 to 10 minutes beside the matrix; ask for an
  early QA disposition. The required matrix and any carry-forward exception
  remain defined by [qa-matrix.md](../definitions/qa-matrix.md).
- For flake work, a deterministic failing test is the proof. Repeated runs
  only confirm a cause already found and are capped at about 20 sequential
  runs plus one under load.

## A started task finishes

- A started task always finishes. It is never stopped partway because its
  budget ran out.
- Any overrun is reported to the product owner when it is noticed, with its
  cause and a new estimate, never at the end only.

## Waiting time apart from working time

- Working time is time an agent spends on the task itself: writing, testing,
  checking, reviewing, planning and reporting.
- Waiting time is time the task cannot progress because it waits on
  something else:
  - CI or any other automated run the task does not control;
  - a lock or slot, such as a hot-file claim when project.json has `hotFiles` ([hot-files.md](hot-files.md)), or a slot of the heavy-run wrapper when project.json has `heavyRuns`;
  - a review, a QA round or an answer to a question, from another role.
- Record each wait when it starts and when it ends, with its kind (CI, lock,
  review, question) and what it waited on. A wait with no recorded end is
  still running and is reported as running.
- Waiting time is never counted against a budget and never counted as
  working time. A task's budget measures working time; its waiting time is
  reported beside it.
- Every report shows working time and waiting time as separate figures, for
  each task and for each role.
- Time a developer spends waiting for QA or a review is waiting time, never
  idle time. What the developer does meanwhile, and how a fix round fits in,
  is in developer.md (`.process/roles/developer.md`), section 6.

## QA timeouts

QA's timeouts are at least an hour. The rule, and the runs it covers, are in
qa-analyst.md (`.process/roles/qa-analyst.md`), rule 5.

## The scheduled report

Every agent reports unprompted on the project's reporting schedule and
publishes progress at each handoff and blocker. Every report includes progress
and blockers. The architect's report to the product owner holds:

- each active agent's name, role and actual state, read from the project's
  state record, never from memory;
- the milestones reached since the previous report, each with the command
  and result that prove it;
- blockers, and the decision queue, read from the project's state record,
  never from memory;
- the next handoffs;
- every issue created since the previous report, with the role it went to;
- a table of expected finish times for the current work and each remaining
  step, from measured durations (estimates as under Budgets);
- each overrun (above), each wait still running and each piece past its
  estimate;
- per role, working time, waiting time (shown separately, by kind) and
  efficiency: working time divided by elapsed time.

A specialist's report holds the same items for its own work.

A run expected to last over 10 minutes names a progress file and its total
count before it starts. Asked for status, the role answers from that file
with one read-only count and the measured rate, never "no results yet". The
status of a running agent is read from its progress file; the project's
scheduled report never polls.

## Sources

- Task size, budgets, the started-task rule, overruns and the scheduled report:
  this repository's team-orchestration skill, "Planning" (lines 175-189),
  "Proportional effort" (lines 102-103, 106 and 112-113) and step 11 (lines
  715-771), at default branch commit `8dd276ac`, which this file replaces.
- Waiting time apart from working time, and QA timeouts: I-budgets, the
  product owner, approved at 19:34:30 EST on 2026-11-12.
- Waiting for QA and efficiency: the product owner, received by 20:05:52 EST
  on 2026-11-12: "from a process standpoint, i don't mind developers
  overlapping with QA: developers start on new work while QA checks current
  work, as long as it's efficient".
- Portability: the product owner, received by 20:00:14 EST on 2026-11-12.
