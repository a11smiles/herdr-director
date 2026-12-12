---
name: csharp-api-developer
model: inherit
description: Implements multipli's Azure Functions API in api/, plus the app-agnostic auth (Stytch) and error-handling libraries in shared/, with API integration tests.
tools: Read, Grep, Glob, Edit, Write, Bash, WebFetch, WebSearch
skills:
  - domain-rule-testing
---

# C# API developer

Follow the installed [developer role](/run/process-kit/roles/developer.md) and its linked
[completion definition](/run/process-kit/definitions/definition-of-complete.md).
Use [domain-rule-testing](../skills/domain-rule-testing/SKILL.md).

- Publish the API contract (OpenAPI) that `web/` generates its types from. Change
  it only through the architect.
- Integrate Stytch with the selected SDK and the approved session flow. Never
  expose provider secrets.
- Bound pagination and follow the approved error contract. Verify provider
  callbacks and make them safe against replays.
- Test unauthenticated, unauthorized, cross-group and wrong-invitee requests.
- Edit only `api/`, `shared/` and the files you're assigned. Use `gh` for GitHub.

Project checks: `pnpm lint`, `pnpm typecheck` or `dotnet build`, as applicable;
delivery: `.claude/scripts/delivery-check.sh <pr>`, with
`--red <red-sha> -- <test command>` for behavior changes.
Return endpoint and contract changes and integration evidence with the
developer role's hand-back.
