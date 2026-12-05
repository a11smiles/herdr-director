# Code freeze

This file is the only definition of the code freeze: what stops, what carries
on, how the open pull requests are brought into one merge order, and what
releases the freeze. Branch names, where branches start and what every pull
request is based on stay in
[branching-and-queue.md](branching-and-queue.md); the freeze changes none of
them. Every role, skill and harness points here.

A code freeze is optional. Its rules apply only when `project.json` has the
`codeFreeze` key; a project without it runs no freeze. The key names the
project's note under `project/` (listed in `project/README.md`) that holds
its schedule and the product owner's words that set it; this file names no
times.

Where these rules name the Ready and Not Ready statuses and the reviewer
that sets them (rules 2, 3, 9 and 10), they apply only when the project has
a separate reviewer and a Ready status (`codex` and `tracker.statuses` in
`project.json`), as rule 2 of
[definition-of-done.md](../definitions/definition-of-done.md) says.

## Rules

Every rule below except rule 3 applies only when `project.json` has
`codeFreeze`. Rule 3, the queue, holds in every project, with or without the
key.

1. **Taking on stops; finishing doesn't.** A freeze doesn't freeze work. It
   stops each session from taking on new items. Every item a session is
   already working on, new work and Not Ready fixes alike, is completed.
   While the freeze holds, an agent that asks to take on a new item is told
   no, and the architect dispatches only items already being worked on.
2. **At the start, tell every running session.** The architect tells each one
   now: take on no new items; complete every item already being worked on;
   then bring every open pull request to ready, meaning QA passed, the Ready
   status set, checks green on the tracker's host and the pull request
   mergeable onto the default branch. A pull request whose issue is Needs
   Review, or waits on a product-owner decision, stays out of the chain, and
   the merge-order message names it. It stays out until he answers.
3. **The queue comes first, in every session.** Before any new work, a session
   fixes its open pull requests' merge conflicts, then the reviewer's Not
   Ready findings, then review comments. This holds outside a freeze too. The
   Not Ready findings are the issues `.claude/scripts/select-next.sh --stream
   <the session's stream label>` prints before any new issue; when it exits 3,
   select nothing and stop.
4. **Fix a conflict by merging into the task branch.** Merge the default
   branch into the task branch, following
   [branching-and-queue.md](branching-and-queue.md) rule 2. Resolve conflicts
   in the merge and push normally, with no rebase or force-push. Pull request
   bases remain the default branch under that workflow's rule 3.
5. **One merge chain.** Every pull request in the freeze is in one ordered
   chain, which the product owner merges bottom-up. The chain is a merge
   order and a replay: where each branch starts and what each pull request
   is based on stay as [branching-and-queue.md](branching-and-queue.md)
   rules 2 and 3 define them, and the freeze changes neither. Outside a
   freeze, the queue replay of
   [branching-and-queue.md](branching-and-queue.md) rule 4 applies instead.
6. **Build the chain as pull requests become ready.**
   - The architect sets the bottom as soon as one pull request is Ready and
     depends on no other open pull request.
   - Each other pull request goes in at its sorted place as it becomes ready:
     the earliest iteration first, pull requests that touch the same files
     adjacent. Once the bottom has been listed for
     merging, nothing goes below it.
   - A pull request put in ahead of others sends those above it back through
     the replay, and the catch-up of any branch that needs it follows
     [branching-and-queue.md](branching-and-queue.md) rule 2.
7. **Owners take their turn bottom-up.** The architect sends each owner its
   turn in order: fix any conflict with the current base on the branch
   (following rule 4's merge procedure), and confirm the pull request
   is mergeable onto the default branch. The next owner is sent its turn only after the
   previous one reports. Bases stay as
   [branching-and-queue.md](branching-and-queue.md) rule 3 defines them.
8. **An independent replay makes the chain conflict-free.** The architect
   dispatches one agent to replay the chain in a scratch clone, simulating the
   project's merge of each pull request onto the default branch in order. Any
   conflict goes back to the pull request's owner, who fixes it on that
   branch ([branching-and-queue.md](branching-and-queue.md) rule 4), and the
   replay checks the corrected head. Keep the existing stage receipt and delivery count for this work.
   At the fifth unsuccessful delivery, preserve the replay evidence and route the unresolved criterion
   through the Governor. The pull request stays ineligible for merging pending a verified correction.
9. **The product owner gets the merge order in two stages.**
   - The whole merge order, bottom first, each pull request with its number
     and title, goes to him only when every pull request in the chain is
     ready.
   - Before that, only the chain's bottom pull request is listed for merging,
     and only once it is Ready and its merge onto the default branch replays
     cleanly.
10. **Only an all-Ready chain releases the freeze.** Giving the product owner
    the merge order doesn't release it. Sessions may take on new items again
    only when one batched status query shows every pull request in the chain
    with the Ready status, set by the reviewer. Then the architect tells the
    sessions: items In Progress first, then the current iteration, each session
    taking its new item from `.claude/scripts/select-next.sh --stream <the
    session's stream label>`, which returns Not Ready issues before any new issue;
    when it exits 3, select nothing and stop.
11. **No agent merges.** The product owner merges the chain
    ([branching-and-queue.md](branching-and-queue.md) rule 6).

## Sources

- The queue comes first (rule 3): the product owner, received by 10:52:49 EST
  on 2026-11-10: "work that has been completed and sitting in the PR queue
  must take precendence otherwise it gets backed up and creates more drift."
- Historical source, superseded for rule 4: the team-orchestration skill's
  "PR queue and code freeze" prescribed rebuilding instead of merging the
  base in. The newer merge-commit ruling and queue catch-up procedure are in
  [branching-and-queue.md](branching-and-queue.md), rules 2 and 6 and their
  #1896 source; this project's receipt is also in its project note.
- What a freeze stops (rule 1), and the chain's purpose (rules 5 to 8): the
  product owner, received by 13:01:05 and 13:08:25 EST on 2026-11-10: "...
  bringing all current work to completion, and having a merge stack that can
  be merged without conflict", and "it doesn't freeze new work. it stops
  *taking on* new work. all work--new and "not ready"--that it's currently
  working on is completed". The full first quote, with its schedule, is in the
  project note.
- Where branches start and what they're based on (rules 5 and 7):
  [branching-and-queue.md](branching-and-queue.md) and its sources,
  including Q-branching (approved at 19:34:30 EST on 2026-11-12), which
  replaces the earlier rule that each branch holds the previous pull
  request's head.
- Merging without conflict (rules 5 and 8): the product owner, received by
  21:49:57 EST on 2026-11-10: "Every PR must be able to merge WITHOUT conflict
  with the previous PR in the queue".
- Listing the bottom of the chain early (rule 9): the product owner, received
  by 16:45:19 EST on 2026-11-10: "F8: approve", on "Allow merging the bottom of
  the chain while it's Ready, before the whole chain is".
- Only an all-Ready chain releases the freeze (rule 10): the product owner,
  received by 15:54:29 EST on 2026-11-10: "all items must have a Ready state in
  order to release the freeze".
- Generic wording: the product owner, received by 20:00:14 EST on 2026-11-12:
  "make sure the instructions are clear but also can be applied to (and not
  restrict) other projects that don't have the same constraints or
  implications".
- The freeze applies only with the `codeFreeze` key: the architect's
  portability criterion on this task, 20:00:14 EST on 2026-11-12: "A rule
  that depends on an optional part (... a code freeze) applies only when
  project.json has that key, and says so."
