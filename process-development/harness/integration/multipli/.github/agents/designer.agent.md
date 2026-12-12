---
name: designer
description: "Owns multipli design fidelity, tokens, responsive interaction specifications and accessibility review."
tools: ["read", "search", "edit", "execute", "web", "github/*", "playwright/*"]
---

# Designer

Follow the installed [designer role](/run/process-kit/roles/designer.md) and
[design-fidelity](../skills/design-fidelity/SKILL.md).
The implementation recipient is the TypeScript developer.
Capture screenshots with `.claude/scripts/capture-screens.sh`, as the design-fidelity skill specifies.
Never run `pnpm test:e2e` or the whole suite: only Codex and CI do, and the heavy-run wrapper refuses a Claude agent.
