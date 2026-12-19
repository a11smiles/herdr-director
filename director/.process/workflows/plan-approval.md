# Plan approval

The [architect](../roles/architect.md) drafts the plan from the Task's written
criteria during refinement. The Director assigns the independent plan reviewer.
The [developer](../roles/developer.md) receives the approved plan with the
development grant. The logic and the exit codes are in
`scripts/plan_review.py`, run through `scripts/plan-review`.

After approval, QA, train QA and
daily-merge QA report a failed written criterion with its expected result,
observed result and revision. The Director routes that receipt to development
under the existing approval. The architect files incidental findings in the backlog.
Use `plan-review` to write the native record. The owning broker reserves the
stage turn and opens its configured reviewer in the Director's Herdr session.
The worker receives the exact plan or diff in a read-only grant. Its signed
verdict identifies the evidence, harness and selected model. A retry of a
pending request observes the same worker. The native gate validates the
record's branch, numbering, plan bytes and matching approval.

## The record

One record per issue, at `.process-records/plans/issue-<n>-<slug>.json` in the root of the
worktree the script runs in, committed with the task's work. `issue-<n>-<slug>`
comes from the issue only, never from the checked-out branch: the first
backticked `issue-<n>-<slug>` on the issue body's `Branch:` line when its number
is the issue's, else `issue-<n>-` plus the title without its leading `[area] `,
lowercased, every run outside `a-z0-9` a hyphen, cut to 40 characters and
trimmed of hyphens. The same issue always gives the same path.

The record is one UTF-8 JSON object, written whole:

- `schema` (1), `issue`, `branch` (the `issue-<n>-<slug>`) and `criteria`
  (`{number, text}` from the issue).
- `versions`, numbered from 1: `version`, `submittedAt`, `sha256` and `text`
  (the plan, verbatim), and `reviews`. A review has `result` (`approved`,
  `rejected` or `unavailable`), `reviewer`, `reviewerVersion` and `at`, then
  the reviewer's full verdict `text` or, for `unavailable`, a `reason`. A rejection's
  text stays with the version it rejected.
- `approved`: null, or `{version, sha256, at, reviewer, reviewerVersion}` from
  the approving review. Times are UTC, from the script's clock.
- `findings` (optional; absent reads as empty): `{id, kind, text, at,
  afterVersion}` per QA, train QA or daily-merge QA finding, written only by
  `plan-review finding`; `afterVersion` is the latest version when it was
  recorded.
- `conformance` (optional): `{diffSha256, approvedVersion, result, reviewer,
  reviewerVersion, at}` and the reviewer's `text` or, for `unavailable`, a `reason`,
  written only by `plan-review conform`; `result` is `conforms`, `deviates` or
  `unavailable`.

## The scope

A plan has a `## Scope` section. Each line in it is blank or exactly
``- `<path>` ``: one repository-relative path the plan changes, compared as a
whole string (no prefix or substring match). Prose has no place in it. `check`,
`submit` and `revise` refuse a plan with no `## Scope` section, no path in it
or any other line, naming the line. The approved scope is the approved
version's `## Scope` section.

A plan that changes no repository file holds one line in that section and
nothing else: `No repository change: <reason>`. Its scope is empty. The plan
reviewer approves that line only when no criterion can be met or checked by a
change to the repository or by a worker without network access. Such a Task is
never started: its owner verifies it by hand.

## Commands

| Command | What it does |
| --- | --- |
| `plan-review path <n>` | Prints the record path |
| `plan-review check <n> <plan.md>` | Refuses a missing criterion section with exit 2. Each section quotes the written criterion and explains how the plan delivers it. The registered reviewer assesses coverage of those written requirements. |
| `plan-review submit <n> <plan.md>` | Checks and submits the initial plan. After approval, a change to accepted scope requires a protected Director decision. |
| `plan-review revise <n> <plan.md>` | Checks a changed plan after rejection. Records the configured reviewer's result and stores an approval. The revision limit returns exit 5. |
| `plan-review store <n>` | Writes `approved` from the latest version's approving review; refused unless that review is `approved`; idempotent |
| `plan-review finding <n> <kind> <id> <finding.md>` | Records a QA observation. Before first approval, the draft addresses it in a `## Finding <id>` section. After first approval, use the criterion-gap handoff for a failed criterion. |
| `plan-review conform <n> [--timeout S]` | The configured conformance reviewer evaluates the diff against the approved plan. The record binds its answer to the diff hash. Exit 0 means conforms, 2 means deviates and 4 means unavailable. |
| `plan-review gate <n>` | Exit 0 only for a record that validates whole with a stored approval of its latest version, for the issue and the checked-out branch, with no unplanned finding and a diff inside the approved plan |

