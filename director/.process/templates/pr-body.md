# PR body template

Copy the body below into a task's PR and replace every `<placeholder>`. Which
rows the QA table holds, and what each field and result means, are in
[the QA matrix](../definitions/qa-matrix.md); what a PR needs before Complete
is in [the definition of complete](../definitions/definition-of-complete.md).
The `Closes`, `Refs`, `Lane:` and `Head:` lines each stay on their own line so
the project's delivery check can read them; leave out `Refs` when the task has
no parent. A PR has one `Closes` line, for one task (rule 7 of
[branching-and-queue.md](../workflows/branching-and-queue.md), "One PR, one
task").

Before Complete, use the PR metadata skill to compute, apply and validate the
metadata block on the published final head. Use the project's configured risk
domains. The field definitions are in the [PR metadata rubric](../pr-metadata-rubric.md).

```markdown
## Summary

<What changed and why, in one or two sentences.>

Closes #<task>
Refs #<parent>
Lane: <the task's lane, as its Lane: line gives it>
Head: <the full SHA of the PR's head commit>

## Changes by criterion

1. <Criterion 1, in the task's words>: <what changed, with paths>.
2. <Criterion 2, in the task's words>: <what changed, with paths>.

## Red and green evidence

| Test | Red commit | Red summary | Green commit | Green summary |
| --- | --- | --- | --- | --- |
| <test name> | <SHA> | <failing summary line> | <SHA> | <passing summary line> |

<Or, for a change exempt from red-first tests: "Exempt: <config, styling or docs>, because <reason>.">

## QA matrix

| Row | Command | Head | Exit | Summary | Result |
| --- | --- | --- | --- | --- | --- |
| <id> | `<command>` | <full SHA> | 0 | <summary line with passed, failed and skipped counts> | PASS |
| <id> | `<command>` | <full SHA> | <non-zero exit> | <summary line with counts> | FAIL |
| <id> | `<command>` | <full SHA> | <exit code, or none> | <the exact refusal or error> | BLOCKED: <reason> |
| <id> | `<command>` | <full SHA> | none | not measurable before the PR is published | PENDING-PUBLICATION (before publication only: measured after it) |
| <id> | `<command>` | <full SHA> | none | run by the delivery reviewer at review time | REVIEWER |
| <id> | `<command>` | <full SHA> | <exit code, or none> | <summary line with counts, or the exact refusal> | <PASS, FAIL or BLOCKED: reason>; EXEMPT: <ruling, who gave it and when it was received> |
| <id> | `<command>` | <full SHA> | none | not run | EXEMPT: <ruling that excuses running this row, who gave it and when it was received> |

## Row timing

| Row | Start | End | Minutes waited | Minutes run | Result |
| --- | --- | --- | --- | --- | --- |
| <id> | <observed UTC timestamp> | <observed UTC timestamp> | <minutes> | <minutes> | <result> |
| Total | <round start> | <round end> | <sum of row waiting> | <sum of row running> | Wall: <minutes> minutes |

## External waits

<Record external/manual waits separately: reason, observed start/end and time zone when known, duration, and evidence source. Unknown times remain unknown; these waits are excluded from automatic totals.>
```

A blocked row keeps the exit code and the exact refusal or error it got, as
the third row shows. An exempt row that ran keeps its own exit, summary and
result, with the ruling beside it, as the fourth row shows. Write `not run`,
as in the fifth row, only when the product owner's ruling excuses running
that row at all, such as a ruling that a text-only change needs no test
suites.
