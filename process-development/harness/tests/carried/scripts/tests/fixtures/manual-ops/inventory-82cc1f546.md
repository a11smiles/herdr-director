### Outcome

As the product owner, I want every instruction that tells an agent to run a process by hand found and replaced by a skill-to-script path, so that no process runs manually.

### Acceptance criteria

- [ ] 1. Given every file under .claude/skills, .claude/agents, .process/roles and .process/workflows, when the audit runs, then the issue holds a checklist (one box per file or instruction) of every instruction that has an agent run an issue change, harness setup, docker, port or variable by hand.
- [ ] 2. Given each checklist entry that has a script, when it is fixed, then the instruction now points to the skill and the script and the box links the merged change.
- [ ] 3. Given each gap with no script, when the audit ends, then a follow-up Task is filed for it and linked from the checklist.
- [ ] 4. Given the audit is complete, when a search for direct docker and issue-mutation commands in those files runs, then it returns only entries covered by a follow-up Task.
- [ ] 5. Given a skill that has no script gap, when the audit ends, then its box is ticked only with a link to the merged change.
- [ ] 6. Given each checklist entry, when the audit ends, then it names the file, the line, the manual step and either the script that replaces it or the follow-up Task.
- [ ] 7. Given an earlier merge may already satisfy criteria 1 to 6, when QA validates, then the issue cites, for each, a red-first test (or recorded run) that failed before the change and passes now, and the commit merged to the train; an assertion that the rule already works does not satisfy this criterion.

The developer implements these criteria and does not tick them. QA ticks a box only after independently validating that criterion; an unticked box means not validated.

### Area

tooling

### Context

- Parent: #2280
- Lane: Standard
- Budget: 75 minutes (writing 45, QA 20, delivery 10)
- Iteration: MVP1
- Branch: `issue-2319-audit-skills-and-agent-files-for-manual-`, from the newest open PR's head, else main
- Blocked by: none
- Existing: The skill, agent, role and workflow files named in criterion 1; follows #15a's guard.
- Source: Product owner, approved list for #2280, 2026-11-19
- See also: #498 (stays open for naming new-issue.sh in instructions)

### Reviewed-source inventory publication (2026-11-19; independent final QA pending)

Source HEAD: `82cc1f5463e73459d3338c2aa71bd2a9521ed90e`; captured `2026-11-19T19:58:06.410469-05:00`. Coverage: **39 files (11 skills, 11 agents, 10 roles, seven workflows), 67 reviewed instruction/pointer rows**. BA compared all 39 recorded SHA256 values with git objects at this HEAD and all 67 literal source ranges with the preserved source: zero mismatches. Independent prebuild review also corroborated capture fidelity, not semantic completeness or acceptance. The full literal lines and file hashes remain in the supplied `inventory-source.json`; source paths and ranges below are pinned to this HEAD, not moving line numbers.

This issue now hosts the unchecked coverage/instruction checklist prepared in `inventory.md`. **Independent final QA validation is pending.** No acceptance criterion is amended or checked; no source fix, successful postchange scan, approval, merged-change link or earlier-merge satisfaction is claimed. A real existing Task link below means an already-filed operation scope, NOT implementation or merge evidence. G01-G09 are disposition keys, never Task IDs. Every unchecked row still requires its applicable final evidence; no-hit coverage is not an AC5 pass.

Classification: G = operation contract missing from inspected scripts; R = existing or partial script precedent with limits; P = pointer, already-scripted operation or nonmutating context retained to prevent false positives. A pointer may still lead to a gap. These are preparation classifications; the detailed deduplication below supersedes any implication that an entire group has no existing Task.

#### G01-G09 operation-by-operation deduplication

All 35 supplied #2280 child bodies were available for the bounded comparison; relevant literal criteria and #498 were read, with narrow open/closed searches for residual operations. Search limits and terminology mean absence of a match is not proof of global absence. No duplicate or speculative Task has been created.

