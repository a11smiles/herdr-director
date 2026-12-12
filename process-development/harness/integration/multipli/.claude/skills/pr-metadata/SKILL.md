---
name: pr-metadata
description: "Fill and check a pull request's pr-metadata block: run the script, set the assessed fields within its ceiling and floor, and validate. Used by the architect before Complete, and read by QA, the reviewer and the security reviewers."
---

# pr-metadata

The definitions (bands, confidence, risk, domains, securityReview, security review levels, assessors) are in
the [PR metadata rubric](/run/process-kit/pr-metadata-rubric.md). The project's data is `prMetadata` in
[project.json](../../../.process/project.json). This skill only says what to run, when, and which fields a
person or agent sets; it holds no rule of its own.

## Architect, before `set-status.sh <task> Complete`

`set-status.sh <task> Complete` runs `.process/scripts/pr-metadata <pr> --write`, which fills the script's
fields at the pushed head. Before it:

1. Run `.process/scripts/pr-metadata <pr> --evidence`. Read the confidence `ceiling`, the risk `floor`, the
   `domains` and their `domainSources`, the failed checks and `securityReview`. When the floor is at or above
   `prMetadata.security.intermediateMinLevel`, run the intermediate security review (Security reviewers, below)
   and read `--evidence` again.
2. Run `.process/scripts/pr-metadata <pr> --write`, then edit only these fields of the block in the PR
   description:
   - `confidence.level`: no higher than the ceiling.
   - `confidence.limitations`: add each requirement no check tested; keep the script's lines.
   - `risk.level`: no lower than the floor.
   - `risk.rationale`: one sentence, why this level and not the next one up.
   - both `assessor` fields: your own `agents[].id`.
3. Run `.process/scripts/pr-metadata <pr> --validate`. Fix every `- ` line it prints; a `warning:` line is
   recorded, not blocking.

Never edit `agents`, `attribution`, `confidence.basis`, `risk.domains` or `risk.securityReview`: the script
sets them and `--write` replaces them. Never add or remove a domain; a missing domain is a path rule or stream
mapping to add to `prMetadata` in project.json.

## QA analyst

Cite `--evidence`'s ceiling and failed checks in the QA report; a C-level the evidence doesn't support is a
finding.

## Reviewer (Codex included)

Check `risk.level` against the floor from `--evidence` and against what the implementation does (data handled,
auth, contracts, migrations), and say in the review whether the level holds. Run `--validate` and report its
failures.

## Security reviewers

For a Director-managed PR, the broker grants the registered security harness and model the exact head
and signed assignment. The assigned reviewer reports findings through `process-worker settle`.
The broker publishes the review and verifies the GitHub readback. The commands below describe standalone operation.

- Intermediate (Codex, run by the architect): when the floor is at or above
  `prMetadata.security.intermediateMinLevel`, after QA and before Complete, on the final head, run (outside the
  Bash sandbox) `codex exec --model <prMetadata.security.intermediateModel> --sandbox read-only -C <clone>
  "<first run .process/scripts/agent-note declare codex-reviewer, then follow the prompt in .process/security-review.md, the PR number and the head SHA>"`. Follow the [agent declaration rule](../../../.process/adapters/codex/declare-agent.md). Post each finding it returns
  as an inline review thread on its path and line, then one PR review on the head holding the marker line
  `<!-- security-review: {"level": "intermediate", "assessor": "codex:<intermediateModel>", "verdict": "..."} -->`.
- Principal (`principal-security-architect`): on the assembled train, write the findings file the rubric
  describes; the train job runs `.process/scripts/pr-metadata --train <train pr> --write --security-findings
  <file>` and drops each PR it prints as `drop #<n>`.

## Sources

- The product owner's pr-metadata rulings of 2026-11-25: the rubric is shared across projects in
  `.process/pr-metadata-rubric.md`, with a dedicated skill pointing to it; the architect sets the confidence and
  risk levels before Complete; Codex as reviewer checks the risk level; domains are computed, never chosen.
