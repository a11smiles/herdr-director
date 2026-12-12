---
name: architecture-scaffolding
description: "Propose and scaffold the initial multipli production project from the handoff and its prototype. Use only when scaffolding is requested."
---

# Architecture and scaffolding

Owner: application architect. Having this skill doesn't mean you're authorized to
start the build.

The design handoff is at `~/Downloads/multipli_handoff/` (`README.md`,
`PROJECT_CONTEXT.md`, `backlog/`, `prototype/`). It's used only for this initial
scaffold. If it's missing, ask where it is. Its decisions and open questions are
already in `wiki/context/Product-Decisions.md` (P-1) and
`wiki/context/Open-Questions.md`.

1. Take stock of what's in the repository (manifests, instructions, available
   tooling) and read the handoff's `README.md` and `PROJECT_CONTEXT.md`.
2. Follow the approved stack and layout in ADR-0001 to ADR-0006 (`wiki/decisions/`).
   Stripe and Next.js 16 are selected. Propose options only for genuinely open
   choices (for example Redis hosting) and get approval before implementing them.
3. Keep the dependency direction: `web/` calls `api/`, `api/` depends on `shared/`,
   and `shared/` never depends on `api/`.
   Business rules depend only on interfaces they define. Leave room for
   content types beyond studies without building speculative abstractions.
4. Get the decisions needed to proceed and have the document writer record them.
5. List infrastructure and CI/CD prerequisites for the user, who owns them.
6. Agree on contracts before parallel work: authenticated identity, errors,
   entitlements, money, pagination and migration ownership.
7. Scaffold with the selected ecosystem's tools and pinned configuration. Create
   the Next.js app in `web/` and add it, plus `eslint-config-next`, to the existing
   `web/package.json`, `web/eslint.config.js`, `web/stylelint.config.js` and
   `web/tsconfig.json`; extend the root `.jscpd.json`. Extend these files rather
   than replacing them, and don't relax their rules without
   a decision record. For C#, enable nullable reference types, .NET analyzers
   (`AnalysisLevel` `latest-recommended`) with `TreatWarningsAsErrors`, and the
   CA1502 complexity and CA1506 coupling rules. Add the test command to `pnpm`, and
   tell the user it needs to run in CI so a failing or skipped test blocks the merge.
8. Build the initial screens from `prototype/multipli.dc.html` (see "Using the
   prototype" below).
9. Verify the smallest working vertical slice. Record the actual build, lint, test
   and run commands under "Commands" in `AGENTS.md`.

## Using the prototype

The prototype is a one-time design reference for the initial scaffold. Once the
scaffold exists, the production tokens and components replace it.

- Turn the design system in `PROJECT_CONTEXT.md` §7 and MP-001 (the `--mp-*` colors,
  typography, shape and elevation) and the prototype's radii and shadows into
  central token definitions. Don't copy inline values.
- Copy the prototype's text verbatim, and keep every state it shows (loading, empty,
  error, success) and every interaction.
- Never copy `support.js`, its permissive OTP login, fake payments, sample users or
  test-card hints.
- Where the prototype takes a shortcut that conflicts with a backlog business rule,
  the business rule wins.
- Obtain current content requirements from [#7](https://github.com/DiscipledChurch/multipli/issues/7),
  rather than treating handoff seed examples as new requirements. Put authorized
  seed scripts in `ddl/`.

Output: approved decisions, scaffold boundaries, contracts, verified commands and
remaining prerequisites. Make no claims of production readiness.
