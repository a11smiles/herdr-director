# Archived CronList test inputs

## 1. Archived job

Cron: `11,41 * * * *`

Prompt:

> Architect: run `date '+%H:%M:%S %Z'` alone, then run the status query below.
> Follow [architect sections 5 and 6](../.process/roles/architect.md#5-qa-and-findings)
> and [issue-lifecycle](../.process/workflows/issue-lifecycle.md) for the review/fix loop,
> disposition and decision queue. Use the rate-limit operations linked above.
> Read open PR review comments with `gh api repos/DiscipledChurch/multipli/pulls/<n>/comments`
> and `/reviews`; read each Not Ready issue's comment with `gh issue view <n> --comments`.
> The comment export destination is the scratchpad. Use `set-status.sh` for the resulting status and the
> canonical branching workflow for delivery. If nothing is Not Ready (`.claude/scripts/select-next.sh
> --stream <this session's stream label>` prints no `not-ready` line; Not Ready issues come
> before any new issue; when it exits 3, select nothing and stop), log one line to `.plans/state-events.log` and stay quiet unless work is in progress.

## 2. Archived job

Cron: `17 * * * *`

Prompt:

> Architect: hourly progress report. Run `date '+%H:%M:%S %Z'` alone. Use the rate-limit operations above.
> Follow [budgets-and-reporting](../.process/workflows/budgets-and-reporting.md#the-scheduled-report)
> and [architect section 6](../.process/roles/architect.md#6-integrate-and-report).
> Read `.plans/STATE.md` with `state.sh show`, run `.claude/scripts/select-next.sh --stream <this
> session's stream label>` and report its Not Ready issues first,
> before any new issue (when it exits 3, select nothing and stop), then run job 1's Needs Review query and
> `gh issue list --state open --limit 10 --json number,title,author,createdAt`.
> Build the report from those results. For the merge-order presentation, follow
> [code-freeze](../.process/workflows/code-freeze.md). Run
> `.process/scripts/director-state stall-watch report --watch .plans/director/stall-watch.json` and put every line it prints in
> the report.

## 3. Archived job

Cron: `43 9 * * *`

Prompt:

> Architect: run `date '+%H:%M:%S %Z'` alone. Follow
> [performance-coach](../.process/roles/performance-coach.md) and the retained
> [team-performance-review](skills/team-performance-review/SKILL.md) procedure.
> Check `.plans/STATE.md` for an earlier running performance-coach; retire it
> first with TaskStop, then `state.sh agent-stop` if its row is still Running.
> Dispatch a fresh performance-coach. Its window starts where the prior review
> ended in `.coaching/CHANGELOG.md` and ends now. Supply this session's transcripts
> under the `~/.claude/projects/` folder named for its working directory and
> `.plans/state-events.log`; tell it to read `.coaching/performance-coach.md` first.
> Relay coaching with SendMessage and handle architect coaching and proposals
> under [architect section 4.5](../.process/roles/architect.md#4-route).

## 5. Archived job

Schedule: a one-shot `CronCreate` (`recurring: false`) pinned to the next

Prompt:

> Architect: code freeze, <06:00 or 18:00> run. FIRST schedule the next run:
> a one-shot CronCreate (`recurring: false`) at the next 06:00 or 18:00 local
> with this same prompt and that run's time. Then run `date '+%H:%M:%S %Z'` alone.
> During a gh-gate hold in either bucket, use the rate-limit operations above:
> git only apart from their single recovery read, and a one-shot for the hold's end.
> Execute [code-freeze](../.process/workflows/code-freeze.md) and its linked
> [project operations](../.process/project/code-freeze.md), including the session
> notifications, owner turns, independent scratch replay, merge-order message
> and batched status query before release. Retarget with `gh pr edit --base main`;
> the workflow governs branch moves and pushes.

## 6. Archived job

Cron: `53 * * * *`

Prompt:

> Architect: hourly Question sweep. Run `date '+%H:%M:%S %Z'` alone. Use the rate-limit operations above.
> Follow [questions](../.process/workflows/questions.md), including its sweep,
> follow-up, resolution and ownership rules. Dispatch the business analyst for
> only the Answered Questions listed by the query below, across every iteration
> and none, and read only those with `gh issue view <n> --comments`.
> At creation substitute this session's stream label for `stream:<stream>`:
> one of the `labels.stream` labels in `.process/project.json`.
> Record each new answer in the concerned item's criteria (its parent Feature,
> Requirement or Bug, or an older Question's Task; for a parentless Question,
> its own comments, telling the architect so the business analyst can link it).
> Quote the product owner's comment verbatim with its time and reply in plain
> words saying what was recorded. Use `set-status.sh <n> Asked` for follow-ups,
> or `set-status.sh <n> Resolved` only after the workflow's final date-stamped
> comment. The workflow governs who sets Answered and closes the issue.

## 7. Archived job

Schedule: a one-shot `CronCreate` (`recurring: false`) pinned to the time the

Prompt:

> Director: run `.process/scripts/director-state stalls --state <the Director's
> state file> --activity .claude/scripts/director-activity.sh --log
> .claude/scripts/director-log.sh --last-run .plans/director/last-stall-check.json`.
> Its first action, before anything else: read the last line it printed,
> `next check due <time>`, a whole minute in the future, and schedule the next run as a one-shot CronCreate
> (`recurring: false`) at exactly that minute with this same prompt (when it printed no
> such line, at the next whole minute that is 15 minutes or more from now). Never leave the chain without a next
> one-shot. It lists every In Progress issue with its last activity, logs one line each to
> `.plans/state-events.log` and prints a `blocker #<task> ...: stalled` line for
> each stalled issue; escalate each by [director](../.process/roles/director.md)
> item 8. Exit 3 means the activity read or an escalation failed (the failure is
> in the log; the next check retries it). Use the rate-limit operations above.

## 8. Archived job

Cron: `7,37 * * * *`

Prompt:

> Director: run `.process/scripts/director-state stall-watch check --watch .plans/director/stall-watch.json --last-run
> .plans/director/last-stall-check.json`. When it prints `alive:`, do nothing more.
> When it prints `dead:` and `restart:`, run `CronList` and `CronDelete` every
> job-7 one-shot still listed, so at most one is ever pending. When `CronList` or any
> `CronDelete` fails, don't run `CronCreate` (a job-7 one-shot may still be pending, and a
> second would start a second chain): run `stall-watch restarted` with `--failed` and the error, and
> end this run; the next run of this job retries. Otherwise run
> `date '+%H:%M:%S %Z'` alone right before `CronCreate`, and `CronCreate`
> a one-shot (`recurring: false`) at exactly the minute the `restart:` line prints, with job
> 7's prompt, unless that minute has started or passed by that clock: then at the next whole
> minute that is still in the future. Then run `.process/scripts/director-state stall-watch restarted --watch
> .plans/director/stall-watch.json --last-run .plans/director/last-stall-check.json --log
> .claude/scripts/director-log.sh --ok`, or with `--failed "<the error>"` when CronList, CronDelete or CronCreate failed
> instead of `--ok` (the failure is logged and shown in the next progress report;
> the next run of this job retries, because the chain is still dead). When the check
> exits 2, the watchdog wasn't started: say `/start-timers` is needed. Use the rate-limit operations above.
