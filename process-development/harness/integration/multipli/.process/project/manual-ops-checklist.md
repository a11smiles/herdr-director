# Manual operations checklist (#2319)

Every tracked file under `.claude/skills`, `.claude/agents`, `.process/roles` and `.process/workflows` has one file
box, and every instruction that has an agent change an issue, set up the harness, run docker, choose a port or set a
variable by hand has one row: its file and line, the manual step, and the script that replaces it or the follow-up
Task. `.process/scripts/manual-ops-audit checklist <this file>` validates it against the tree, and
`.process/scripts/manual-ops-audit scan` lists the direct docker and issue-mutation commands, each covered by a Task.
A box is ticked only with `merged: <sha>` of the merged change.
The Herdr broker records the dispatch intent and the worker's result against one receipt. The project commands below cover the remaining documented operations.
## Agents

- [ ] `.claude/agents/application-architect.md` (17 lines) - no manual step - checked by `.process/scripts/manual-ops-audit`
- [ ] `.claude/agents/business-analyst.md` (25 lines)
- [ ] `.claude/agents/business-analyst.md:22` - create, edit, comment on, label, link and close issues by hand with `gh` - script: `.claude/scripts/edit-issue.sh` (skill `backlog-management`)
- [ ] `.claude/agents/csharp-api-developer.md` (29 lines) - no manual step - checked by `.process/scripts/manual-ops-audit`
- [ ] `.claude/agents/csharp-business-developer.md` (27 lines) - no manual step - checked by `.process/scripts/manual-ops-audit`
- [ ] `.claude/agents/designer.md` (16 lines)
- [ ] `.claude/agents/designer.md:15` - capture screenshots with a scratch Playwright script, server, port and process by hand - script: `.claude/scripts/capture-screens.sh` (skill `design-fidelity`)
- [ ] `.claude/agents/director.md` (15 lines) - no manual step - checked by `.process/scripts/manual-ops-audit`
- [ ] `.claude/agents/document-writer.md` (14 lines) - no manual step - checked by `.process/scripts/manual-ops-audit`
- [ ] `.claude/agents/performance-coach.md` (23 lines) - no manual step - checked by `.process/scripts/manual-ops-audit`
- [ ] `.claude/agents/principal-security-architect.md` (25 lines)
- [ ] `.claude/agents/principal-security-architect.md:24` - record combined security findings on the train pull request - script: `.process/scripts/pr-metadata` (skill `pr-metadata`)
- [ ] `.claude/agents/project-manager.md` (18 lines) - no manual step - checked by `.process/scripts/manual-ops-audit`
- [ ] `.claude/agents/qa-analyst.md` (18 lines) - no manual step - checked by `.process/scripts/manual-ops-audit`
- [ ] `.claude/agents/reviewer.md` (27 lines)
- [ ] `.claude/agents/reviewer.md:25` - set Ready or Not Ready and post its comment in a standalone review - script: `.process/adapters/codex/scripts/set-verdict` (skill `backlog-management`)
- [ ] `.claude/agents/reviewer.md:23` - post a standalone issue comment - script: `.claude/scripts/edit-issue.sh` (skill `backlog-management`)
- [ ] `.claude/agents/sql-developer.md` (24 lines) - no manual step - checked by `.process/scripts/manual-ops-audit`
- [ ] `.claude/agents/typescript-developer.md` (37 lines) - no manual step - checked by `.process/scripts/manual-ops-audit`

## Skills

