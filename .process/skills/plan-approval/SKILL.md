---
name: plan-approval
description: Review a proposed plan against its written acceptance criteria and recorded findings.
---

# Plan approval

Check the exit status of every `plan-review submit` or `plan-review revise` before preparing another revision. On exit 5, stop automatic review immediately. Leave the issue in Needs Review for human review. The Director owns the handoff.

On exit 4, preserve the unavailable verdict and send the evidence to the Director. Development stays gated. On a completed rejection within the remaining review allowance, correct the cited criterion gap or remove the identified extra step. Run `plan-review revise <n> <plan.md>` once and check its exit status. Begin development only when `plan-review gate <n>` exits 0.

Identify each written acceptance criterion and the observable result the proposed work will deliver. Require the plan to include only steps necessary to implement or verify a named criterion and applicable delivery gate. Check unresolved findings against their original evidence. The project's registered plan reviewer approves scoped coverage or returns the exact missing outcome or extra step to remove. Submit through the project's managed review route. Record one receipt per delivery, observe all earlier stop conditions, and stop at the independent stage ceiling. Route unrelated findings to the architect for asynchronous backlog filing.

The author names the deliverable, real prerequisites and observable pass and refusal conditions for each applicable criterion. Define each shared operation or check once, then cite it at its callers. For a generated inventory, cite the source pin, generator and coverage comparison. Keep the explicit file list in the Scope section. If independent outcomes cannot be reviewed as one change, return them to the architect for decomposition before another submission.

When a written criterion requires an operational probe, register its `process-probes` contract using the worker guide. The reviewer checks which public operation creates the observable state, which fixture owns it, and when QA can measure it. A helper or early refusal that never reaches the required window leaves that criterion open.

The reviewer uses `review-input.json` as a line index into the submitted plan. Follow each cited shared definition. An admitted success case needs its documented prerequisites. An expected refusal must demonstrate the intended reason. Evaluate links and selectors from the locations the criterion supports. When feasibility depends on a platform API, check the supported interface and a minimal observation of the disputed behavior. A shared check can satisfy several criteria. Inventory length, personal preferences and formatting alone are insufficient grounds for rejection.

A plan drafted under the Plan contents headings ends with a `## Plan contents` section of three labelled lines: `File types:`, `Breaks:` and `Fact-checks:`. The reviewer rejects a plan that lacks one, with a `criterion-gap` finding for each missing element in one review. It checks presence and plausibility against the plan's own Scope list and never invents a requirement.

When changing a rule that already has an enumerated expected output shared by a producer, renderer and consumer, copy the expected entry names from the approved source into a single fenced `process-review-contract` JSON block. Its `expected` array holds those names. Its `producer`, `rendered` and `consumer` objects each map those names to their proposed rule values. Cite the source of each representation. The broker retains the reference set in the signed journal and checks revisions before dispatch. The reviewer verifies the claimed values against their cited sources.

For approval submit `process-worker settle approved`. For a revision collect all findings in one JSON file with `kind` set to `plan-findings` and a `findings` array. Each entry has exactly four string fields.

- A missing outcome uses `kind` = `criterion-gap`, `criterion` copied verbatim from `criteria.json`, `expected`, and `observed`.
- Work outside the written scope uses `kind` = `extra-step`, `step` copied verbatim from `review-steps.json`, `expected`, and `observed`.

State the required result in `expected`. In `observed`, identify the plan location, the concrete discrepancy and the smallest check that demonstrates it. Submit the file with `process-worker settle revision-required <finding.json>`. On a later approval, submit the resolution file requested in the grant.

When revising, identify the changed assumption for each original reference and correct every affected caller. On a subsequent rejection, include an `origins` array in the finding file in the same order as `findings`. Use the original reference for a persisting counterexample, `introduced` for a gap caused by the revision, or `missed` for a preexisting gap first found now. Cite the plan versions and the observation supporting that classification. Each new finding must still prevent a written outcome or its verification.

If the revision fixes one counterexample while another persists, include `resolutions` with a separate `{reference,evidence}` for each verified fix. State the observation that cleared it. The signed verdict preserves the original finding and its resolution if the Director subsequently splits the work.
