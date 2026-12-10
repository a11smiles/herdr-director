# Branching and the PR queue

This file is the only definition of how task branches are named, where they
start, what every pull request is based on and who merges. The queue replay
before Complete is condition 8 of
[definition-of-complete.md](../definitions/definition-of-complete.md). Every
role, skill and harness points here.

The project is trunk-based: one default branch (`repository.defaultBranch` in
`project.json`), and every change reaches it through its own pull request.

## Rules

1. **One branch per child task.** Each child task gets one branch named
   `issue-<task>-<slug>`: the task's issue number, then a short slug of what
   the task does. A task issue may carry a `Branch:` line; when it does, use
   that name. To change a name later, edit the issue's line; never delete or
   rename a branch that already exists. A plan lists one branch per task,
   never one per issue, and a parent (a Feature, Requirement, Bug or Task
   with children) never gets a branch of its own: its children do.
2. **Branch from the default branch; pull requests never stack.** Create the
   branch from the current head of the default branch, fetched first, so the
   task starts from what is already merged. A branch never starts from, or
   merges, another pull request's head, even when the task needs that
   change: the task waits until the change is on the default branch, naming
   it in its blocked-by list. To bring a branch current, merge the default
   branch into it with a plain merge: resolve conflicts in the merge, retain
   merge commits, and push normally; never rebase or force-push for it. The
   files the project lists under `hotFiles` in `project.json` follow
   [hot-files.md](hot-files.md); this applies only when `project.json` has
   `hotFiles`.
3. **Every base is the default branch.** A pull request is always opened
   with the project's change-opening tool, against the default branch.
   Never open or leave a pull request based on another pull request's
   branch; if one is, retarget it to the default branch. A tool that opens
   each pull request on the branch below it (a "stack submit") isn't used
   for this.
4. **The queue replay comes before Complete.** The creation-order merge replay
   of the open changes, read from the tracker's open-change list, must pass
   before a task is set Complete; condition 8 of
   [definition-of-complete.md](../definitions/definition-of-complete.md)
   defines it and its evidence. A conflict is fixed on the task's branch, then
   the replay runs again at the new head. This replay is `queue-sim`, the
   conflict check for unmerged work: it replays open changes by design.
   The train's replay is a different one, `merge-replay`
   (`scripts/merge-replay`), which applies only the merges that landed on the
   default branch since a base, once and in merge order, and never an open or
   closed-unmerged change. It gives each input one outcome. A PR merge on the
   default branch's first-parent line is applied as its change from its first
   parent, so what only the merge commit holds is applied too; a train merge
   lists the PRs it contains under it, those that fast-forwarded onto the train
   included. Every other input is skipped with one reason: `already in base`
   (reachable from the base), `contained in #<n>` (brought in by PR merge #n,
   such as a PR merge that is on the default branch only inside a train; #n is
   applied in its place, once), `main into train` (a merge commit that is not a
   PR merge whose second parent is on the default branch's first-parent line,
   such as `Merge branch 'main' into train/x` or `Merge remote-tracking branch
   'origin/main' into train/x`: it brings nothing new), `not a PR merge` (any
   other merge commit, such as a `Merge commit '<sha>' into train/...` child
   reached by its SHA: its content is applied through the train merge that
   holds it) or `duplicate`. An input that can't be resolved to a commit on the
   default branch is refused, naming it: an unknown SHA, a SHA off the branch, a
   PR number the host doesn't know, and a PR number with no merge commit on the
   branch whatever its state (an open PR, a closed PR even when its head is on
   the branch, a merged PR without a merge commit). A refusal prints nothing
   else. The report has a `landed:` line: the PR of each applied merge and each
   PR listed under it, never a skipped input. It is what landed since the base,
   not the new train's Included PRs, which are the Ready PRs whose head merge
   changed the train.
5. **The change merges without conflict once the ones ahead of it merge.** The
   ones ahead of it are the changes in the tracker's open-change list that
   were opened before it.
   The tracker's host must report the pull request mergeable onto the default
   branch before hand-off.
6. **The product owner merges with merge commits.** The product owner merges
   pull requests into the default branch with merge commits. No agent merges
   a pull request or sets a change Done, with one exception: where the
   project has a merge train ([merge-train.md](merge-train.md)), the merge
   train workflow's Codex run merges the train pull request, which merges
   every pull request in it, once every matrix row passes on it. The train
   branch is force-pushed only when it is rebuilt.
7. **One PR, one task.** A pull request has exactly one closing keyword, for
   exactly one task; every other issue it mentions is a `Refs #<n>` line. So
   an issue with sub-issues cannot get a PR: open-pr.sh refuses it, and that
   is by design, not a defect to work around. When a guard or fix is needed for
   a task that has sub-issues, the work files a sub-task for that guard or
   fix and opens the PR for that sub-task (the precedent is #2281 and #2283).
   PRs are opened only against Tasks, never against a Feature, Bug,
   Requirement or Question; open-pr.sh and delivery-check enforce it. A
   `Refs #<parent>` line to a Feature, Requirement or Bug stays allowed: a
   reference is not an association. Two scripts enforce this. open-pr.sh refuses a task with sub-issues, open
   or closed, and a body that closes the same issue twice. delivery-check.sh,
   which Complete runs, refuses a body without exactly one closing keyword
   for the task. Those refusals name this rule and this file. A train pull
   request is exempt from the task-PR title, the one closing keyword and the
   project's change-opening tool: it closes no task of its own.

## Sources

- No stacks (rule 2): the product owner, received by 22:18:39 EST on
  2026-11-16: "I cannot have PRs building off each other"; the rulings on
  #2456, received by 12:49 EST on 2026-11-24, which retire the stacking
  rules, since the train owns merges. The train merge by Codex, the train
  pull request's exemptions and the train branch's force-push (rules 6 and
  7): the same rulings.
- Merge commits and catch-up merges (rules 2 and 6): #1896,
  acceptance criterion 3 and the product owner's words: "for 1759: I prefer
  git merge commits, not rebase"; "Merge commits everywhere". Relayed by
  session B; received by 00:10:12 EST on 2026-11-14 by session B and by
  00:11:01 EST by the architect. These supersede the earlier rebase answers
  retained in that issue's historical record.
- Base always the default branch: the product owner, approved at 19:34:30
  EST on 2026-11-12 under Q-branching: "branch from main unless the task needs
  another open PR's code; base always main". Its exception for another open
  PR's code is retired by the no-stacks ruling above.
- Every pull request merges into the default branch: the product owner,
  received by 14:19 EST on 2026-11-11: "The rule is that **EVERY** PR merges
  into main".
- Merging without conflict: the product owner, received by 21:49:57 EST on
  2026-11-10: "Every PR must be able to merge WITHOUT conflict with the
  previous PR in the queue".
- The replay before Complete: condition 8 of
  [definition-of-complete.md](../definitions/definition-of-complete.md) and its
  sources.
- One PR, one task (rule 7): issue #2331, the product owner's requirements,
  received by 16:58:49 EST on 2026-11-19.
- Generic wording: the product owner, received by 20:00:14 EST on 2026-11-12:
  "make sure the instructions are clear but also can be applied to (and not
  restrict) other projects that don't have the same constraints or
  implications".