| Group | Verified existing Task coverage (scope, not completion) | Residual operation / exact filing or verification blocker |
| --- | --- | --- |
| G01: issue content/comments | #498 AC1-4 covers naming new-issue.sh for issue creation in instructions and mirrors; #2312 AC1/3/5 covers creation fields/read-back/docs; #2313 AC1-8 covers creation templates; #2314 AC3/6/9 expressly covers sanctioned existing-issue body edits, validation/read-back and naming the edit script in BA/PM roles. Do not duplicate those body-update operations. | General approved issue follow-up/clarification/duplicate comments, exact-byte preservation and retry deduplication are not specified by those criteria. #2334 AC4/8 is specifically an exemption PR comment, not general issue comments; no generalized coverage inferred. Residual comment Task filing is BLOCKED by the creation constraints stated below; no actual new Task link exists. Codex verdict comments also retain G09 ownership. |
| G02: metadata/hierarchy/iterations | #2312 AC1/2/3/5/7/8 covers type, existing labels, native parent, native blockers, milestone, project and status on creation plus validation/read-back; #2335 AC3/6/10/11 covers inherited/computed iteration and read-back; #2336 AC3-10 covers capacity and inheritance; #2337 AC1-7 covers current-iteration placement/edit refusals; #2338 AC1-6 covers forward-only dependency boundaries and printed moves; #2314 AC3/6/9 covers later field edits/read-back. | Creation of a missing repository label is not applying an existing label (#2312 AC8 refuses nonexistent labels). Existing-issue ancestor/descendant iteration cascades are not established by creation placement, and #2338 AC6 excludes auditing/fixing existing cross-boundary blockers. These residual operations need exact scope/owner confirmation and canonical filing; BLOCKED by creation constraints below. No new Task for already-planned fields or placement. |
| G03: environment/fixture execution | #2310 AC1-9 covers the train/daily-merge environment variables, ports, concurrency, leases, exhaustion/reclaim and failures; #2311 AC1-8 covers SQL worker/repository deployment/readiness/reuse/failure cleanup. Link these existing Tasks rather than opening another general environment/deployment Task. | Full accepted fixture/resource provider is not established by source presence: no matrixFixture declaration at the recorded HEAD and no real-resource approval. Reviewer-specific full environment and an arbitrary item's read-only iteration lookup are not automatically the two named train/daily modes. #2317 AC1/7 is Requirement selection, not a pure arbitrary-item lookup. Precise residual interface verification remains BLOCKED with the architect/environment owner; no competing environment operator or new overlapping Task. |
| G04: screenshot lifecycle | design-fidelity plus `.claude/scripts/heavy-lane.sh pnpm test:e2e` is an existing E2E test path, not proof of an arbitrary screenshot runner. #2310 covers its named train/daily environment only. | Approved working-tree copy, owned automatic browser port, readiness, fixed widths, evidence and interruption-safe own-helper cleanup remain a bounded runner gap in inspected contracts. Narrow searches returned screen-specific acceptance work, not this runner contract. Canonical residual Task filing is BLOCKED by the creation constraints below; no actual new Task link exists. |
| G05: scheduling reconciliation | #505 covers the start-timers skill and listed PO-requested jobs; #506 covers no automatic jobs on startup/resume/compaction; #1808 AC5 covers Pane-loop scheduling; #2277 AC7 explicitly refuses Herdr schedule because no documented host scheduler is available. These are real scope limits, not permission to change timer rules. | No verified same-session list/reconcile-missing/stream-substitution/exact-next-run/one-shot script for native Claude/Copilot APIs was found. Host-interface feasibility and canonical residual filing are BLOCKED; do not pretend a shell wrapper can invoke unavailable model tools. Preserve the current gh-gate timing/hand-back procedure and PO-only timer start; no timer created here. |
| G06: exact report/comment evidence | `.claude/scripts/state.sh` records references; #474 AC1-4 is registry-row lifecycle, NOT exact report extraction. | Bounded selected-agent/turn extraction preserving exact report/comment bytes, identity and stable hash is not covered by the read criteria. Narrow searches found no verified equivalent contract. Canonical residual Task filing is BLOCKED by the creation constraints below; no actual new Task link exists. No transcript/secret extraction was run. |
| G07: isolated uncommitted/mutant workspace | `.process/scripts/qa-matrix.sh` supplies exact committed-head isolation. #1995 AC2/3 covers once-per-round builds/fixtures, not uncommitted overlay, deletion handling or standalone mutant workspace lifecycle. | Approved uncommitted overlay/deletions and mutant-copy build identity/owned cleanup remain unverified in a canonical runner. Narrow searches did not establish equivalent existing Task coverage. Canonical residual Task filing is BLOCKED by the creation constraints below; no actual new Task link exists. Manual Edit for mutant source remains required; no scripted source replacement proposed. |
| G08: harness/state preparation | #2320 AC1-8 covers craft/submit/revise/store with rejection evidence; #2321 AC1-7 covers approval/start/fix/head/branch gates; #2322 AC1-8 covers approved Herdr step submission, revisions, host detection and states. #2277 AC1-6/8-15 and #2279 AC1-10 cover native adapter/selector contracts; #1804 AC1-8 covers assignment state format/resume/unfinished actions; #1809 AC4 verifies before/after state in the pilot. Do not duplicate these operations. | A general action-record writer CLI is not established by the state format/resume API alone; exact existing API/owner integration must be verified before proposing another Task. Generic long-shell/diff staging is not yet a sufficiently bounded new operation. Hook-build installation is architect/user-owned and outside this issue's source-write scope. Residual verification BLOCKED; no install, hook/settings edit, dispatch or state write. |
| G09: Codex verdict path | General `.claude/scripts/set-status.sh` explicitly refuses Ready/NotReady. #2314 AC3 mentions sanctioned status edits but does not expressly establish a Codex-authorized Ready/NotReady writer. #471 concerns creation/project/dispatch guards, not that verdict path. | Repository-local reviewer adapter pointers do not prove an executable Codex-only verdict/comment/read-back interface, and local absence cannot prove absence from external Codex tooling. Architect/Codex owner must verify the actual sanctioned interface first; residual scope is BLOCKED, not a license to widen set-status permissions or file a duplicate. No reviewer verdict/status was changed. |

**Canonical new-Task creation constraints:** `.claude/scripts/new-issue.sh` and `.claude/scripts/new_issue.py:1-24,36-37` currently accept only `<title> <body-file> <Todo|Planned|Asked>` and create an issue/project/status, not native type, parent, labels, milestone, inherited iteration or complete field read-back. The supplied body file must exist; `-` is rejected. No file-edit tool is available in this BA dispatch, so an authorized external draft cannot be saved by the required edit path; shell file writes are not substituted. No all-fields creation path has been verified, no new residual-task budget/capacity approval is supplied, and #2312/#2335-#2338 are existing planned work, not installed capability. A valid new inherited Task would remain Todo/unstarted and use the parent's verified iteration; a body-only parent/iteration would not count. Filing therefore remains BLOCKED rather than producing incomplete issues or using manual gh create/metadata repair. **No creation command or guard refusal is claimed here; this is a verified interface/tool prerequisite block.** The architect/PM retain capacity/placement and metadata ownership. No new active issue was added.

