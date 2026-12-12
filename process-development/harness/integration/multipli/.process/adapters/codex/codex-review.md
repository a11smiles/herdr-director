# Completed Work Review: entry point

The prompt file Codex reads when the Completed Work Review starts. It holds what to declare and what to read, in
order; the review procedure is the reviewer role's.

First run `date '+%H:%M:%S %Z'` alone. Acknowledge the assigned receipt through [declare-agent.md](declare-agent.md) and follow the [installed stage instructions](/run/process-kit/adapters/codex/codex-review.md) for the admitted slot.

Then read these files in this order, and no others; `AGENTS.md` is already loaded:

1. [Reviewer role](../../roles/reviewer.md): the review procedure, each review and the verdict.
2. [The reviewer in this project](../../project/reviewer.md): the project's query, limits, pool, servers, ports and
   the commands that are not run on changed paths alone.
3. [Project configuration](../../project.json): the `matrix` rows, `tracker.statuses`, `owners` and `review`.
4. [QA matrix](../../definitions/qa-matrix.md): the rows and the evidence a pull request shows.
5. [QA gate](../../definitions/qa-gate.md): the gate rows G1 to G30 a pull request's QA table holds.
6. [The Python interpreter](../../project/qa.md#the-python-interpreter): when the second interpreter applies.
7. [Completion checks](../../project/complete-checks.md): code scanning and the project's delivery check.
8. [Delivery exemptions](../../project/delivery-exemptions.md#verifying-at-train-time): how an approved
   exemption is verified. Follow the skill's
   [Verify at train time](../../../.claude/skills/record-exemption/SKILL.md#verify-at-train-time) section.
9. [Branching and the PR queue](../../workflows/branching-and-queue.md): the base and train rules a pull request
   is checked against.
10. [Definition of complete](../../definitions/definition-of-complete.md): what a Complete change already meets.
11. [Definition of done](../../definitions/definition-of-done.md): what Ready, Merged and Done mean, and who sets
    them.
12. [Risk lanes](../../definitions/risk-lanes.md): the lane of a change and the approval it needs.
13. [QA analyst findings](../../roles/qa-analyst.md#findings) and [its review](../../roles/qa-analyst.md#each-review):
    how a finding names what it breaks.
14. [The machine-wide lock](../../project/heavy-runs.md#the-machine-wide-lock): the resource control for heavy
    commands.
15. [Provenance check](provenance-check.md): the provenance skill's commands.
16. [Merge train workflow](../../workflows/merge-train.md): the train, which holds the whole matrix.
17. [pr-metadata skill, Reviewer](../../../.claude/skills/pr-metadata/SKILL.md#reviewer-codex-included): followed
    with the reviewer role's "The pr-metadata block", checking `risk.level` against the floor of
    `pr-metadata <pr> --notes-only --evidence` and running `pr-metadata <pr> --notes-only --validate`.

Then follow the [reviewer role](../../roles/reviewer.md).

Before Ready, run `record-exemption.sh verify-train <pr>` for the PR under review.
