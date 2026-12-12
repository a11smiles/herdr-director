# The code freeze in multipli

The rules are in [../workflows/code-freeze.md](../workflows/code-freeze.md).
The adopted project leaves the optional `codeFreeze` key absent. Its active
Herdr jobs are recorded in [schedules.json](schedules.json) and described in
[the project schedule](../../.claude/scheduled-jobs.md). The owner's freeze
policy is retained here for use when the project enables it.

- The specified freeze times are 06:00 and 18:00 local (#1448). A freeze starts
  the workflow's rule 2 and ends only by its rule 10.
- The policy calls for one outstanding one-shot at the next specified time.
  Each run records its successor before it proceeds. While the policy is
  inactive, the Director has no freeze job to start or rearm.
- The product owner, received by 13:01:05 and 13:08:25 EST on 2026-11-10:
  "follow this "code freeze" process every 12 hours ... a schedule of 6am and
  6pm ... bringing all current work to completion, and having a merge stack
  that can be merged without conflict", and "it doesn't freeze new work. it
  stops *taking on* new work. all work--new and "not ready"--that it's
  currently working on is completed".
- The product owner merges with merge commits (product owner, received by
  00:10:12 EST on 2026-11-14: "for 1759: I prefer git merge commits, not
  rebase"; confirmed "Merge commits everywhere"), so the workflow's rule 4
  applies: fix a conflict by merging the previous PR's head or `main` into
  the task branch and pushing normally, with no rebase or force-push.
- The reviewer that sets Ready is Codex (`owners` and `codex` in
  `../project.json`).

The original job and orchestration instructions are recorded in
`.claude/scheduled-jobs.md` and `.claude/skills/team-orchestration/SKILL.md`
at project revision `3080e9df5a8a884809bccf546a71262215c46203`.