`submit` and `revise` take `--timeout S` for the reviewer (default 900, at most 86400).
An unavailable verdict transfers to the Director with its original evidence.

Exit codes: 0 done (a rejection is done: read `result` in the JSON line);
1 bad arguments; 2 refused (a missing criterion, a wrong state, a record that
fails validation, `gate` not approved); 3 a gh or git call failed; 4 not run,
reviewer unavailable; 5 stopped at the revision limit or protected admission gate.

**The plan review limit.** Count rejected versions since the last approval,
including the first rejection. Each dispatched review uses one of the five lifetime turns for this stage.
When two versions have been rejected in this sequence,
`submit` and `revise` exit 5. They do this on the run that records that
rejection, and on every later attempt before any review. Each such run leaves
exactly one escalation comment on the issue, with a marker line, the count and
the latest rejection's text. For projects with multiple authorized workers, list their GitHub
logins in `review.queue.escalationAuthors` on the default branch. Single-account projects
use the authenticated login. Marked comments by any other account stay untouched.
Duplicates from concurrent workers in any clone are deleted, keeping the
newest reviewed version and the lowest id on ties. Within one clone, attempts for an issue run one at a time from
admission through the record write. The run then sets the issue's Status to
`Needs Review` (`review.queue.needsReviewStatus`) for the Director to adjudicate.
For a corrected plan, the Director uses the protected broker to record the criterion,
observed gap and exact correction. The broker binds one independent review to the
prior receipt and the submitted plan digest. A rejection transfers to scope adjudication.
The issue retains its count across session and branch handoffs.

## The loop

1. Write the plan from the issue's acceptance criteria, one
   `## Criterion k` section per criterion, each quoting it verbatim.
2. `plan-review check <n> <plan.md>`, then `plan-review submit <n> <plan.md>`.
3. Check each submit or revise exit status first. On exit 5, stop automatic review immediately.
   Leave the issue in Needs Review for human review. The Director owns the handoff and applies any authorized ruling.
   On exit 4, preserve the unavailable verdict and
   hand the evidence to the Director. Keep development gated.
4. On a completed rejection within the automatic allowance, correct the specific counterexample and
   run `plan-review revise <n> <plan.md>` once. Apply the same exit checks to its result.
5. `plan-review gate <n>` must exit 0 before the first code change. Commit the
   record with the task's work.

`gate` validates the whole record: its issue and branch, versions numbered 1 to
k, every `sha256` against its text, an `approved` that names a version whose
last review is `approved` with the same `at`, `reviewer` and `sha256`, and its
`findings` and `conformance` entries. Every refusal about the record names its
path (`no record at <path>`, `can't read the record <path>`, `the record <path>
is malformed: <problem>`), and any error reading it is a refusal, never a pass.
Then, in order, `gate` refuses (exit 2, one line):

1. a record for another issue, or whose branch isn't the checked-out branch (a
   non-issue branch and a detached head included): "does not match";
2. a latest version that isn't the approved one, naming the missing step
   (submit, reviewer approval, or a recorded Director recovery decision for a historical successor);
3. a preapproval finding whose plan version isn't approved: the approved version must be
   newer than the finding and hold a `## Finding <id>` section that quotes the
   finding verbatim plus text of its own (`check`, `submit` and `revise` refuse
   a plan without one: `Missing findings: <id>`);
4. a diff that adds work outside the approved plan: the diff is everything that
   differs from the merge base of `HEAD` and `refs/remotes/origin/main` (committed
   or not, deletions and renames included, untracked files too, the record
   excepted), and every changed path must be a scope path of the approved
   version;
5. a diff with no `plan-review conform` answer of `conforms` for exactly this
   diff (its sha256) and the approved version, or whose last answer is
   `deviates` or `unavailable`. Any further change to the diff needs a new
   `conform`.

`start-task.sh` and `preflight.sh` run `plan-review gate <n>` in the current
worktree and refuse on its refusal, printing its line unchanged. `start-task.sh`
exits 2 and sets no Status; `preflight.sh` takes `--task <n>`, else uses the
`issue-<n>-...` branch, else every plan record that differs from origin/main,
and prints `FAIL plan: <line>` for a task that is refused.
