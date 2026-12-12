---
name: team-performance-review
description: "Review the last day of multipli agent logs, find concrete ways the agents can work better, update coaching notes, agent files and skills within guardrails, and return per-agent coaching for the architect to relay. Use for the scheduled daily team performance review."
---

# Team performance review

The assigned performance coach receives the project's daily review window through its Herdr Director.
The goal is a self-instructing team: each review turns evidence from the
logs into specific, lasting instructions.

## Inputs

Use the registered project identity, review window and authorized evidence locations from the
assignment. Inventory each Claude, Codex and Copilot session in the window, including helper
tabs. Match each source to its project and session receipt. Resolve role attribution before
summarizing. Record unreadable or missing sources and their time spans. Read the previous
review in `.coaching/CHANGELOG.md`.

Review every log that has entries in the window, and list each one in the
changelog Sources with its in-window entry count. A session the dispatch keeps out is counted, not analyzed.

Never read a log whole; they are large. Filter by timestamp to the window and
summarize with `jq` or `python3 -I` scripts written to a scratch directory
outside the repository. Stream every line of the file through the timestamp
filter; never cut it first with `tail -c`, `tail -n` or `head`. If any part
of the window goes unread, state the unread span as the first summary item.
Never copy secrets, credentials, tokens, connection strings or private user
data out of the logs.

Then check the window for work. It is active if it has any commit (`git
reflog`), any PR pushed (`git push`, `open-pr.sh` or `gh stack submit`
in the logs), any dispatch of a role other than `performance-coach` or
`qa-analyst`, or any `qa-analyst` dispatch that isn't checking a
coaching-only change. If it has none of these, skip the review: add one
line to `.coaching/CHANGELOG.md` giving the window, each log checked with
its in-window entry count, and why it was skipped; return that line to
the architect, and stop. Otherwise go on to step 1.

## Steps