#### Every-file coverage and reviewed instruction checklist

Each file checkbox is coverage only; each I-row gives the source location, manual operation, actual skill/script or partial precedent and the disposition group above. All merged-change links remain absent. For a group with partial existing coverage, its Task links cover only the explicitly matched operation, never its stated blocked residual.

- [ ] `.claude/skills/architecture-scaffolding/SKILL.md` (63 lines; SHA256 `4ec055f7f76c261add1ac917df5fb1c6b61ba9646e825ec5c915a183b2a00bed`) - no target manual-operation instruction identified; coverage only, not merged-fix evidence.

- [ ] `.claude/skills/backlog-management/SKILL.md` (17 lines; SHA256 `90f9dd019492af91418639f216ee07429157350fdf71549f52af58512daa7404`)

- [ ] **I001 [P]** `.claude/skills/backlog-management/SKILL.md:8-17` - Follow role/workflow into raw tracker commands; entry skill needs explicit script routing. Skill/script or partial precedent: backlog-management; .claude/scripts/new-issue.sh; .claude/scripts/set-status.sh (creation/status only). Disposition: G01, G02. Merged change: none claimed.

- [ ] `.claude/skills/database-migrations/SKILL.md` (27 lines; SHA256 `db1c48eaf85bcc610479d05230a5158d900bede044ffe13456d003a54a892ecf`) - no target manual-operation instruction identified; coverage only, not merged-fix evidence.

- [ ] `.claude/skills/decision-recording/SKILL.md` (11 lines; SHA256 `92dbfe108593439feca18dfe78c84b0dbf3e3592170abffdeb9b0e4c474cc732`) - no target manual-operation instruction identified; coverage only, not merged-fix evidence.

- [ ] `.claude/skills/design-fidelity/SKILL.md` (39 lines; SHA256 `63228a116924992be5999f84dc17463d7aebaf2a176f7f292cf9d4bde6c1de1c`)

- [ ] **I002 [G]** `.claude/skills/design-fidelity/SKILL.md:15-21` - Capture screenshots; rsync scratch servers; choose own ports; save $! and stop PID. Skill/script or partial precedent: design-fidelity; .claude/scripts/heavy-lane.sh pnpm test:e2e covers test run only. Disposition: G04. Merged change: none claimed.

- [ ] `.claude/skills/domain-rule-testing/SKILL.md` (227 lines; SHA256 `8bc9bd0139277baca750198bbd0a39b2c9d1c571b19fd082db826c3328108a03`)

- [ ] **I003 [G]** `.claude/skills/domain-rule-testing/SKILL.md:49-51` - Set up missing fixture or test database, then rerun. Skill/script or partial precedent: domain-rule-testing; shared/tools/sql_fixture.py; .process/project/sql_pair.py (partial). Disposition: G03. Merged change: none claimed.

- [ ] **I004 [R]** `.claude/skills/domain-rule-testing/SKILL.md:54-63` - Rebuild source-replaced scratch trees and prove binary identity. Skill/script or partial precedent: domain-rule-testing; .process/scripts/qa-matrix.sh isolates committed PR head; not arbitrary mutant export. Disposition: G07. Merged change: none claimed.

- [ ] **I005 [R]** `.claude/skills/domain-rule-testing/SKILL.md:112-123` - Manually export HEAD, overlay changed/new files, remove deleted files and run jscpd. Skill/script or partial precedent: domain-rule-testing; .process/scripts/qa-matrix.sh covers committed head copy-paste row; uncommitted overlay missing. Disposition: G07. Merged change: none claimed.

- [ ] **I006 [G]** `.claude/skills/domain-rule-testing/SKILL.md:183-197` - Prepare scratch mutant copies, edit, diff, restore and cmp. Skill/script or partial precedent: domain-rule-testing; no general isolated mutant-workspace lifecycle found. Disposition: G07. Merged change: none claimed.

- [ ] `.claude/skills/questions/SKILL.md` (14 lines; SHA256 `c11ae6fd0ec080777a536a29e8274719c0a590a8f4d1a7ff380e8ca8e3ac3bba`)

- [ ] **I007 [P]** `.claude/skills/questions/SKILL.md:8-14` - Question filing, links, follow-ups, resolution via workflow/project note; no explicit write script. Skill/script or partial precedent: questions; .claude/scripts/new-issue.sh and .claude/scripts/set-status.sh (partial). Disposition: G01, G02. Merged change: none claimed.

- [ ] `.claude/skills/requirements-clarification/SKILL.md` (13 lines; SHA256 `091a184f05c90e2b23bf1384fed3ffd0b84061c7139804b3fce1abce0e01fdab`)

- [ ] **I008 [P]** `.claude/skills/requirements-clarification/SKILL.md:8-13` - Delegate issue-writing procedure to BA and questions workflow. Skill/script or partial precedent: requirements-clarification/backlog-management; .claude/scripts/new-issue.sh (creation only). Disposition: G01, G02. Merged change: none claimed.

- [ ] `.claude/skills/start-timers/SKILL.md` (30 lines; SHA256 `af25644bcd195a6f76839ab2eac2b8cdfc08cdf074c2510395880f77b17061a5`)

