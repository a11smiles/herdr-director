# Issue lifecycle

An issue's path from Todo to Done: what kinds of issue there are, how they
nest, which status an issue holds at each point and who sets it, what a task
issue holds, and where the three definitions apply. This file is the only
definition of that path; every role, skill and harness points here.

The names of statuses, the roles that set them and the tracker come from
`project.json`: `tracker` (its `statuses` list, in workflow order, each with
`setBy`) and `owners`, and, where present, `tracker.issueTypes` for the types
below. A project whose `project.json` has no `tracker` key
keeps its status wherever it likes, and the status rules below apply to
whatever it uses in their place; the rest of this file applies unchanged.

## Issue types and hierarchy

Every backlog item is one of these types:

| Type | What it is |
| --- | --- |
| Feature | A distinct product capability that delivers value to users; it usually holds one or more Requirements |
| Requirement | A discrete, testable specification of behavior the system must provide: expected outcomes, constraints and acceptance criteria, with no implementation details |
| Bug | A defect where existing functionality behaves differently from its intended or documented behavior: the problem, the expected behavior and the criteria for verifying the fix |
| Task | A specific, actionable unit of technical or operational work that implements a Requirement or resolves a Bug |
| Question | A question for the product owner; see [questions.md](questions.md) |

Only two hierarchies exist: Feature, then Requirement, then Task; and Bug,
then Task. Features and Bugs are the top of the backlog and have no parent.
Question issues sit outside both hierarchies: each is a sub-issue of a
Feature, Requirement or Bug, and [questions.md](questions.md) says which.
Where the project's tracker has no native issue types or sub-issues, the
project keeps the same hierarchy by convention and says how in `project/`.

### Dependencies and iterations

1. **Dependencies link only items of the same type under the same parent.**
   A Requirement may depend only on Requirements of its own Feature. When a
   Requirement needs a Requirement of another Feature, set the dependency
   between the two Features instead. The one exception: a blocking Question
   is linked as blocked-by on what it blocks
   ([questions.md](questions.md)).
2. **A Bug's or Requirement's tasks share one iteration, its own.** A Bug or
   Requirement never spans iterations. This rule, and rule 3, apply only
   where the tracker has iterations.
3. **A parent's iteration equals its latest open child's iteration.** When
   placing an issue or changing an iteration, check the whole parent chain
   and fix a mismatch before moving on. Move a child that belongs earlier to
   its parent's iteration, cascading to its own descendants, then set each
   parent, bottom-up, to its latest open child's iteration. When the project provides a `backlog-management` skill,
   it uses `.claude/scripts/iteration-cascade.sh <issue> --dry-run`
   to preview the complete move list. Omit `--dry-run` to apply it and verify each move.

## Status

Status lives in the tracker's status field (`tracker.statusField`), never in
labels. A project's labels name the work's type, area and any block on a
decision, never a stage or workflow step (`labels.forbidden` in
`project.json` lists the ones refused).

| Status | Meaning | Set by |
| --- | --- | --- |
| Todo | Unplanned: on the backlog | Architect or project manager |
| Planned | Planned, and the product owner signed the plan off | Architect or project manager |
| In Progress | Agents are working on it now. A parent whose children are partly done also stays In Progress until every child is | Architect or project manager |
| Complete | Every condition in [definition-of-complete.md](../definitions/definition-of-complete.md) holds at the final pushed head, and the change is pushed and opened. Review follows | Architect or project manager |
| Ready | The reviewer accepted the change; see [definition-of-done.md](../definitions/definition-of-done.md), rule 2 | Reviewer only |
| Not Ready | The reviewer commented findings, or the merge train dropped the change ([merge-train.md](merge-train.md)) | Reviewer only, and the train run on a dropped change |
| Needs Review | The team fixed every necessary finding and justified the rest in one comment; see status rule 4. Set only after that comment | Architect or project manager |
| Merged | The merge train merged the change into the default branch, and the run verified it there; see [definition-of-done.md](../definitions/definition-of-done.md), rule 5 | The train run only |
| Done | The definition of done holds: [definition-of-done.md](../definitions/definition-of-done.md) | Product owner only |
| Asked, Answered, Resolved | Questions only; see [questions.md](questions.md) | Business analyst (Asked, Resolved); product owner (Answered) |

The "Set by" column names roles; `tracker.statuses` in `project.json` is the
authority on which owner may set each status, and `owners` says who fills
each role. Ready and Not Ready exist only where the project has a separate
reviewer (`codex` in `project.json`) and its tracker lists them. A project
without them goes from Complete to Done once the change merges
([definition-of-done.md](../definitions/definition-of-done.md)), and every
rule below that names them is skipped. Merged exists only where the project
has a merge train (`train.mergedStatus` in `project.json`) and its tracker
lists it.

### Rules

1. **Only the project's status tool changes status.** Where the project has
   one, every role changes status with it and never by editing the tracker
   directly. The tool should refuse a status the caller's role may not set
   (`setBy`), and refuse Complete while any sub-issue blocks it (rule 3).
2. **Change status in the same turn as the event that changes it:** plan
   sign-off (Planned), work starting (In Progress), the push after the
   completion gate (Complete, and again after each Not Ready fix). New issues
   are added to the tracker as Todo (a Question as Asked) in the same turn
   they're filed, and the status is read back; an issue isn't filed until
   the read-back prints a status. When a task starts, set every ancestor that
   is still Todo or Planned to In Progress in the same call, and read each
   back.
