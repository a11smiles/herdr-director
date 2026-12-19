# pr-metadata rubric

The definitions behind every value in a pull request's `<!-- pr-metadata: {...} -->` block. The block's shape is
fixed: this rubric defines what goes in it, `scripts/pr-metadata` computes everything it can, and the project's
data (paths, checks, authors, thresholds) is in `project.json` under `prMetadata`. The pr-metadata skill
says who runs what, and when.

## Who sets what

| Field | Set by |
| --- | --- |
| `agents`, `attribution.*` | the script, from the agent git notes (`refs/notes/agent`), `agentAuthors` and `git blame` |
| `confidence.basis` | the script: "<label> passed" for each required check that passed on the head |
| `confidence.limitations` | the script's "<label> not run" and "<label> failed" lines, plus the assessor's untested requirements |
| `confidence.level` | the QA analyst's approving verdict, lowered by the process to the script's ceiling |
| `risk.domains` | the script only: never added or removed by an agent or a person |
| `risk.securityReview` | the script, from security evidence on the head |
| `risk.level` | the script's floor from the risk matrix, never `unknown`; the conformance reviewer's approving verdict confirms it or raises it, never lowers it |
| `risk.rationale` | the conformance reviewer: one sentence saying why this level and not the next one up |
| both `assessor` fields | the `agents[].id` of the role that approved (the conformance reviewer for risk, the QA analyst for confidence), or `human:@<github-handle>` for a person |

The process writes the assessed fields at publication from those recorded verdicts (`pr-metadata <pr> --assess
<file> --write`) and raises the body's `Lane:` line when the written risk needs a higher lane. An approval recorded
before its verdict field existed takes the matrix floor, with the rationale "matrix floor; reviewer verdict
predates the risk field", and the ceiling, under the roles that approved. No agent edits the block by hand.

Run `pr-metadata <pr> --evidence` for the ceiling, the floor and their sources; `--write` fills the script's
fields; `--validate` checks the whole block.

## Contribution bands

The agent-authored share of the retained changed lines within `contributionScope`: lines the PR adds that still
blame to one of its commits at the head. An agent line's commit has an agent note or an author matching
`agentAuthors`; every other line of the PR is human.

- `0%`: none
- `1-24%`
- `25-49%`
- `50-74%`
- `75-99%`
- `100%`: all
- `unknown`: history can't support an estimate (no agent signal while attribution isn't enforced, or no
  retained line)

Exactly 0 is `0%` and exactly 1.0 is `100%`; any other share is floored into its band. `limitations` always
holds "Excludes deleted lines and discarded drafts", names each excluded file, and says "History appears
squashed or rebased" when one commit holds at least `squash.minShare` of the retained lines and at least
`squash.minLines` of them.

## Confidence: does the change meet its requirements?

