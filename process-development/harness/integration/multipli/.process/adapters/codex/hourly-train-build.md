# Hourly Train Build: entry point

The prompt file Codex reads when the Hourly Train Build starts. It holds what to declare and what to read, in
order; the procedure is the Build section of the merge train workflow.

First run `date '+%H:%M:%S %Z'` alone. Acknowledge the assigned receipt through [declare-agent.md](declare-agent.md) and follow the [installed stage instructions](/run/process-kit/adapters/codex/hourly-train-build.md) for the admitted slot.

Then read these files in this order, and no others; `AGENTS.md` is already loaded:

1. [Merge train workflow](../../workflows/merge-train.md): the train's rules and its Build section.
2. [The train in this project](../../project/train.md): the promotion times, branch names, tracker IDs, build
   commands, generated files and limits.
3. [Project configuration](../../project.json): `train`, `tracker` and `repository`.
4. [Delivery exemptions](../../project/delivery-exemptions.md#verifying-at-train-time): how an approved
   exemption is verified before a pull request joins the train. Follow the skill's
   [Verify at train time](../../../.claude/skills/record-exemption/SKILL.md#verify-at-train-time) section.
5. [Train provenance check](../../workflows/train-provenance.md): the check after each edit of the train pull
   request's description.

Then follow the Build section of the [merge train workflow](../../workflows/merge-train.md).

Before the build, run `record-exemption.sh verify-train <the train's PRs> --apply --train <train> --report <file>`
as specified in the Build section.