- [ ] `.claude/skills/architecture-scaffolding/SKILL.md` (63 lines) - no manual step - checked by `.process/scripts/manual-ops-audit`
- [ ] `.claude/skills/backlog-management/SKILL.md` (27 lines)
- [ ] `.claude/skills/backlog-management/SKILL.md:20` - create, edit, comment on, label, link, close and reopen issues by typed `gh` commands - script: `.claude/scripts/edit-issue.sh` (skill `backlog-management`)
- [ ] `.claude/skills/backlog-management/SKILL.md:22` - add an issue to the project and set its Status by typed `gh project` commands - script: `.claude/scripts/set-status.sh` (skill `backlog-management`)
- [ ] `.claude/skills/database-migrations/SKILL.md` (27 lines) - no manual step - checked by `.process/scripts/manual-ops-audit`
- [ ] `.claude/skills/decision-recording/SKILL.md` (11 lines) - no manual step - checked by `.process/scripts/manual-ops-audit`
- [ ] `.claude/skills/design-fidelity/SKILL.md` (39 lines)
- [ ] `.claude/skills/design-fidelity/SKILL.md:15` - capture screenshots from a scratchpad copy on your own ports, save `$!` and stop that PID - script: `.claude/scripts/capture-screens.sh` (skill `design-fidelity`)
- [ ] `.claude/skills/domain-rule-testing/SKILL.md` (258 lines)
- [ ] `.claude/skills/domain-rule-testing/SKILL.md:62` - rebuild a source-replaced scratch tree and prove the binary is the code under test - script: `.claude/scripts/mutant-workspace.sh` (skill `domain-rule-testing`)
- [ ] `.claude/skills/domain-rule-testing/SKILL.md:120` - export tracked files, overlay the changed files and run `dup:check` - script: `.claude/scripts/export-tree.sh` (skill `domain-rule-testing`)
- [ ] `.claude/skills/domain-rule-testing/SKILL.md:189` - make scratch mutant copies, edit, diff, restore and compare - script: `.claude/scripts/mutant-workspace.sh` (skill `domain-rule-testing`)
- [ ] `.claude/skills/domain-rule-testing/SKILL.md:251` - run docker, choose ports and set harness variables by hand - script: `.process/project/test-environment` (skill `test-environment`)
- [ ] `.claude/skills/domain-rule-testing/SKILL.md:247` - start and check the SQL container by hand - script: `.claude/scripts/preflight.sh` (skill `test-environment`)
- [ ] `.claude/skills/plan-approval/SKILL.md` (26 lines) - no manual step - checked by `.process/scripts/manual-ops-audit`
- [ ] `.claude/skills/plan-tracking/SKILL.md` (32 lines)
- [ ] `.claude/skills/plan-tracking/SKILL.md:12` - publish the approved plan's steps to the harness - script: `.process/scripts/plan-tab` (skill `plan-tracking`)
- [ ] `.claude/skills/pr-metadata/SKILL.md` (67 lines)
- [ ] `.claude/skills/pr-metadata/SKILL.md:15` - write the pull request's current delivery metadata - script: `.process/scripts/pr-metadata` (skill `pr-metadata`)
- [ ] `.claude/skills/provenance-check/SKILL.md` (30 lines) - no manual step - checked by `.process/scripts/manual-ops-audit`
- [ ] `.claude/skills/questions/SKILL.md` (14 lines) - no manual step - checked by `.process/scripts/manual-ops-audit`
- [ ] `.claude/skills/record-exemption/SKILL.md` (107 lines)
- [ ] `.claude/skills/record-exemption/SKILL.md:20` - take the exact delivery-check lines covered by the owner's approval - script: `.claude/scripts/delivery-check.sh` (skill `record-exemption`)
- [ ] `.claude/skills/requirement-selection/SKILL.md` (36 lines) - no manual step - checked by `.process/scripts/manual-ops-audit`
- [ ] `.claude/skills/requirements-clarification/SKILL.md` (12 lines) - no manual step - checked by `.process/scripts/manual-ops-audit`
- [ ] `.claude/skills/start-timers/SKILL.md` (9 lines) - no manual step - checked by `.process/scripts/manual-ops-audit`
- [ ] `.claude/skills/team-orchestration/SKILL.md` (29 lines)
- [ ] `.claude/skills/team-orchestration/SKILL.md:10` - look up an issue's iteration with a typed `gh api graphql` query - script: `.claude/scripts/issue-iteration.sh` (skill `team-orchestration`)
- [ ] `.claude/skills/team-orchestration/SKILL.md:10` - check Docker, the SQL servers, `jscpd` and the temp folder before a plan's checks - script: `.claude/scripts/preflight.sh` (skill `team-orchestration`)
- [ ] `.claude/skills/team-orchestration/SKILL.md:15` - stop a detached heavy run with `kill -TERM -<G>` - script: `.claude/scripts/heavy-lane.sh` (skill `team-orchestration`)
- [ ] `.claude/skills/team-orchestration/SKILL.md:17` - save non-writing roles' reports from the transcript by hand - script: `.claude/scripts/save-report.sh` (skill `team-orchestration`)
- [ ] `.claude/skills/team-orchestration/SKILL.md:19` - resume the assigned operation at the captured tracker reset time - script: `.claude/scripts/rate-limit-wakeup.sh` (skill `team-orchestration`)
- [ ] `.claude/skills/team-performance-review/SKILL.md` (184 lines)
- [ ] `.claude/skills/team-performance-review/SKILL.md:81` - stage a QA-passed hook build from a scratch worktree - script: `.claude/scripts/stage-hook-build.sh` (skill `team-performance-review`)
- [ ] `.claude/skills/test-environment/SKILL.md` (31 lines) - no manual step - checked by `.process/scripts/manual-ops-audit`

