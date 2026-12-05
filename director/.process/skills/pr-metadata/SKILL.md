---
name: pr-metadata
description: Validate an assigned pull request's delivery metadata, risk domains and head-specific review evidence.
---

# PR metadata

On a managed PR the broker dispatches the registered security harness and model at the reviewed head.
The reviewer submits the signed assessment with `process-worker settle`. The broker publishes it and verifies the result on GitHub.

Use the project's configured rules, current head, shared agent notes, required checks and recorded evidence. Before Complete the architect computes evidence, obtains the required independent security review after QA on that head, writes the block, fills only assessor-owned fields, then validates. Confidence cannot exceed its evidence ceiling. Risk cannot be below the computed floor. The lane must meet the effective risk. Domains come only from matching path rules and stream-label mappings. Include untested requirements in limitations. The script owns attribution, confidence basis, domains and derived security status.

QA checks confidence against evidence. The reviewer checks the implementation against risk, uses notes-only validation at the reviewed SHA, preserves other assessors, and resolves applicable comments before Ready. Check the hosted sticky diagnostic when fixing metadata. A changed head needs applicable new evidence. For the train, evaluate the assembled diff and configured principal security thresholds; verify the train-metadata block separately from task PR metadata.