- [ ] **I009 [G]** `.claude/skills/start-timers/SKILL.md:14-27` - List native jobs, create missing jobs, substitute stream, verify cron and next run. Skill/script or partial precedent: start-timers; native CronList/CronCreate named, no canonical script reconciler found. Disposition: G05. Merged change: none claimed.

- [ ] `.claude/skills/team-orchestration/SKILL.md` (132 lines; SHA256 `932d54d7ee9a900443774a229703dce50971e937fb145cda147075bfb30b5b28`)

- [ ] **I010 [P]** `.claude/skills/team-orchestration/SKILL.md:27-33` - Dispatch/resume/stop native agents and inspect schedules after plan approval. Skill/script or partial precedent: team-orchestration; harness Agent/SendMessage/TaskStop; no script equivalence asserted. Disposition: G08. Merged change: none claimed.

- [ ] **I011 [G]** `.claude/skills/team-orchestration/SKILL.md:34-35` - Copy non-writing reports from transcript into scratch. Skill/script or partial precedent: team-orchestration; .claude/scripts/state.sh records references, does not extract reports. Disposition: G06. Merged change: none claimed.

- [ ] **I012 [P]** `.claude/skills/team-orchestration/SKILL.md:40-43` - Registry agent start/stop/log already requires script. Skill/script or partial precedent: team-orchestration; .claude/scripts/state.sh. Disposition: none; existing script/pointer context only. Merged change: none claimed.

- [ ] **I013 [R]** `.claude/skills/team-orchestration/SKILL.md:45-50` - Verify coaching ancestry, query iteration, check Docker/SQL/temp prerequisites. Skill/script or partial precedent: team-orchestration; .claude/scripts/preflight.sh checks Docker/SQL/tooling; .claude/scripts/start-task.sh changes task status, not a pure lookup. Disposition: G03. Merged change: none claimed.

- [ ] **I014 [G]** `.claude/skills/team-orchestration/SKILL.md:59-64` - Manually build private SQL fixture metadata from docker inspect. Skill/script or partial precedent: team-orchestration; shared/tools/sql_fixture.py validates metadata; .process/project/sql_pair.py yields container/port/memory only. Disposition: G03. Merged change: none claimed.

- [ ] **I015 [R]** `.claude/skills/team-orchestration/SKILL.md:65-69` - Stop detached heavy workload by reported process group; fixed ports remain occupied. Skill/script or partial precedent: team-orchestration; .claude/scripts/heavy-lane.sh handles run lifecycle; .claude/scripts/cleanup-processes.sh needs contract check before substitution. Disposition: G03. Merged change: none claimed.

- [ ] **I016 [P]** `.claude/skills/team-orchestration/SKILL.md:70-75` - Open PR and check delivery through existing scripts; raw PR retarget is adjacent, not issue mutation. Skill/script or partial precedent: team-orchestration; .claude/scripts/open-pr.sh; .claude/scripts/delivery-check.sh. Disposition: none; existing script/pointer context only. Merged change: none claimed.

- [ ] **I017 [G]** `.claude/skills/team-orchestration/SKILL.md:89-94` - Manually prepare diff files and longer shell scripts as harness adaptation. Skill/script or partial precedent: team-orchestration; no general shell-adapter staging script found; no bypass proposed. Disposition: G08. Merged change: none claimed.

- [ ] **I018 [P]** `.claude/skills/team-orchestration/SKILL.md:95-98` - Native scheduled status/issue queries instead of status-report script. Skill/script or partial precedent: team-orchestration/start-timers; .claude/scheduled-jobs.md is contract, not executable reconciler. Disposition: G05. Merged change: none claimed.

- [ ] **I019 [G]** `.claude/skills/team-orchestration/SKILL.md:107-132` - On gh-gate refusal, coordinate native one-shot scheduling and child hand-back; no job on resume. Skill/script or partial precedent: team-orchestration/start-timers; preserve live policy unchanged; native scheduler interface not a repository script. Disposition: G05. Merged change: none claimed.

- [ ] `.claude/skills/team-performance-review/SKILL.md` (191 lines; SHA256 `5c6ba6d2eb3609028b07bb4b760150fc191d28b2bc7d68d51824f9b34be1aa92`)

- [ ] **I020 [G]** `.claude/skills/team-performance-review/SKILL.md:94-95` - Install QA-passed hook build from scratch worktree, without a canonical installation command here. Skill/script or partial precedent: team-performance-review; hook installation remains architect/user-owned and outside this issue write scope. Disposition: G08. Merged change: none claimed.

- [ ] `.claude/agents/application-architect.md` (16 lines; SHA256 `4e087df6678d529eb14ae5ed0c4a2165a213f69e64a434ba1a97f35ed8b5a92d`) - no target manual-operation instruction identified; coverage only, not merged-fix evidence.

- [ ] `.claude/agents/business-analyst.md` (19 lines; SHA256 `aff89d40f2374eef276f8da4c243a8e77b4ea50c1663f75f788eac81a6c10848`)

- [ ] **I021 [R]** `.claude/agents/business-analyst.md:17-19` - Use gh issue view/create/edit/comment and gh api for content. Skill/script or partial precedent: requirements-clarification/backlog-management; .claude/scripts/new-issue.sh replaces create only. Disposition: G01. Merged change: none claimed.

- [ ] `.claude/agents/csharp-api-developer.md` (28 lines; SHA256 `7ec38a7c2afe83a167768145e4f47deed2d8362522ae74812693787c29ce48fb`)