## Roles

- [ ] `.process/roles/architect.md` (35 lines) - no manual step - checked by `.process/scripts/manual-ops-audit`
- [ ] `.process/roles/business-analyst.md` (160 lines) - no manual step - checked by `.process/scripts/manual-ops-audit`
- [ ] `.process/roles/designer.md` (27 lines) - no manual step - checked by `.process/scripts/manual-ops-audit`
- [ ] `.process/roles/developer.md` (217 lines) - no manual step - checked by `.process/scripts/manual-ops-audit`
- [ ] `.process/roles/director.md` (27 lines) - no manual step - checked by `.process/scripts/manual-ops-audit`
- [ ] `.process/roles/document-writer.md` (111 lines) - no manual step - checked by `.process/scripts/manual-ops-audit`
- [ ] `.process/roles/performance-coach.md` (32 lines) - no manual step - checked by `.process/scripts/manual-ops-audit`
- [ ] `.process/roles/project-manager.md` (168 lines) - no manual step - checked by `.process/scripts/manual-ops-audit`
- [ ] `.process/roles/qa-analyst.md` (216 lines) - no manual step - checked by `.process/scripts/manual-ops-audit`
- [ ] `.process/roles/reviewer.md` (392 lines)
- [ ] `.process/roles/reviewer.md:176` - choose the reviewer's own pool, port values and container names by hand - follow-up: #2489 `op:choose-reviewer-environment`

## Workflows

- [ ] `.process/workflows/branching-and-queue.md` (130 lines) - no manual step - checked by `.process/scripts/manual-ops-audit`
- [ ] `.process/workflows/budgets-and-reporting.md` (122 lines) - no manual step - checked by `.process/scripts/manual-ops-audit`
- [ ] `.process/workflows/code-freeze.md` (137 lines) - no manual step - checked by `.process/scripts/manual-ops-audit`
- [ ] `.process/workflows/delegation.md` (47 lines) - no manual step - checked by `.process/scripts/manual-ops-audit`
- [ ] `.process/workflows/hot-files.md` (57 lines) - no manual step - checked by `.process/scripts/manual-ops-audit`
- [ ] `.process/workflows/issue-lifecycle.md` (197 lines)
- [ ] `.process/workflows/issue-lifecycle.md:45` - cascade a parent's iteration to its children and descendants by hand - follow-up: #2475 `op:iteration-cascade`
- [ ] `.process/workflows/merge-train.md` (345 lines) - no manual step - checked by `.process/scripts/manual-ops-audit`
- [ ] `.process/workflows/plan-approval.md` (142 lines) - no manual step - checked by `.process/scripts/manual-ops-audit`
- [ ] `.process/workflows/historical-archive.md` (38 lines) - no manual step - checked by `.process/scripts/manual-ops-audit`
- [ ] `.process/workflows/questions.md` (160 lines)
- [ ] `.process/workflows/questions.md:59` - set a Question's iteration to its parent's, and change it with the parent's - follow-up: #2475 `op:iteration-cascade`
- [ ] `.process/workflows/herdr-task-session.md` (24 lines) - no manual step - checked by `.process/scripts/manual-ops-audit`
- [ ] `.process/workflows/train-provenance.md` (40 lines) - no manual step - checked by `.process/scripts/manual-ops-audit`
