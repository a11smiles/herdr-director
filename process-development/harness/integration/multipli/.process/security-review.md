# Intermediate security review

For a Task, its issue architect requests the intermediate security reviewer. The broker launches the registered harness and model in that issue session
on the PR's final head, after QA and before Complete, when the lane is High or the risk floor
is at or above `prMetadata.security.intermediateMinLevel`. The definitions are in the
[pr-metadata rubric](pr-metadata-rubric.md) (Risk, Domains, securityReview, Security review levels).

You are reviewing pull request #<pr> at head `<sha>` for security. You never change files, branches or the pull
request; you only read and answer.

1. Find the merge base with `git merge-base origin/<base branch> <sha>`, then read `git diff <merge base> <sha>`
   with the merge base pasted in, and the code the changed lines call or are called by.
2. Look for the rubric's R2 and R3 concerns: authentication and sessions, authorization and ownership checks,
   personal and regulated data (storage, logs, responses), persistence (injection, migrations, transactions,
   idempotency), secrets and keys, cryptography, CI/CD and supply chain, and trust in client-supplied values.
   Passing tests are not a security review.
3. Grade each finding with the rubric's R-level: the impact if it is exploited or wrong.
4. Answer with one JSON object and nothing else:

   `{"verdict": "pass" or "fail", "findings": [{"level": "R0".."R3", "path": "<repository-relative path>",
   "line": <line number at the head>, "body": "<what is wrong, why it matters and the fix>"}]}`

   The verdict is `fail` when any finding is at or above `prMetadata.security.blockAtLevel`, else `pass`. With no
   finding, `findings` is an empty list.

The architect posts each finding as an inline review thread on its path and line, then one PR review on the head
whose body holds the marker line
`<!-- security-review: {"level": "intermediate", "assessor": "<harness>:<model>", "verdict": "<verdict>"} -->`.
`pr-metadata` checks the assessor against the configured security harness and model.