1. **Build the timeline.** For each agent active in the window: role,
   assignment, dispatch and handoff times, tool-call count, and outcome
   (handed off, rejected by QA, blocked, abandoned). Search message content
   in the full parsed text, never in line-filtered output.

   In Claude Code transcripts, user messages arrive four ways:
   - `user` entries;
   - AskUserQuestion answers in tool results;
   - `attachment` entries of type `queued_command` with
     `origin.kind == "human"`, which are messages sent mid-turn;
   - rejected tool calls (`is_error` tool results containing "the user
     said:"), which is how plan-mode feedback on ExitPlanMode arrives.

   Read all four.
2. **Measure.** For each role:
   - QA rejections and their root causes;
   - fix-and-recheck rounds per slice;
   - permission denials and how they were handled;
   - failed or repeated commands and long waits;
   - scope or ownership violations (files, branches, processes, roles);
   - missing red-first evidence;
   - new duplicate-code clones;
   - instructions that were ignored or misunderstood;
   - work that was redone or duplicated;
   - idle time while work was ready.

   Include the architect: dispatch clarity, routing delays, the QA queue,
   decisions made late, and context sent in prompts.
3. **Find patterns.** A finding needs evidence: a log line, a QA report or a
   repeated event. Prefer issues that recur or that cost a QA round. Ignore
   one-off noise.
4. **Decide the remedy at the right level:**
   - Role-specific habit: add it to `.coaching/<role>.md`.
   - Missing or wrong rule in a role definition: edit
     `.github/agents/<role>.agent.md`.
   - Missing or wrong method in a skill: edit `.github/skills/<skill>/SKILL.md`.
   - `CLAUDE.md`, `AGENTS.md`, harness settings, permission rules, hooks,
     `.github/copilot-instructions.md`, `.github/workflows/` or
     `.github/ISSUE_TEMPLATE/`: propose only. Don't edit.
   - Settings and the sandbox stay user-owned; agents never edit them.
     Agents stage QA-passed hook builds with `.claude/scripts/stage-hook-build.sh <commit>`,
     which builds them from a scratch worktree and never writes the live hook paths; the install
     itself stays the product owner's. Coaching files, agent files and skills are your self-correction
     tools. Propose a hook change only when coaching has failed to fix the same problem in two reviews
     in a row, and only for something that genuinely needs enforcement. Batch the proposals that meet
     that bar into a single install request, at most once a day, with `.claude/scripts/stage-hook-build.sh --request`.
5. **Apply the changes** within the guardrails below and the instruction-file
   rules. Keep each one small and specific: "before handoff, run
   the copy-paste check as `domain-rule-testing` step 6 gives it and report
   its exit code" beats "check for duplication".
6. **Prune.** Remove or merge coaching items that are stale, done or
   contradicted. Check every item and edit from earlier reviews against
   `AGENTS.md` and the user's latest messages. Remove any that turns a
   workaround into a habit the user didn't ask for, and report it as your
   own error.
   - Keep each `.coaching/<role>.md` to at most 15 active items, each
     stated as a rule.
   - Retire an item to `.coaching/archive/<role>.md`, with its reason, when
     it has held for 3 or more reviews, when a rule or automated check now
     enforces it (name the rule or check), or when it duplicates an agent
     or skill rule (name it).
   - When a file would exceed the cap, retire or merge the oldest held item
     first; never drop an item without an archive entry.
7. **Record it.** Add a dated entry to `.coaching/CHANGELOG.md` with:
   - the window;
   - findings and their evidence;
   - files changed;
   - proposals;
   - how to revert.
8. **Return coaching** to the architect (see Output). A change to
   `.coaching/` files only gets one QA pass
   (`.process/definitions/risk-lanes.md`, coaching one-pass rule): fix its one-pass findings and record each fix in your entry.
   After that pass, the performance coach delivers the review without a
   backlog issue:
   - Commit its edits on their own branch from `main`, named
     `performance-review-<n>`, with no closing keyword and no co-author
     line.
   - Push the branch, then open the PR with `.claude/scripts/open-pr.sh
     --review <title> <body-file>`; a review has no issue, so it gets no
     closing read-back or Status. Start the title with
     `[performance review]`, for example
     `[performance review] Record review #<n> coaching`.
   - Write the body as a summary of the changes and the highlights, with
     no closing keyword.

In a managed Herdr assignment, submit the proposed patch through the signed
worker receipt. The Director sends that patch to independent QA. The broker
commits the approved tree, runs the project's `open-pr.sh --review` command
on the review branch, and reads back the PR number and head. The Director
can recover that receipt after a context clear.

## Instruction files

These rules apply to every agent, skill, instruction and coaching file, and
to proposals for `AGENTS.md`, CLAUDE.md and hooks.

- Write only the rule, tersely. No citations in instruction files: no review
  numbers, user quotes or times, plan references, incident narratives or
  evidence lists.
- Put each edit's evidence in the review's `.coaching/CHANGELOG.md` entry,
  or in `.coaching/evidence/<file-slug>.md` under the rule it supports
  (for example `skill-team-orchestration.md`, `agent-qa-analyst.md`,
  `coaching-qa-analyst.md`).
- `.coaching/evidence/`, `.coaching/archive/` and `.coaching/CHANGELOG.md`
  are history. Agents don't read them routinely; read them only when a
  rule's origin is in question.
- When you reword or move a rule, keep a before-and-after rule list in a
  scratch directory outside the repository, and never let a rule disappear
  without a merge or archive entry.

## Guardrails

- Never weaken, remove or contradict `AGENTS.md`, the testing rules (red-first,
  no skipped or weakened tests, no duplicate tests), integrity and security
  rules, role ownership, the user's process decisions (ADRs, ADR-0033) or
  approval gates. Coaching may only make them more specific or easier to follow.
- Never edit `CLAUDE.md`, `AGENTS.md`, harness settings, permission rules,
  hooks, `.github/copilot-instructions.md`, `.github/workflows/` or
  `.github/ISSUE_TEMPLATE/`. Never grant tools or permissions. Propose these to
  the architect instead.
- Never edit product code, tests, `ddl/`, `wiki/` or the backlog.
- Don't change this skill's Guardrails section or the `performance-coach`
  guardrails. Propose such changes to the architect, who asks the user.
- Make at most five edits to agent or skill files per review. Coaching files
  are not limited. Each edit's evidence goes in the changelog entry or
  `.coaching/evidence/`, never in the edited file.
- Mirror every agent or skill edit between `.github/` and `.claude/`
  (`agents/<role>.agent.md` ↔ `agents/<role>.md`, `skills/<skill>/SKILL.md`
  in both), whichever harness you run in. A mirrored pair counts as one edit.
- Name roles, not people. Don't include customer or private data.

## Output

Return, in this order:

1. **Summary:** the window, agents reviewed, and three to five key findings
   with numbers.
2. **Per-agent coaching:** for each role active or about to be dispatched, at
   most five imperative instructions, each tied to evidence. These are the
   messages the architect relays to running agents.
3. **Architect coaching:** the same, for the main session.
4. **Files changed,** with the reason for each.
5. **Proposals needing approval:** `AGENTS.md`, settings or guardrail changes.
6. **Metrics:** for trend tracking against the previous review.
