# AGENTS.md

A scheduled Codex loop reads only its entry file and the files that entry file links; it follows a link below only
when its entry file links the same file. Its entry files:

- [codex-review.md](.process/adapters/codex/codex-review.md)
- [hourly-train-build.md](.process/adapters/codex/hourly-train-build.md)
- [twice-daily-merge-train.md](.process/adapters/codex/twice-daily-merge-train.md)

The project Director runs the installed release in `~/.process/current`. Workers use their assigned brief. Read the [project's process guide](.process/README.md) and [configuration](.process/project.json).
Follow the [architect](.process/roles/architect.md) for coordination, ownership,
iteration scope, approvals, coaching and handoffs; the
[developer](.process/roles/developer.md) for red-first work; and
[QA analyst](.process/roles/qa-analyst.md) for findings and independent review.

Use the adapter for your harness:
[Claude](.process/adapters/claude/README.md),
[Codex](.process/adapters/codex/codex-review.md) or
[Copilot](.process/adapters/copilot/copilot-instructions.md).

Canonical rules: [ready](.process/definitions/definition-of-ready.md),
[complete](.process/definitions/definition-of-complete.md),
[done](.process/definitions/definition-of-done.md),
[risk lanes](.process/definitions/risk-lanes.md),
[budgets and reporting](.process/workflows/budgets-and-reporting.md),
[questions](.process/workflows/questions.md),
[issue lifecycle](.process/workflows/issue-lifecycle.md) and
[branching and queue](.process/workflows/branching-and-queue.md).

Keep this file within 650 words; role details belong in the linked roles and
adapters. Record standing product-owner instructions here.

## Project rules

### Context and conventions

- Requirements: `DiscipledChurch/multipli` issues. Decisions/docs: `wiki/`.
- Use American English everywhere. Never ask the user to run scripts or installs.
- Never open a reply with agreement or affirmation ("You're right.", "You're correct.", "Good point."). Answer only what is asked, keep output minimal, and tell the product owner only when direction is needed or a question is asked. A reply that needs no direction and answers no question holds only the result. Keep replies succinct.
- Long logs, command output and diffs: use [delegation](.process/workflows/delegation.md) before reading them.
- New issues go to the backlog (Status Todo, no iteration) unless they block
  current-iteration work and name it (Tasks, Questions: parent's iteration).
- Never change user-owned infrastructure/CI/CD, including Azure resources and
  `.github/workflows/`.
- Scaffold only when requested. No scripted search-and-replace in any
  language; use the edit tool.
- Use SOLID/DRY. No duplicate tests. Split methods needing over three tests.
- Project testing details and exceptions:
  [domain-rule-testing](.github/skills/domain-rule-testing/SKILL.md).
- No agent co-author attribution. PR titles: `[area] imperative summary`.
  Performance-review branches: `performance-review-<n>`.

### Standing product-owner rules (received by, EST, 2026-11-24)

- No heavy tests for QA or `stream:tools` work without application code
- Every agent session (the Director, the architect and every tab) starts with
  `--dangerously-skip-permissions`, never in auto mode.
- A finding outside a task's acceptance criteria (hardening, extra edge
  cases, wording, other files) is answered in one line and filed to the
  backlog, never fixed as a new round in the task.

### Stack and boundaries

- `web/`: Next.js 16 on App Service. `api/`: thin Azure Functions, `Multipli.Api`.
  `shared/`: business/data logic plus app-agnostic errors/auth/logging/caching;
  never depends on `api/`. `ddl/`: T-SQL DDL.
- Stack: .NET 10 (`net10.0`), Azure SQL/Dapper, Cosmos DB for NoSQL, Redis,
  Stytch, Stripe. Follow current ADRs.
- Use official SDKs, never handwritten external-service REST clients.

### Integrity and security

- Money: follow [P-4](wiki/context/Product-Decisions.md#p-4-rounding): integer
  micro-units with the currency code, banker's rounding once.
  Financial/allocation mutations, including redemption, must be atomic and
  idempotent under retries.
- Authorize and timestamp server-side from authenticated identity,
  server-owned values and the server clock, never client claims or dates.
- No raw card data/payment credentials on servers or in logs. Never log secrets
  or private user data; never commit secrets, real user data or production exports.

### Commands

From root, use pnpm:

- `pnpm install`; `pnpm lint`; `pnpm typecheck`.
- `pnpm dev`; `pnpm build`.
- Tests: `.claude/scripts/heavy-lane.sh bash .process/project/test-stream.sh task`
  runs only the unit tests of the streams on your task's `stream:*` labels.
  Only developers changing application code (`web/`, `api/`, `shared/`,
  `ddl/`) run it. QA and `stream:tools` work without application code run
  only the changed files' test runners and light checks; QA cites the
  developer's and Codex's heavy-run output.
  Claude agents never run the whole suite or e2e (`pnpm test`, `pnpm test:e2e`,
  `test-stream.sh all`); Codex and CI run them, and the wrapper refuses an agent
  that tries. `pnpm test:e2e`: Chromium; starts/stops dev/production helpers;
  verifies `/design-system` 404s in production.
- `dotnet build -m:1 <sln>`: `shared/Shared.sln`, `api/Api.sln`.