- `C0`: not verified, or any required check failed
- `C1`: builds; static checks (lint, typecheck) pass; no tests exercise the change
- `C2`: the existing suite passes; no test specifically targets the changed behavior
- `C3`: new or updated tests targeting the changed behavior pass, plus static checks
- `C4`: C3, plus the full suite including integration and e2e passes, plus acceptance criteria verified by a
  person or a recorded manual check (the QA analyst's ticked criteria, each with its evidence)
- `unknown`: requirements are missing or ambiguous

Rules:

- Any failing required check caps the level at C0.
- `basis` lists only checks that ran against the head SHA.
- A targeted-test check counts as targeted only when the PR adds or changes a test; otherwise it is full-suite
  evidence.
- Process, security and acceptance checks never raise the ceiling on their own.
- Without a GitHub token the Checks API can't be read: the ceiling is `unknown`.

## Risk: what is the impact if the change is wrong?

The highest match wins.

- `R0`: localized UI, copy, styling, docs or test-only. No auth, data-handling or external-contract change.
  Trivially revertible.
- `R1`: business logic in non-sensitive areas, additive API changes, non-security dependency additions,
  limited-scope configuration.
- `R2`: authentication or authorization, personal data, schema or data migrations, infrastructure as code,
  CI/CD workflows, major dependency upgrades, breaking API changes, concurrency.
- `R3`: cryptography, secrets handling, security controls, regulated data (PHI, PCI), irreversible migrations,
  release signing or supply chain.

Projects using `prMetadata.riskPaths` inherit the machine's standard path rules and add their own.
Each risk level maps domain names to paths. Separate multiple domains with a comma. A directory
object such as `{"src/api": ["login.ts", "roles.ts"]}` expands to two exact paths.
The validator also accepts existing `riskRules` lists. A check name in `requiredChecks` selects
its shared definition. A workflow can supply multiple check kinds in a `results` mapping from
kind to display label. The project installer pins these shared settings for GitHub's validator.

The floor is the highest `minLevel` of the `riskRules` matching any changed path (deleted files and rename
sources included); with none it is R0. The assessor may raise the level for behavior the paths don't show,
never lower it.

## Lanes

Each risk level needs at least one [risk lane](definitions/risk-lanes.md). The effective risk is the higher of
`risk.level` and the floor.

| Risk | Lowest lane |
| --- | --- |
| `R0` | Trivial |
| `R1` | Standard |
| `R2`, `R3` | High |

The lane comes from the PR body's `Lane:` line, or the task issue's Context, or the PR's commits. `--validate` fails
when the lane is unknown or below this table. The only fix is to raise the lane, never to lower the risk.
`set-status.sh <task> Complete` copies the task's `Lane:` line into a PR body that has none, then refuses on any
`--validate` failure.

## Domains

`risk.domains` comes from two sources only: the domains of every `riskRules` entry matching a changed path, and
`streamDomains[<label>]` for each `stream:*` label on the PR's closing task. Nobody adds or removes a domain
by judgment. A domain no rule catches is fixed by adding a path rule (or a stream mapping) to `project.json`.

- `user-interface`: screens, components, styling and copy a user sees.
- `business-logic`: domain rules and workflows that aren't security controls.
- `api-contract`: request and response shapes, routes and versioned endpoints other code depends on.
- `authentication`: proving who a user or service is: sign-in, sessions, tokens.
- `authorization`: deciding what an authenticated identity may do: grants, roles, ownership checks.
- `personal-data`: data that identifies a person: names, contact details, addresses.
- `regulated-data`: data under a legal regime: payment card data, health records.
- `persistence`: schemas, migrations, queries and data access.
- `infrastructure`: hosting, networks and infrastructure-as-code.
- `ci-cd`: build, test and release automation and the agent process that drives it.
- `dependencies`: package manifests and lockfiles.
- `cryptography`: encryption, hashing, signing and key handling.
- `secrets`: credentials, keys and the configuration files that hold them.
- `observability`: logging, metrics, tracing and alerting.
- `documentation`: docs, wikis and Markdown.
- `tests`: test code and fixtures.

## securityReview

- `completed`: on the head SHA, a dedicated security pass ran and passed (code scanning, secret scanning,
  dependency review or an agent security review count), or a person approved the PR while it carries the
  `security-reviewed` label.
- `not-performed`: neither happened. A pass on an earlier head doesn't carry over; a pass on the head of a PR
  that gets its own principal review on a train (floor at or above `security.principalMinLevel`) stands whatever the
  default branch is now, so a merge that moves the default branch doesn't ask for it again. Any other PR's pass counts
  only on the default branch head it was made on.
- `unknown`: it can't be determined.
- Passing tests never count as a security review.
- Policy: a PR with a High lane, or with a risk level at or above `security.recordAtLevel`,
  needs `completed` before Complete and merge (`--validate` fails it).

## Security review levels

Two reviews, at two points, each by a model that didn't implement the code it reviews: the principal reviewer
reads the PR's `agents[].model` values and refuses a PR its own model implemented, and the intermediate review
runs on the project's `stageTargets.security.model` (or its registered `security.intermediateModel`) independently of implementation.

- The intermediate security stage runs on the final head after QA and before Complete, only when
  the risk floor is at or above `security.intermediateMinLevel` or the PR's lane is High, with the
  [intermediate security review prompt](security-review.md). The registered broker grants the
  configured security actor a read-only assignment for the PR number and head SHA. Copy the assignment's
  `issue`, `pr`, `head` and `evidence` into the assessment. Include the verdict, findings (level, path, line
  and body) and any assigned rechecks. Settle through `process-worker settle`. The broker verifies the signed
  assessment, posts the findings in one review on that head and reads back its inline threads and marker
  `<!-- security-review: {"level": "intermediate", "assessor": "<harness>:<model>", "verdict": "pass"} -->`
  (or `"fail"`). Only a marker naming the configured security harness and model counts. Other markers are listed
  in the evidence's `ignoredReviews`. A pass is the security evidence that sets `securityReview` to `completed`; a
  fail is a failed required check (C0); none on the head is "Intermediate security review not run".
- Principal (the principal-security-architect agent, per merge train): runs on the assembled train when it holds
  a PR whose floor is at or above `security.principalMinLevel`, over those PRs' combined diff only. The train job
  dispatches the registered `principal-review` harness and independent model. The worker settles the
  assigned train assessment through its grant. The train job writes its verified findings to a file
  (`{"<pr>": {"assessor", "verdict": "pass"|"fail", "findings": [{"level": "R0".."R3", "summary"}]}}`) and runs
  `pr-metadata --train <train pr> --write --security-findings <file>`, which records them in the train's
  `train-metadata` block per PR. A finding at or above `security.blockAtLevel` drops that PR from the train like
  a failed check (`pr-metadata: drop #<n>: ...`, exit 4); findings at or above `security.recordAtLevel` and below
  it are recorded for the product owner.

## Assessors

- An agent: its `agents[].id`.
- A person: `human:@<github-handle>`.
- Risk is best assessed by a reviewer agent or a person, not the implementing agent.
