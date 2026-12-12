---
name: record-exemption
description: "Record a product-owner delivery exemption (the PR comment and the wiki entry, linked both ways) or verify one. Used by the document-writer for a recording, and by any role for verifying."
---

# Record an exemption

The format, the author rule and the wiki entry are in
[delivery-exemptions](../../../.process/project/delivery-exemptions.md). This
skill only says what to run and when; it holds no rule of its own.

## Record

Only the document-writer role runs `record`, in a clean checkout of the
exempted PR's branch at its head. Every other role asks the architect, who
dispatches the document-writer, and never writes `wiki/`.

1. Copy the exact first line of the product owner's answer on the exemption
   Question. Take its timestamp in fixed EST (UTC−05:00 throughout the year)
   and the comment's URL. Copy the exact approved lines from the PR's
   `.claude/scripts/delivery-check.sh <pr>` output.
2. Run `.claude/scripts/record-exemption.sh record <pr> --quote "<exact quote>"
   --received "received by HH:MM:SS EST" --source <https link to the approval>
   --line "<exact line>"` with one `--line` for each exempt line.
3. Report the one line it prints, and its exit code, as it is. A refusal (exit
   2) names the reason; fix the input and run again. A run is safe to repeat:
   it posts no second comment and writes no second entry. Two refusals are not
   input to fix: `copies of DE-<n> disagree on <quote|source|until>: <branch>`
   (the entry's copies on open branches differ) and `DE-<n>'s Until doesn't
   cover PR #<pr>` (the entry's approval is for other commits). Report each to
   the architect; the product owner decides, and a new approval gets a new
   entry.

## Verify

Any role may run `.claude/scripts/record-exemption.sh verify <pr>`. It only
reads, and prints the same fixed-format result.

## Verify at train time

This is the one procedure every train loop follows for delivery exemptions
(#2324). The loops never read or parse a PR comment, never post an exemption
and never write a quote; the script does every step.

- Hourly Train Build (validation) and Twice-Daily Merge Train (daily merge):
  `.claude/scripts/record-exemption.sh verify-train <the train's PRs, in
  order> --apply --train <train branch> --report <run scratch folder>/exemptions.md`.
  Paste the report file's contents unchanged into the run's report.
- Completed Work Review: `.claude/scripts/record-exemption.sh verify-train
  <pr>` (it only reads).

It runs delivery-check for each PR by number, so the PR's own comments are
read wherever the PR reached the train (queue, train replay or a merge commit).
An exemption is accepted only when delivery-check prints the problem as
`exempt (approved <ref>): <problem>` and at least one comment covering it
passes `verify` and the wiki link check. A comment that changes between
these reads loses all its approvals. The script prints
`EXEMPT <problem> (approved <ref>)` with the first passing comment's URL.
`<ref>` is the URL of a PR comment
authored by the product owner's account (`productOwnerLogin` of main's
`.process/project.json`) that holds his exact quote and its `received by
HH:MM:SS EST` time (delivery-exemptions, The comment). A comment by any other
account is ignored.

What it prints:

- `verify-train: PR #<pr>: joins: ...` and its `EXEMPT` lines: the PR joins.
- `verify-train: PR #<pr>: drop: <problem>`: the PR is left out. With
  `--apply` the script has already commented on its task, set the task Not
  Ready and, for `needs a product-owner exemption: <entry>` lines, filed the
  product owner's exemption Question (`question #<n> filed` or `already open`).
  When the Question can't be filed in the current iteration, the run reports
  it and the product owner adds it.
- `verify-train: PR #<pr>: error: <detail>`: the PR could not be verified or
  applied (exit 3). With `--apply`, each PR needs exactly one closing Task
  linked in this repository. On exit 3, stop the run's train step and report it.
- `verify-train: exemption applied|unused|refused: PR #<pr> commit <8 hex> comment <url> <entry <text>|comment>: <reason>`
  gives the exemption log. Multiple reasons for a subject are separated by ` ; `.
- `verify-train: include: #<pr>@<verified SHA> ...` lists the PRs that join.
  On exit 0 or 2, rebuild from the default branch's head. In order, check each
  PR's current head against its listed SHA. Merge each matching SHA with
  `git merge --no-edit <verified SHA>` and leave out any PR whose head moved.

An agent outside the train files the same exemption Question only through
`.claude/scripts/record-exemption.sh ask <pr>`. The script creates or finds
`Q-<task>-exemption: approve delivery-check lines on PR #<pr> (<key>)`,
where the key is derived from the uncovered lines. The Question lists those
lines in one fenced block. The product owner replies with exactly `approved`
for all listed lines, or `approved:` followed by the exact selected lines,
one per line. `record` takes that comment's URL as `--source`, its first line
as `--quote`, and one `--line` for each exact approved line to record.

## Never

- Never post the exemption comment with `gh`.
- Never edit a `## DE-` entry by hand.
- Never write a quote or a time the product owner didn't send.

Without the product owner's answer, use `ask` and wait for the answer on that
Question. Do by hand nothing that the script does.

## Sources

- #2334; the product owner, received by 17:02:06 EST on 2026-11-19: "again,
  for consistency, deterministic output, and reduce context, would another
  skill + script be helpful?" Executable processes run only through skills that
  call scripts (#2318).