- [ ] **I022 [P]** `.claude/agents/csharp-api-developer.md:22-22` - Broad Use gh for GitHub; no explicit mutation authorized here. Skill/script or partial precedent: domain-rule-testing; read-only use is not a mutation; preserve developer ownership. Disposition: none; existing script/pointer context only. Merged change: none claimed.

- [ ] `.claude/agents/csharp-business-developer.md` (26 lines; SHA256 `e45189ba69b53ed018c8823cc7cbebd0a58edbc96c617351c979e66ac4e9c9c7`)

- [ ] **I023 [P]** `.claude/agents/csharp-business-developer.md:21-22` - Broad Use gh for GitHub; no explicit mutation authorized here. Skill/script or partial precedent: domain-rule-testing; read-only use is not a mutation; preserve developer ownership. Disposition: none; existing script/pointer context only. Merged change: none claimed.

- [ ] `.claude/agents/designer.md` (15 lines; SHA256 `9bcfa9604f7dc52401cbfad584a467be920df47ba4f098156ae408b1ac75f682`)

- [ ] **I024 [R]** `.claude/agents/designer.md:14-15` - Use e2e wrapper OR custom scratch Playwright script. Skill/script or partial precedent: design-fidelity; .claude/scripts/heavy-lane.sh pnpm test:e2e is existing path; scratch server/screenshot gap remains. Disposition: G04. Merged change: none claimed.

- [ ] `.claude/agents/document-writer.md` (13 lines; SHA256 `dc1e155d80a1dbfa3596242ab83c99bd7d555f9c3211d5193a715154dcfa24b8`) - no target manual-operation instruction identified; coverage only, not merged-fix evidence.

- [ ] `.claude/agents/performance-coach.md` (22 lines; SHA256 `28b289893f5b7e2fd6514f4712d953d530efe14bfa77bf4c2bbb09d6d04d5655`) - no target manual-operation instruction identified; coverage only, not merged-fix evidence.

- [ ] `.claude/agents/project-manager.md` (17 lines; SHA256 `6d4f32c3c59df46da76a9af8f46bfcb6fd00d8006e37531ebf3a5168b27d2fce`)

- [ ] **I025 [P]** `.claude/agents/project-manager.md:12-17` - Delegate metadata/status and commands to role and issue-tracker. Skill/script or partial precedent: backlog-management; .claude/scripts/set-status.sh; missing metadata operations. Disposition: G02. Merged change: none claimed.

- [ ] `.claude/agents/qa-analyst.md` (17 lines; SHA256 `a1e18dc9ffce5f7713dd9bd8aae4acbee67da68b7a8c8cf551e7a929053d7c67`) - no target manual-operation instruction identified; coverage only, not merged-fix evidence.

- [ ] `.claude/agents/sql-developer.md` (23 lines; SHA256 `38916d4123f3edf0ed2b4987363441926c8679dca0ff5a0d94ce315d179fbdc9`) - no target manual-operation instruction identified; coverage only, not merged-fix evidence.

- [ ] `.claude/agents/typescript-developer.md` (36 lines; SHA256 `754154df7e099d36f0f727af6f26b6412a849f3f8304208cf44c4029865a24f6`) - no target manual-operation instruction identified; coverage only, not merged-fix evidence.

- [ ] `.process/roles/architect.md` (545 lines; SHA256 `dcf742af9ab9f43687d68c03a5f5e510904ac9785b5a57439d57c483f1270936`)

- [ ] **I026 [R]** `.process/roles/architect.md:60-68` - Check environment, tools, servers and writable folders before first task; fix gaps. Skill/script or partial precedent: team-orchestration; .claude/scripts/preflight.sh; .process/scripts/qa-matrix.sh; .process/project/sql_pair.py (partial). Disposition: G03. Merged change: none claimed.

- [ ] **I027 [G]** `.process/roles/architect.md:94-100` - Read iteration from tracker before every task/fix/QA/brief. Skill/script or partial precedent: team-orchestration; current skill embeds read-only GraphQL; no bounded shared snapshot selector script found. Disposition: G03. Merged change: none claimed.

- [ ] **I028 [P]** `.process/roles/architect.md:214-223` - Registry changes explicitly use project state tool, never hand edits. Skill/script or partial precedent: team-orchestration; .claude/scripts/state.sh. Disposition: none; existing script/pointer context only. Merged change: none claimed.

- [ ] **I029 [R]** `.process/roles/architect.md:258-261` - QA review from named scratch copy instead of concurrent live writer. Skill/script or partial precedent: team-orchestration; .process/scripts/qa-matrix.sh isolates PR head; non-matrix review copy partial. Disposition: G07. Merged change: none claimed.

- [ ] **I030 [G]** `.process/roles/architect.md:271-280` - Own server setup and separate reviewer capacity required without operational entry point. Skill/script or partial precedent: team-orchestration; .process/scripts/sql-lease; .process/project/sql_pair.py; .claude/scripts/heavy-lane.sh (partial). Disposition: G03. Merged change: none claimed.

- [ ] **I031 [G]** `.process/roles/architect.md:321-330` - Copy exact non-writing reports before other actions; record reference. Skill/script or partial precedent: team-orchestration; .claude/scripts/state.sh does not extract report content. Disposition: G06. Merged change: none claimed.

- [ ] **I032 [G]** `.process/roles/architect.md:333-347` - Start/manage periodic jobs; plan approval can pause timers. Skill/script or partial precedent: team-orchestration/start-timers; native timers; do not edit plan/reply ownership. Disposition: G05. Merged change: none claimed.