3. **A parent is never Complete, or Done, while a child isn't.** Before
   setting a parent Complete, list its sub-issues (every page) and read each
   one's status. If any sub-issue, open or closed, isn't Complete, Ready or
   Done, the parent stays In Progress.
   This includes Needs Review sub-issues and holds under any parent: Feature,
   Requirement, Bug or Task. Question sub-issues don't count, open or closed;
   they hold back the start of work instead
   ([definition-of-ready.md](../definitions/definition-of-ready.md), rule 1).
   A parent whose only sub-issues are Questions counts as having none: it's a
   child task, and needs the change a task without sub-issues needs. It's
   never Complete merely because every sub-issue is a Question. Re-check every
   parent whenever a sub-issue is added or reopened, and move the parent back
   to In Progress. A parent is Done by the same rule as every issue: see
   [definition-of-done.md](../definitions/definition-of-done.md), condition 3.
4. **The reviewer's verdicts.** The reviewer reads each Complete item and
   either sets Ready or comments its findings and sets Not Ready. After Not Ready, the team fixes every necessary finding
   on the same branch:
   - if every finding was necessary, the task's Complete conditions are
     checked again at the new head and the task is set Complete again;
   - if any finding is unnecessary, the team fixes the rest, posts one
     comment justifying the unfixed finding with evidence, and sets Needs
     Review. The product owner reviews and instructs; agents don't rework the
     item until then.
5. **A change that stops meeting the Complete conditions goes back.** The
   definition of complete says when a Complete task returns to In Progress
   ([definition-of-complete.md](../definitions/definition-of-complete.md),
   rules 2 and 3); a Ready change whose only new head is a merge leaves its
   status alone, by the same rule.
6. **Questions have their own statuses and flow:**
   [questions.md](questions.md), "Statuses", holds them.

## Task issues

Each task in an approved plan is one sub-issue of its Requirement or Bug, and
one change closes it. The task issue's body, and the line each field takes,
are in [templates/task-issue.md](../templates/task-issue.md); that template is
the only definition of what a task issue holds. A task's budget, branch name
and dependencies are filled from
[budgets-and-reporting.md](budgets-and-reporting.md) and
[branching-and-queue.md](branching-and-queue.md), and its lane from
[risk-lanes.md](../definitions/risk-lanes.md). A task issue carries that
task's acceptance criteria only.

## Where the three definitions apply

| Point on the path | Status change | Definition | What it decides |
| --- | --- | --- | --- |
| Before work starts | Planned to In Progress | [definition-of-ready.md](../definitions/definition-of-ready.md) | Whether the task may be started and dispatched. Checked before the status moves to In Progress; a task that fails stays where it is and the failing condition is named |
| Before review | In Progress to Complete | [definition-of-complete.md](../definitions/definition-of-complete.md) | Whether the task may be handed to review. Checked at the change's final pushed head; a task that fails stays In Progress and the failing condition is named |
| After review | Complete, then Ready (or Not Ready, then Complete again, or Needs Review) | [definition-of-complete.md](../definitions/definition-of-complete.md) again, at every new head | Whether a task fixed after Not Ready may be set Complete again (status rule 4) |
| After the merge | Ready to Merged by the train, then Merged, Ready or Complete to Done | [definition-of-done.md](../definitions/definition-of-done.md) | Whether the issue is Done: the change is merged, and the product owner sets it |

A task passes through the points in that order. The definition of ready is
checked before work starts; the definition of complete at each head the task
is set Complete at; the definition of done at the merge. None of the three
definitions is restated here; each is the only definition of its own
conditions.

The order is Complete, then the train picks the task up, then Done. A task
that isn't Complete is never picked up by the train, so no criterion's
Complete condition may require the train merge
([definition-of-complete.md](../definitions/definition-of-complete.md),
rule 7). The merge commit is cited at Done
([definition-of-done.md](../definitions/definition-of-done.md), condition 1).

## Sources

- Issue types and hierarchy: the product owner, received by 17:27:47 EST on
  2026-11-11, "CRITICAL". This file replaces this project's backlog
  management skill's "Issue types and hierarchy".
- Dependencies of the same type under the same parent, and the blocking
  Question exception: the architect's ruling, 2026-11-11.
- Iterations: the product owner, received by 14:48:36 EST on 2026-11-11:
  "YOU CANNOT HAVE SUBTASKS IN A LATER SPRINT OF ITS PARENT!!!!"; relayed
  received by 16:42:50 EST: "Parent equals its last child's iteration"; and
  received by 14:54:01 EST: "(i) - move children earlier".
- The status table, who sets each status and the status rules: the product
  owner's stages, in this project's backlog management skill, "Status",
  which this file replaces. Only the product owner sets Done and Answered;
  only the reviewer sets Ready and Not Ready.
- A parent is never Complete while a child isn't, and Question sub-issues
  don't count: this project's backlog management skill, "Status", and the
  architect's rulings 1 and 2 on #1620; the product owner, received by
  02:16:43 EST on 2026-11-12: "it's not before a PR starts, it's before any
  work on the requirement starts".
- Task issues: this project's backlog management skill, "Task sub-issues",
  which this file replaces; the body is in
  [templates/task-issue.md](../templates/task-issue.md).
- Child tasks only: the product owner, received by 18:37:29 EST on
  2026-11-12: "for future reference **NEVER** work on the parent issue
  (Feature, Bug, Requirement, or Task). Always work on the child issues. The
  parent is finished when the children are finished."
- The three definitions: the product owner, approved at 19:34:30 EST on
  2026-11-12 (see each definition's own sources).
- Complete, then the train, then Done: the product owner, received by
  12:18:59 EST on 2026-11-24: "it must be Complete *before* it reaches the
  train. If it's not complete, the train never picks it up" (#2450).
- Generic wording: the product owner, received by 20:00:14 EST on
  2026-11-12: "make sure the instructions are clear but also can be applied
  to (and not restrict) other projects that don't have the same constraints
  or implications".
