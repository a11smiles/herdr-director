# Twice-Daily Merge Train: entry point

The prompt file Codex reads when the Twice-Daily Merge Train starts. It holds what to declare and what to read, in
order; the procedure is the Promotion section of the merge train workflow.

First run `date '+%H:%M:%S %Z'` alone. Acknowledge the assigned receipt through [declare-agent.md](declare-agent.md) and follow the [installed stage instructions](/run/process-kit/adapters/codex/twice-daily-merge-train.md) for the admitted slot.

Then read these files in this order, and no others; `AGENTS.md` is already loaded:

1. [Merge train workflow](../../workflows/merge-train.md): the train's rules, its Build section and its Promotion
   section.
2. [The train in this project](../../project/train.md): the promotion times, branch names, tracker IDs, build
   commands, generated files, the temporary-container exception and limits.
3. [Project configuration](../../project.json): the `matrix` rows, `train`, `baselineCompare` and `labels`.
4. [QA matrix](../../definitions/qa-matrix.md): the rows and the evidence each records.
5. [Fixture suite per matrix round](../../project/matrix-fixture.md): the shared fixtures the rows use.
6. [The reviewer in this project](../../project/reviewer.md): the reviewer's pool, servers and port range.
7. [The machine-wide lock](../../project/heavy-runs.md#the-machine-wide-lock): the resource control for heavy
   commands.
8. [Delivery exemptions](../../project/delivery-exemptions.md#verifying-at-train-time): how an approved
   exemption is verified. Follow the skill's
   [Verify at train time](../../../.claude/skills/record-exemption/SKILL.md#verify-at-train-time) section.
9. [Train provenance check](../../workflows/train-provenance.md): the check before the train merges.
10. [Issue types and hierarchy](../../workflows/issue-lifecycle.md#issue-types-and-hierarchy),
    [dependencies and iterations](../../workflows/issue-lifecycle.md#dependencies-and-iterations) and
    [task issues](../../workflows/issue-lifecycle.md#task-issues): the Bug and its Task children for a failure
    the default branch has too.
11. [pr-metadata rubric](../../pr-metadata-rubric.md#security-review-levels): the principal security review
    before the merge.

Then follow the Promotion section of the [merge train workflow](../../workflows/merge-train.md).

Before promotion, run `record-exemption.sh verify-train <the train's PRs> --apply --train <train> --report <file>`
as specified in the Promotion section.