- [ ] **I033 [G]** `.process/roles/architect.md:389-395` - Save reviewer comment word for word to scratch and record registry path. Skill/script or partial precedent: team-orchestration; no report/comment preservation command found. Disposition: G06. Merged change: none claimed.

- [ ] **I034 [R]** `.process/roles/architect.md:406-418` - Set post-review status and post justification comment; preserve same-branch fixes. Skill/script or partial precedent: backlog-management; .claude/scripts/set-status.sh supports authorized statuses; comments gap. Disposition: G01. Merged change: none claimed.

- [ ] **I035 [R]** `.process/roles/architect.md:435-441` - BA files missing task; existing PR reparenting calls for new task and closing-line update. Skill/script or partial precedent: backlog-management; .claude/scripts/new-issue.sh creates only; .claude/scripts/open-pr.sh opens only. Disposition: G01, G02. Merged change: none claimed.

- [ ] `.process/roles/business-analyst.md` (145 lines; SHA256 `af2d570ade7340ffdae2e320dbad6f67c030f3a632933f8bae86a66c31319b96`)

- [ ] **I036 [R]** `.process/roles/business-analyst.md:29-38` - Create requirements; update descriptions, criteria and clarification comments. Skill/script or partial precedent: requirements-clarification/backlog-management; .claude/scripts/new-issue.sh (creation only). Disposition: G01. Merged change: none claimed.

- [ ] **I037 [R]** `.process/roles/business-analyst.md:54-60` - File Question under appropriate parent. Skill/script or partial precedent: questions; .claude/scripts/new-issue.sh with Asked; parent/type/iteration remain gap. Disposition: G02. Merged change: none claimed.

- [ ] **I038 [G]** `.process/roles/business-analyst.md:69-74` - Link blocking Question as blocked-by. Skill/script or partial precedent: questions/backlog-management; new-issue.sh has no dependency operation. Disposition: G02. Merged change: none claimed.

- [ ] **I039 [R]** `.process/roles/business-analyst.md:97-109` - Comment on duplicate, create issue through tracker API, create task sub-issues. Skill/script or partial precedent: backlog-management; .claude/scripts/new-issue.sh for create; comment and linking missing. Disposition: G01, G02. Merged change: none claimed.

- [ ] **I040 [G]** `.process/roles/business-analyst.md:115-118` - Write approved changes into issue; relay documentation/status effects. Skill/script or partial precedent: requirements-clarification; no approved content-update script found. Disposition: G01. Merged change: none claimed.

- [ ] `.process/roles/designer.md` (27 lines; SHA256 `298357888107ccd9f9c9da6008d80067adaf629f5b24935e4f72150d4ae9ff9b`) - no target manual-operation instruction identified; coverage only, not merged-fix evidence.

- [ ] `.process/roles/developer.md` (185 lines; SHA256 `3dfd9599ad233193b2ff2525fcdc575f5927fa171574f5f7c2be64c710614d5c`)

- [ ] **I041 [G]** `.process/roles/developer.md:101-103` - Prepare/rebuild replaced-source scratch before test runs. Skill/script or partial precedent: domain-rule-testing; matrix clone is partial precedent, not arbitrary export/mutant workspace. Disposition: G07. Merged change: none claimed.

- [ ] **I042 [R]** `.process/roles/developer.md:113-117` - Set up missing fixture/database and create tracked-file export for copy check. Skill/script or partial precedent: domain-rule-testing; .process/scripts/qa-matrix.sh handles committed export; fixture setup partial. Disposition: G03, G07. Merged change: none claimed.

- [ ] `.process/roles/director.md` (77 lines; SHA256 `c39a966bdc5a9249a2264553caf2a66155a9e7dce81d2200aeac2ab3960a4df0`)

- [ ] **I043 [G]** `.process/roles/director.md:55-62` - Write assignment state before/after each action; keep tracker alongside it. Skill/script or partial precedent: team-orchestration; .process/scripts/director-state validates/resumes; state construction has no write CLI. Disposition: G08. Merged change: none claimed.

- [ ] `.process/roles/document-writer.md` (111 lines; SHA256 `f1a96939a90dfc6e06eb3fbb0a33365d5a1efc32e6b2f2fcb3a15e53956ad58f`)

- [ ] **I044 [G]** `.process/roles/document-writer.md:64-69` - BA notes decision on issue and PM closes after approval. Skill/script or partial precedent: decision-recording -> questions/backlog-management; comment gap G01; closing text owned by #2331. Disposition: G01. Merged change: none claimed.

- [ ] `.process/roles/performance-coach.md` (32 lines; SHA256 `df8edd661ae09b073aabbdb09a6d7761eb8e77f59e93d19d2d66fb37c008a33a`) - no target manual-operation instruction identified; coverage only, not merged-fix evidence.

- [ ] `.process/roles/project-manager.md` (165 lines; SHA256 `a3f9541e6c2a55717151a19a3d85c8036d4319d0e7ad6e2644447c87c6faf28d`)

- [ ] **I045 [G]** `.process/roles/project-manager.md:9-12` - Fallback to raw tracker commands if no tool. Skill/script or partial precedent: backlog-management; preserve portability by explicit missing-capability Task rather than raw mutation. Disposition: G01, G02. Merged change: none claimed.

