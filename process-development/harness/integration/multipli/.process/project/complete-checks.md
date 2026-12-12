# Completion checks in multipli

How this project meets the conditions of
[definition-of-complete.md](../definitions/definition-of-complete.md) that
depend on its own tools.

## Code scanning and review bot (condition 6)

- The code-scanning tool is CodeQL, run as GitHub's default setup (its
  CodeQL and Analyze check runs). The review bot is Copilot Code Review.
- Wait until every CodeQL and Analyze check run on the PR's current head has
  finished (`gh pr checks <n>`), and each passes.
- Mark each finding resolved, fixed or not, by resolving its review thread or
  dismissing its code-scanning alert with the reason.
- CodeQL runs only on a new head, so push one to start them (architect,
  received by 16:24:23 EST on 2026-11-12).
- **Billing exception.** CodeQL that never started because of GitHub billing
  counts as disabled for budget, and condition 6 is then met for the check.
  Its runs on the head must exist and show a billing or spending-limit
  failure ("The job was not started because recent account payments have
  failed or your spending limit needs to be increased"); a check that ran and
  failed still counts. Such a check isn't a failure, a blocker or a freeze or
  readiness gate, and it isn't raised to the product owner (received by
  18:18:02 EST on 2026-11-11: "Ignore GitHub billing issues. If CodeQL doesn't
  run due to billing, ignore.").

## Reviewer-form checks (condition 5)

The hourly [completed-work review](../../.claude/scheduled-jobs.md) uses the
`delivery-review` stage target in [project.json](../project.json). Its checklist
is the issue's written criteria and the delivery gates in `AGENTS.md`. Use the
`qa-analyst` agent's QA report form.

## Delivery check (condition 7)

This project's configured delivery check is
`.claude/scripts/delivery-check.sh <pr>`, with
`--red <red-sha> -- <test command>` for a behavior change
(`.claude/scripts/delivery_check.py:310`, #1481).

## Merge replay (condition 8)

Run `.process/scripts/queue-sim` from the task's work tree at its final head
and attach its output. It replays the open PRs in a scratch clone in creation
order: from `main`, it merges each earlier open PR's head, as
`git merge --no-edit` does, then this PR's head (team-orchestration step 6,
"One PR queue", and "One merge chain").

`queue-sim` is the conflict check for unmerged work: it replays open PRs by
design. The Codex train's replay is `.process/scripts/merge-replay`, which
applies only merges that landed on `main` and never an open PR (see
[branching-and-queue.md](../workflows/branching-and-queue.md) rule 4); condition
8 is `queue-sim`.

## Closing exactly the child task (condition 9)

- PRs open with `.claude/scripts/open-pr.sh`. It refuses a body that neither
  closes nor refers to the task (`reference_refusal`, `open_pr.py:112`), a task
  that is closed or has sub-issues (`task_refusal`, `open_pr.py:96`), a closing
  keyword for another repository's issue or for one issue twice
  (`closing_refusal`, `.claude/scripts/set_status.py:235`), and one for any
  other issue that isn't an open Task without the `question` label and
  sub-issues (`extra_refusal`, `open_pr.py:123`, via `extras_refusal`,
  `open_pr.py:138`), all checked in `open_pr` (`open_pr.py:366`) (#1418).
- The tracker's closing list is the PR's `closingIssuesReferences`
  (`gh pr view <n> --json closingIssuesReferences`).

Source: `.claude/skills/team-orchestration/SKILL.md` step 10 and
`.claude/skills/backlog-management/SKILL.md` "Status", before #1750.
