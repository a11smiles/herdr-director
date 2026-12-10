# Risk lanes

Every change has one risk lane: Trivial, Standard or High. The lane decides
which checks the change needs before its task is set Complete. This file is
the only definition; every role, skill and harness points here once the
kit's adapters land.

## Working out the lane

- A change takes the highest lane any part of it matches.
- A change to any path whose risk floor is R2 or higher is High (the
  [pr-metadata rubric](../pr-metadata-rubric.md)'s lane mapping), including
  a message-text-only change inside a hook.
- State each change's lane in its brief, its task issue, every commit
  message and its PR body (see "The `Lane:` line").
- QA may raise a lane, never lower it.

## The lanes

| Lane | Covers | Required |
|---|---|---|
| Trivial | Text, comments, docs, config values that change no behavior or permission, labels, cleanup | The architect's self-check, the automated checks (below) and QA's matrix rows (below) |
| Standard | Any behavior change; rule edits to agent files | Red-first test evidence for behavior, independent QA, docs and QA's matrix rows (below) |
| High | Money, entitlements, auth, privacy, schema, secrets, hooks, settings, permissions, each harness's top-level instruction file, skills or coaching | Everything Standard requires, plus a security review |

"Each harness's top-level instruction file" means each file stub (a path
not ending in `/`) of every entry in `project.json`'s `harnesses` key; for an
entry with no file stub, or a project without that key, it means the
project's agent instruction files, whatever they are.

"The automated checks" are these:

- the hooks each harness's adapter installs: this applies only when
  project.json has `harnesses`;
- the mirror check across the harnesses' stub paths: this applies only when
  project.json has `harnesses`;
- the commit check, which reads the `Lane:` line: project.json has no key
  for it yet, so it applies only where the project installs one.

## QA's matrix rows on every lane

QA runs its matrix rows ([qa-matrix.md](qa-matrix.md) rule 1) on every lane,
Trivial included (Q-trivial-matrix).

## Lane rules

- Before a High-lane build or fix round starts, a read-only QA instance
  checks the brief's spec against the product owner's rulings and approved
  conventions, once. Its findings, with each fix as final text, go into the
  build brief; nothing waits on a recheck, and the QA after the build checks
  them. A ruling that names a mechanism (a parser rule, a test seam) goes to
  the QA instance that raised the finding before the fix round starts.
- Brief guard tooling as a fixed list of commands to block and to allow.
  Never ask an agent to find, list or invent ways around a hook, sandbox or
  permission rule.
- A Standard-lane coaching-only edit (only files in the folder
  `project.json`'s `coaching` key names; this rule applies only when
  project.json has that key) gets one QA pass. When every finding only
  corrects wording, counts, times or revert text, QA passes it with those
  findings listed; the author fixes them and records each fix in the
  change's entry in the changelog the `coaching` key names, with no
  recheck. A finding that changes what a rule requires is a FAIL, and any
  edit to a skill or agent file keeps independent QA at the
  task's final head, with rechecks limited to the fix and what it could
  affect (the proportional-effort rule). Such a PASS is not a conditional
  verdict: commit once the changelog entry records each fix.

## The `Lane:` line

Each commit message and each PR body carries exactly one line of this form,
naming the same lane as the task issue:

```text
Lane: High
```

- The line starts with `Lane:`, then optional spaces or tabs (write one
  space), then the lane word: `Trivial`, `Standard` or `High`, capitalized as
  here.
- The line may start with spaces or tabs and one list bullet (`-` or `*`,
  then spaces or tabs), as in a task issue's Context list
  (`- Lane: High (the reason)`); the lane word is the run of letters after
  `Lane:` and its spaces or tabs; anything after that run (write a space,
  then a reason) isn't read.
- The lane read from the PR body and from each of the PR's own commit
  messages must equal the task issue's. A PR's own commits are those not
  reachable from the default branch or from the head of an earlier open PR;
  those commits are checked on their own PR. A PR body or own commit message
  with no `Lane:` line naming the task issue's lane fails the delivery check,
  and the commit check where the project has one.

## Sources

- The lanes, the table, the lane rules and the highest-lane rule: this
  repository's team-orchestration skill, "Risk lanes" section, at default
  branch commit `660d34bc`, lines 65-99, which this file replaces.
- The architect's self-check and QA by lane: the project's top-level
  instructions, "Operations" (checks follow risk lanes).
- Q-trivial-matrix: the product owner, approved at 19:34:30 EST on
  2026-11-12 ("Q-trivial-matrix: approved"); recorded in
  the originating project’s `wiki/decisions/ADR-0015-Reusable-Process-Kit.md`, item 2.
- The `Lane:` line's form: the delivery check's `LANE` pattern (an optional
  list bullet, `Lane:`, optional spaces or tabs, then the lane word), which
  the commit check, where the project has one, reads in the same form
  (I-commit-check, approved at 19:34:30 EST on 2026-11-12).
- The `coaching` key and naming the key each optional part depends on: the
  architect's ruling on QA's finding F16, received by 04:21 EST on
  2026-11-13.
- The commit check having no `project.json` key yet: the architect's
  ruling, received by 04:36 EST on 2026-11-13; the task that builds the
  commit check (#1752) adds its key.
- Generic wording: the product owner, received by 20:00:14 EST on
  2026-11-12: "make sure the instructions are clear but also can be applied
  to (and not restrict) other projects that don't have the same constraints
  or implications".