- [ ] **I046 [G]** `.process/roles/project-manager.md:38-40` - Create missing needs-decision label. Skill/script or partial precedent: backlog-management; no label-create script found. Disposition: G02. Merged change: none claimed.

- [ ] **I047 [P]** `.process/roles/project-manager.md:56-83` - Set authorized status via project tool; normalize Question statuses and iterations. Skill/script or partial precedent: backlog-management/questions; .claude/scripts/set-status.sh for status only. Disposition: G02. Merged change: none claimed.

- [ ] **I048 [G]** `.process/roles/project-manager.md:87-92` - Link task parent; add native blocked-by relationships. Skill/script or partial precedent: backlog-management; new-issue.sh does not set parent/dependencies. Disposition: G02. Merged change: none claimed.

- [ ] **I049 [R]** `.process/roles/project-manager.md:96-115` - Comment on duplicates; create issue; add labels/dependencies/status and verify. Skill/script or partial precedent: backlog-management; .claude/scripts/new-issue.sh creates and reads status; rest missing. Disposition: G01, G02. Merged change: none claimed.

- [ ] **I050 [G]** `.process/roles/project-manager.md:121-126` - Apply area labels; remove blocked label and update issues on resolution. Skill/script or partial precedent: backlog-management; no metadata mutation wrapper found. Disposition: G01, G02. Merged change: none claimed.

- [ ] **I051 [G]** `.process/roles/project-manager.md:139-142` - Add marked update/comment and close duplicate with approval. Skill/script or partial precedent: backlog-management; content gap G01; closing-rule #2331 owns closure text. Disposition: G01. Merged change: none claimed.

- [ ] `.process/roles/qa-analyst.md` (176 lines; SHA256 `094c9641385151c46e90bfc8e381f2ccb14dc3da813e75401186e3c7335097f2`) - no target manual-operation instruction identified; coverage only, not merged-fix evidence.

- [ ] `.process/roles/reviewer.md` (233 lines; SHA256 `3542e3c12e7dbece496fa9a93037d0abafa4a6f9efbbf97637b8c1ab408bb67f`)

- [ ] **I052 [G]** `.process/roles/reviewer.md:84-89` - Apply reviewer environment settings on each command. Skill/script or partial precedent: domain-rule-testing/team-orchestration; .claude/scripts/heavy-lane.sh reads environment but does not choose all reviewer variables. Disposition: G03. Merged change: none claimed.

- [ ] **I053 [G]** `.process/roles/reviewer.md:93-110` - Pick reviewer port range value, fresh state/container names, clean resources and copies. Skill/script or partial precedent: domain-rule-testing; .process/project/sql_pair.py owned_pair is partial SQL lifecycle; no full reviewer harness allocator found. Disposition: G03, G04, G07. Merged change: none claimed.

- [ ] **I054 [G]** `.process/roles/reviewer.md:111-121` - Serialize fixed-port runs or provide unique port; use reviewer heavy settings. Skill/script or partial precedent: domain-rule-testing/team-orchestration; .claude/scripts/heavy-lane.sh does not allocate arbitrary browser ports. Disposition: G03, G04. Merged change: none claimed.

- [ ] **I055 [G]** `.process/roles/reviewer.md:123-126` - Post tooling failure command/output as issue comment. Skill/script or partial precedent: backlog-management; comment script gap, Codex ownership unchanged. Disposition: G01. Merged change: none claimed.

- [ ] **I056 [G]** `.process/roles/reviewer.md:168-181` - Post verdict/findings comment and set Ready/NotReady with read-back. Skill/script or partial precedent: reviewer adapter only; .claude/scripts/set-status.sh explicitly REFUSES reviewer statuses; no substitute proposed. Disposition: G01, G09. Merged change: none claimed.

- [ ] `.process/workflows/branching-and-queue.md` (91 lines; SHA256 `4a5175eb10f35b0c73dfe5b6d11ca841ca911d9c43d00e442676fdb020cfde99`)

- [ ] **I057 [G]** `.process/workflows/branching-and-queue.md:15-20` - Change task issue Branch line when a name changes. Skill/script or partial precedent: backlog-management; issue content update gap; no branching-policy changes proposed. Disposition: G01. Merged change: none claimed.

- [ ] `.process/workflows/budgets-and-reporting.md` (122 lines; SHA256 `907c1eced54807e6ddd392070c96bddeba7fcf54dbe701ef79bebbb7e957e37b`) - no target manual-operation instruction identified; coverage only, not merged-fix evidence.

- [ ] `.process/workflows/code-freeze.md` (130 lines; SHA256 `4fa6c474688006471d5d607568358913f010ebd9f2e87426c21484851f8a1b7c`) - no target manual-operation instruction identified; coverage only, not merged-fix evidence.

- [ ] `.process/workflows/hot-files.md` (57 lines; SHA256 `7879e8ac62f41e1fa5402f22cf8d0de6ac6c95cc94f3be867fcb8410e423c640`)

- [ ] **I058 [P]** `.process/workflows/hot-files.md:21-25` - Claim/release/list hot files through canonical tool. Skill/script or partial precedent: team-orchestration; .process/scripts/hot-files. Disposition: none; existing script/pointer context only. Merged change: none claimed.

- [ ] `.process/workflows/issue-lifecycle.md` (182 lines; SHA256 `5daa6563cc640357a584fcab90b5dfa9413847e76bf17a2c1ee89f0a639be440`)

- [ ] **I059 [G]** `.process/workflows/issue-lifecycle.md:45-49` - Cascade iteration corrections through parent/descendant chain. Skill/script or partial precedent: backlog-management; no cascade-iteration script found. Disposition: G02. Merged change: none claimed.

- [ ] **I060 [R]** `.process/workflows/issue-lifecycle.md:80-91` - Set status via script; start task and ancestors in same call and read all back. Skill/script or partial precedent: backlog-management; .claude/scripts/set-status.sh; .claude/scripts/start-task.sh (verify ancestor contract before claiming full equivalence). Disposition: G02. Merged change: none claimed.

- [ ] **I061 [R]** `.process/workflows/issue-lifecycle.md:102-115` - Move parents to In Progress and post Needs Review justification; reviewer statuses restricted. Skill/script or partial precedent: backlog-management; .claude/scripts/set-status.sh covers developer/PM statuses only; comments gap. Disposition: G01, G02, G09. Merged change: none claimed.

- [ ] `.process/workflows/questions.md` (151 lines; SHA256 `6f3a01ed7afeaf95124fff9897709a61aed99614d5f7d170ac5ccaf0785d7628`)

- [ ] **I062 [R]** `.process/workflows/questions.md:38-42` - File each Question as its own issue. Skill/script or partial precedent: questions; .claude/scripts/new-issue.sh Asked (question label/status only). Disposition: G02. Merged change: none claimed.

- [ ] **I063 [G]** `.process/workflows/questions.md:43-74` - Set native parent, inherited labels and iteration, then verify all plus Asked. Skill/script or partial precedent: questions/backlog-management; .claude/scripts/new-issue.sh and set-status.sh partial only. Disposition: G02. Merged change: none claimed.

- [ ] **I064 [G]** `.process/workflows/questions.md:83-90` - Post follow-up and Closed date comments; set Asked/Resolved; update parent criteria. Skill/script or partial precedent: questions; .claude/scripts/set-status.sh for Asked/Resolved; content/comment gap; closure text excluded under #2331. Disposition: G01. Merged change: none claimed.

- [ ] **I065 [R]** `.process/workflows/questions.md:107-112` - Sweep follow-ups and resolution comments with status writes. Skill/script or partial precedent: questions; .claude/scripts/set-status.sh status only; sweep scheduler gap. Disposition: G01, G05. Merged change: none claimed.

- [ ] `.process/workflows/task-pane.md` (138 lines; SHA256 `8c59831d1196d4656bd1554de774504fe934d5f662a5c801911390f56eef62aa`)

- [ ] **I066 [G]** `.process/workflows/task-pane.md:23-41` - Persist intent/result, stage summaries and tracker changes for each action. Skill/script or partial precedent: team-orchestration; .process/scripts/director-state check/resume validates state but no general record command. Disposition: G08. Merged change: none claimed.

- [ ] **I067 [P]** `.process/workflows/task-pane.md:47-56` - Start native task pane using adapter and verify branch identity. Skill/script or partial precedent: team-orchestration; .process/adapters/pane/README.md adapter contract; native Herdr handling is not inferred. Disposition: G08. Merged change: none claimed.

#### AC4 baseline, semantic classification and pending proof

Saved `baseline-audit.log` records HEAD `82cc1f5463e73459d3338c2aa71bd2a9521ed90e`, FILES 39, INSTRUCTION_ROWS 67, DIRECT_LEXICAL_MATCHES 4, UNLINKED_CLASSIFIED_MATCHES 4, clean Git status, and EXIT 1 (expected pre-change audit failure; not a unit-test red). This faithfully reports the saved log, NOT a claim that four commands executed or that four executable violations exist. Independent prebuild review reproduced the raw candidates and identified the following distinctions:

| Raw lexical source | Correct semantic treatment | Checklist / follow-up scope |
| --- | --- | --- |
| `.claude/skills/team-orchestration/SKILL.md:49-50` | Docker prerequisite context, not a direct Docker command on this line. Broader setup instruction remains inventoried. | I013; G03; #2310/#2311 for matched environment/deployment operations. |
| `.claude/skills/team-orchestration/SKILL.md:60-62` | Direct manual `docker inspect` metadata construction; inspection is read-only at Docker level, but this prescribed manual preparation is in audit scope. | I014; G03; #2310 for private environment construction, #2311 for pair deployment. No resource authorization inferred. |
| `.claude/skills/team-orchestration/SKILL.md:63-64` | Host-capacity prose mentioning Docker, not a command or variable-setting instruction. | I014 context retained; not counted as another executable command. |
| `.claude/agents/business-analyst.md:17-19` | Mixed view/create/edit/comment instruction. The captured read_only_match=true is a heuristic defect, not a valid exclusion of its write alternatives. | I021; creation #498/#2312, body edits #2314, general issue-comment residual G01 remains BLOCKED/unfiled. |

The capture program has an unconditional normal failure return and overwrites capture artifacts, so it is NOT a valid promised same-program final green audit. Keep the source/baseline artifacts immutable. The existing independent review requires a separate read-only final audit with real checklist/Task coverage input and a reachable success outcome; that final command/run is still pending with the owning developer/QA. No public scan oracle is edited here. Neither baseline nor publication satisfies AC2/3/4/5/6/7 wholesale. Every unresolved residual above remains visible; real filed links, merged corrective links where required, final semantic scan, and independent QA are still required. Conditional earlier-merge claims in AC7, if made, need genuine failed-before/passes-now evidence for each claimed criterion and an actual merged-to-train commit. No earlier-merge satisfaction is asserted.

