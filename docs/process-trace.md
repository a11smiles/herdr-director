# Trace: from `start` to the merge train

This page follows one journey through the shipped code and documentation, with `file:line` evidence taken from the repository at the head this page was written against (paths are relative to the repository root; `.process/` is the shared kit, `director/` the Herdr-side helpers). It is project-neutral: nothing below depends on one project's name, tracker layout or install path.

The journey the owner requires: a person opens a session in Herdr, types `start`, and the Director works through the backlog, starting the next three issues, one session per issue, an architect over each; each architect launches its dev, QA and review tabs; the train then picks up the finished pull requests.

`process-development/tests/unit/test_start_to_train_rehearsal.py` proves the launch half of this hermetically (see [Rehearsal](#rehearsal)). The conclusions, defects and the exact remaining gaps are at the end.

## Summary

| # | Stage | Where it lives | Works? |
|---|---|---|---|
| 1 | `start` reaches the project Director | `director/bin/director-start`, broker `open-director` | Yes, proven by the rehearsal |
| 2 | The Director session exists and is owned | `broker_cli.attach_director`, `open_director`, `director-session` | Yes for both paths (adopting the typing session; launching a managed session) |
| 3 | Backlog intake and selection of the next three | `tracker.selection_queue`, `scope_intake`, `bootstrap.first_action` | Yes. The first `start` adopts the existing backlog (D1, D2) |
| 4 | One session and one architect per issue | `issue_team.assign`, `effects.deliver`, `herdr.helper` | Yes |
| 5 | The architect launches plan reviewer, developer, conformance reviewer, QA | `issue_team.member_request`, `director_channel.dispatch_member`, `process-director dispatch-role` | Yes, one tab per specialist in the issue's space, parented to the architect |
| 6 | PR, review, train | `job_cli.collect_due`, `train_candidates`, `assembly_service`, `promotion` | Scheduling and inventory proven. Build and promotion need Docker and a hosted repository, so they remain a live-run item |
| 7 | Every wait | listed in [Where it waits](#7-every-point-where-it-waits-for-a-human-or-a-tool) | n/a |

## 1. `start` in an ordinary Herdr session

1. `~/.claude/CLAUDE.md` (installed from `director/agent-instructions.md:4`) tells an ordinary session to run `director-start` when the person types `start`. For Claude sessions the same request is also caught by a `UserPromptSubmit` hook whose command is `director-start --claude-prompt` (`director/bin/director-automation:229`). The hook needs the prompt to be exactly `start` and a Herdr terminal (`HC_TERMINAL_ID`), and it stands down inside a managed container (`director/bin/director-start:114-116`).
2. The hook does not do the work itself. `submit_start` (`director-start:90-106`) takes a per-session lock, starts the same helper detached with its output in `~/.process/state/start-requests/<hash>.log`, and answers the hook at once with `{"continue": false, "stopReason": "Director start submitted for <project> in <terminal>."}` (`director-start:126`). A second `start` while one is pending reports "already pending".
3. `route` (`director-start:17-87`) does the delivery:
   - resolves the project from the checkout (`runtime.config.project_binding`, `.process/runtime/config.py:44`) and the broker registration from `~/.process/brokers/<sha256(slug)>.json` (`config.py:36`), refusing an unregistered checkout or a terminal that is not the registered live project terminal (`director-start:26-35`);
   - reads the signed journal with `process-broker state` (`:38`); if the project's previous local Director has finished it retires that ownership with a signed `retire` event (`:49-58`);
   - asks the broker `open-director --terminal <this terminal>` (`:59`), then verifies the terminal is live, carries the `process.director=<receipt>` label and sits in the registered checkout (`:62-69`);
   - when the launch records a `caller` (the normal case: the typing session itself becomes the Director) it runs `process-director start` against that Director's private mailbox with a 1805 s timeout and prints the broker's first queue decision (`:70-83`). Otherwise, for a Director that was launched separately, it sends the word `start` to that terminal with `hc send` (`:84-87`).
4. The message path is a file mailbox, not a socket: `process-director` writes `request` into the mailbox `requests/` folder and polls `replies/` (`.process/bin/process-director:57-90`). From an ordinary session it finds the mailbox by calling `director-start --caller-mailbox` (`process-director:44-51`, `director-start:119-121`). The serving broker polls the mailbox every second (`director_channel.py:557-581`), checks the request comes from the terminal and process identity recorded in the signed launch (`director_channel.py:606-640`), and answers `start` by applying its own signed `start` event (`director_channel.py:876-898`).
5. `start` has side effects: `activate_start_defaults` (`registration.py:508-522`, wired at `broker_cli.py:519-521`) turns every unset delivery switch in the broker configuration on once an authenticated live start exists: `dispatchEnabled`, `trainEnabled` and `sessionTimersEnabled` (`registration.py:497`). **This is the moment the train and the session timers are armed.**

Preconditions, none created by `start`: a registered machine profile and broker registration (`process register`, `registration.py:525-626`), signing keys and allowed signers, a journal remote with protection (`registration.py:382-500`), `hc` and `herdr-app` on `PATH`, and the agent-instruction block in the user's `CLAUDE.md`/`AGENTS.md` (installed by the Director mod's Agent Instructions action). A Codex or Copilot session has no hook; it relies on the instruction text alone.

## 2. The Director session

Two ways to get a Director, both through `process-broker open-director`:

- **Adopt the typing session** (`attach_director`, `broker_cli.py:278-337`). The terminal must be the caller (`HC_TERMINAL_ID`), a live Claude, Codex or Copilot agent in the registered checkout and not itself a worker (`:299-309`). The broker records `directorLaunch={id, machine, state: "attaching", terminal, caller}`, labels the terminal `process.director=<receipt>` with `hc label` (`:317-321`), creates the private mailbox (`:316-319`), re-verifies the caller identity (`:322-325`) and marks the launch `launched`. `director.claim` (`director.py:240-264`) then makes the terminal the owner and bumps the epoch. Live ownership by another terminal is never taken over (`:252-253`).
- **Launch a managed Director session** (`open_director`, `broker_cli.py:340-356`). The broker reserves a receipt in the journal first (`director.open_session`, `director.py:124-175`), then runs `director-session --cwd <checkout> --name <name> --receipt <receipt> -- <docker run ... claude start>`. `director-session` (`director/bin/director-session:1-48`) calls `hc run --bg --json` with `herdr.space`/`herdr.tab` labels (that is what makes a new sidebar session) and `process.director=<receipt>`. After an uncertain launch the broker only reads Herdr back and never sends again (`director.py:124-126`).

What the Director reads. The harness prompt for the `director` role is the single word `start` (`runtime/harness.py:18`). Guidance: `roles/director.md` (27 lines: owns one project in one session; on `start` run `process-director start`; after a context clear run `process-director resume`), `guide/director.md` (commands) and `guide/herdr.md:11` (three distinct issues by default, one sidebar session each, one tab per role and issue). A managed Director gets these mounted at `/run/process-guidance` (`skills.py:55-85`, requires `hc --skill` and `herdr-app --skill` to answer). An adopted ordinary session only has what its own instruction file says plus whatever `process-director start` returns (the recovery brief and `bootstrap.action`).

## 3. Backlog intake and selection

The first `start` reply's `bootstrap.action` comes from `first_action` (`bootstrap.py:144-260`), which `attach_bootstrap` runs on the broker's own thread (`director_channel.py:900-910`) and which then repeats on a one-minute heartbeat (`scheduled_bootstrap`, `director_channel.py:205-229`; `wakeAt` is "now" after a launch and the next minute boundary otherwise, `bootstrap.py:246-248`). So the Director does not wait for a human to ask for the second and third issue.

Order of decisions in `first_action`:

1. Dispatch switch off: `observe-project-hold` (`bootstrap.py:182-184`).
2. Existing unfinished deliveries, or registered Tasks still waiting for their architect, are reconciled before anything new (`:170-194`, `:197-207`).
3. Intake paused (`pause-intake`): `no-eligible-task` (`:208-209`).
4. Capacity check `require_capacity` (`:211`, `broker.py:28-33`), then `channel.select` (`:216`).

`select` (`director_channel.py:474-520`) reads the registered GitHub Project through `gh` (`tracker.py:12-47` for the two GraphQL documents, `:57-111` for the paged read with duplicate, count and cursor checks) and builds the queue:

- Candidates are open `Task` issues whose Project iteration is the current one, whose status is `Not Ready` or `Planned` (`tracker.py:182-186`). The "current iteration" is the one containing today (`tracker.py:151-155`) unless `director.settings.iteration` selects one by title (`iteration.py:21-28`).
- **Ordering** is `(status != "Not Ready", parent not already active, parent is None, parent number, createdAt, issue number)` (`tracker.py:190-194`). So: rejected work (`Not Ready`) first; then Tasks whose Requirement already has work in progress; then Tasks without a parent; then by parent number; inside a parent oldest filing first.
- Each row is validated against live data before it is taken: criteria must be numbered in order (`scope_intake.py:135-139`), the Task must be unchanged between two reads (`:404`), the project's readiness checks must pass (`ready_in_checkout` -> `scripts/ready-check`, `tracker.py:208-247`: no non-Question sub-issues, no open Questions, no `blocked` label, native blockers delivered, exactly one `Lane:` line). A failing row is skipped, never blocking later ones (`scope_intake.py:397-398`, `:458-463`). With a managed board (`tracker.statuses`) the shared defaults also turn on `requirementSizing` and `requirementCoverage` (`settings.py:132-134`), which add a Requirement-coverage review before a Task may start (`analyst.task_review`, `scope_intake.py:399-403`).
- **Start group.** When capacity allows, the selected Task and its same-parent siblings are registered together (`scope_intake.start_group`, `:314-337`; `admit_sibling`, `:287-311`) and launched concurrently (`bootstrap.dispatch_start_group`, `:101-122`). Tasks of other parents are picked up by the next heartbeat cycle.

**Where the "three" is defined and enforced.**

- Default: `director.settings.sessionCap: 3` in `.process/config.json:81`; documented at `guide/herdr.md:11`.
- Per-project override: `director.settings.sessionCap` in the project's `.process/project.json`, validated as a whole number >= 1 (`scripts/director_settings.py:99`, `registration.py:577-580`), copied into the broker configuration at registration (`registration.py:595-596`) and read live by `BrokerRuntime.project_capacity` (`broker_cli.py:449-461`).
- The unit counted is a distinct **issue**, not a terminal: `occupied_issues` (`director.py:267-308`) counts live terminals plus every registered Task that is not complete, in a recovery stage or awaiting a split, plus unsettled actions of the current epoch and running PR reviews. All tabs of one issue share one slot (`guide/herdr.md:11`). A sidebar session that is idle still counts.
- Enforcement points: `require_capacity` before selection (`bootstrap.py:211`, `broker.py:28-33`), `free_slots` when registering a group (`scope_intake.py:350`, `:467-474`), `admit_team` again at architect launch (`issue_team.py:60-65`), and a deliberate "at capacity" wait state `reconcile-existing-action` so nothing is started until a slot is released (`bootstrap.py:185-194`, `still_at_capacity`, `:130-141`).
- When a developer reports `WAITING`/`BLOCKED`, the delivery watcher admits a replacement and the waiting session keeps counting until released (`guide/director.md`, "The delivery watcher ...").

**The cutover rule (opt-in).** By default the first intake adopts the existing backlog (`adoptedBacklog`, D1). With `director.settings.holdExistingBacklog` the broker records the newest issue number and a timestamp as `scopeIntake` (`scope_intake.py:102-117`, with the cutoff read at `:56-68`). Any `Planned` Task whose number is at or below that number, or that was created before that instant, is classified legacy (`:387-396`) and is never auto-registered; it is reported as `reconcile-existing-task-history` (`:419-420`) and needs a signed scope decision (`broker.py:768-770`, "pre-cutover work cannot acquire a new Task budget"). See D1.

## 4. One session and one architect per issue

`dispatch_start_group` (`bootstrap.py:101-122`) calls `DirectorChannel.dispatch` -> `assign_team` -> `issue_team.assign` (`director_channel.py:254-264`, `issue_team.py:89-147`):

1. `admit_team` (`issue_team.py:30-86`) reserves one `issue-team` action per (project, epoch, issue) in the signed journal, re-checks ownership, the iteration and the cap, and records the assigned agent from `targets.refinement`. The action id is a hash of project, epoch and issue, so a repeat returns the same receipt.
2. The send is two-phase (`effects.deliver`/`send_reserved`, `effects.py:45-125`): the reservation is committed, then a `send-claimed` right is committed, then the launch runs. A failure after the claim is never re-sent blindly; `reconcile_launch` (`effects.py:128-145`) reads Herdr back by the `process.action` label.
3. The launch (`issue_team.py:90-147`): pin the task source to the default branch tip (`task_source.prepare_source`, `task_source.py:23-52`), build a read-only checkout (`workspace.checkout`), mount the worker kit and a per-action grant with its own signing key (`worker_receipts.issue_grant`, `worker_receipts.py:~177`), and `hc run --bg --parent <Director terminal> --name architect-<action> --cwd <checkout> --label process.action=<receipt> --label process.project=<slug> --label herdr.space=issue-<hash>-<issue> --label herdr.tab=agent-<role>-<issue>-<receipt> -- docker run ... claude ...` (`herdr.helper`, `herdr.py:45-76`; `send_herdr`, `effects.py:17-24`). The harness, role and model come from the registered stage target (`registration.STAGE_TARGETS`, `registration.py:24-41`; refinement is `claude` / `application-architect`). Docker is only an argument of that `hc run`; the broker never executes it.
4. The result is one Herdr space per issue (`herdr.space=issue-<hash>-<issue>`), named "<repo> #<issue>" by the desktop (`herdr.name_desktop_worker`, `herdr.py:79-111`), with the architect as its first tab.
5. The architect acknowledges with `process-worker ack`, which signs `ack` for exactly this receipt; the broker's receipt collector applies it (`worker_receipts.receive`, `:510-546`). Its brief is the text at `issue_team.py:98-107`: acknowledge, read `process-director resume`, request each specialist with `process-director dispatch-role <issue> <role>`, never declare a specialist's result.

## 5. The architect launches the team

The architect's only channel is a private mailbox in its own grant: `PROCESS_DIRECTOR_REQUESTS=/run/process-outbox`, `PROCESS_ISSUE_TEAM_MAILBOX=1` (`issue_team.py:137-141`). `service_request` (`issue_team.py:475-501`) reads `request-<nonce>` files, and `member_request` (`:150-181`) accepts only `resume` and `dispatch-role` for that architect's own issue while its lead action is acknowledged.

`dispatch_member` (`director_channel.py:266-326`) maps the requested role onto the registered next stage and refuses any other role with `requested role differs from the registered next stage` (`:314-317`, exit status 5 on the client). The stages in order, from `team_status` (`issue_team.py:236-296`) and `STAGE_TARGETS`:

| Stage | Registered role (default) | Where it runs | Gate before it may start |
|---|---|---|---|
| refinement (plan draft) | `application-architect` | **inside the architect's own tab**, no new terminal (`performs_in_lead`, `issue_team.py:202-208`) | none |
| plan | `codex-plan-reviewer` | new tab `agent-plan-reviewer-<issue>-<receipt>` | a submitted candidate plan |
| development | `developer` | new tab `agent-developer-<issue>-<receipt>` | an approved plan; the start gate `startTask` when the board is managed (`broker_cli.py:480-487`, `issue_team.development_handoff`) |
| conformance | `codex-plan-reviewer` | new tab (same role, stage `conformance`) | a verified developer head |
| qa | `codex-qa-analyst` (Trivial lane: architect self-check) | new tab `agent-qa-analyst-<issue>-<receipt>` | conformance approved |
| completion (PR) | `application-architect` | inside the architect's tab | independent QA approved |
| security, delivery review | `codex-reviewer` etc. | hourly job / published PR | a published PR |

Every stage turn is a budgeted receipt: at most five per Task and stage, carried across context clears, renames and replacement workers (`dispatch.py:184-241`, `roles/director.md`). A worker settles with `process-worker settle <approved|revision-required|referred-to-owner>`; the broker verifies the evidence (the developer's commit range, scope, `Lane:` line and `refs/notes/agent` attribution are checked in `bin/process-worker:337-417` and `artifacts.import_head`, `artifacts.py:30-100`), then advances the stage. After an approved QA the architect prepares the PR (`completion` brief at `broker_cli.py:129-143`), and the registered writers move the Task to Complete once every delivery gate holds at the published head.

Role definitions are the files under `.process/roles/` (`architect.md`, `developer.md`, `reviewer.md`, `qa-analyst.md`, `business-analyst.md`, `performance-coach.md`, `designer.md`, `document-writer.md`, `project-manager.md`, `director.md`), the workflows under `.process/workflows/` (`plan-approval.md`, `issue-lifecycle.md`, `delegation.md`, `questions.md`, `merge-train.md`, ...) and the skills under `.process/skills/`.

## 6. From pull request to the merge train

1. **Delivery.** After QA the architect publishes the PR (`open-pr.sh`, `new-issue.sh`, `set-status.sh` are the registered writers: `.process/config.json:scripts`). The hourly `completed-work-review` job runs the independent reviewer (`codex-reviewer`) on each Complete Task's exact PR head and records `Ready` or `Not Ready` with a machine verdict comment `<!-- review-verdict head=<sha> verdict=<status> at=<time> -->` (`train_candidates.py:21`, `roles/reviewer.md`, `workflows/issue-lifecycle.md`).
2. **Schedule.** The jobs and their times are in `.process/config.json:schedules` (and `.process/policy/jobs.json` for the role/group): `completed-work-review` at minute 0, `train-build` at minute 17, `train-promotion` once per wall time at the configured promotion times `01:30` and `13:30` in `train.timeZone` (default `America/New_York`), plus the session timers `progress` :17, `stall-watchdog` :07 and :37, `review-repair` :11 and :41, `question-sweep` :53 and `coaching` 09:43. `scheduler.due`/`latest_due` (`scheduler.py:14-53`) compute the slots; the broker's `collect_due` (`job_cli.py:86-119`) only runs while the signed owning Director is live and the matching switch is on, catches up the latest missed slot per job within one day, and dedupes by `<project>/<job>/<UTC minute>` slot.
3. **Pickup.** For `train-build`, `collect_job` (`job_cli.py:122-150`) reads the Ready column (`status_queue`), and `train_inventory` (`train_candidates.py:97-153`) resolves each Ready Task to its single open, non-draft PR against the default branch whose head equals the head named by the latest Ready verdict; stale or missing verdicts are listed in `excluded`. Candidates are ordered by PR creation time, then number (`:140-147`). The slot's inventory digest and issue list are written to the signed journal (`jobs.collect_delivery_queue`, `jobs.py:114-160`) before any builder acts.
4. **Build and promotion.** `AssemblyService`/`PromotionService` (`assembly_service.py`, `promotion.py`) build the train branch from the candidates in order, run the project's build commands in the worker container image, and at the promotion time run every QA matrix row once on the train and merge. The rules are in `workflows/merge-train.md` (note the opening lines: the train applies only to a project whose `project.json` has `codex` and `train`). Failures drop a PR to Not Ready (`train.dropStatus`) and set up a repair assignment back to its architect (`review_repair`). On success the train operator sets `Merged`; `Done` is set only by the product owner (`config.json` board policy, "Only the user sets Done").
5. **Evidence the loop closes.** `task_completion` / `completion-evidence` verify tracker status, PR head and validation at the final head (`guide/director.md`, "Reporting completion").

## 7. Every point where it waits for a human or a tool

| Wait | Where | Released by |
|---|---|---|
| Hook returns immediately; helper may wait up to 1805 s for the broker | `director-start:73`, `process-director:71` | the broker's reply |
| No `hc`/`herdr-app`/`gh`/`docker`/`ssh-keygen`/`git`/`node` | every launch | the host install |
| Unregistered project or machine | `director-start:26-35`, `registration.register` | `process register` (owner) |
| Live Director owned by another terminal | `director.claim` `:252-253` | that Director ending, or the owner retiring it |
| Dispatch switch off or a project hold | `bootstrap.py:182` | `start` activating defaults; an owner hold |
| Cap reached (three issues) | `bootstrap.py:185-194`, `require_capacity` | a slot released: Task complete, `WAITING`/`BLOCKED`, session ended |
| Intake paused | `bootstrap.py:208` | `process-director resume-intake` |
| Legacy backlog | `scope_intake.py:387-396` | a signed scope decision per Task (scope authority) |
| Requirement coverage review (managed boards) | `scope_intake.py:399-403` | the business-analyst review passes |
| Readiness failure (Questions, blockers, Lane line) | `ready-check` | the tracker is corrected |
| Launch admission: load, memory floor, API floor, open-PR limit, SQL pools, heavy slots, file claims | `admission.project_admission` `:81-113` (only when the project has `director` settings; managed boards always do) | the resource frees up |
| Plan, conformance, QA, delivery review verdicts | worker `settle` | the reviewer agent; five turns per stage, then an owner decision |
| `route-owner-decision` after exhausted turns or repeated rejection | `context.py:26`, `bootstrap.py:241` | a human decision through a Herdr Alert (`director-ask`), consumed once |
| Product questions | `product_questions.open_question` | the owner answers on the Question |
| Hosted CI on the PR head | `await-existing-pr-ci`, `issue_team.ci_wakeup` | CI finishing |
| Train: only at `:17` and the promotion times | `schedules`, `collect_due` | the clock |
| `Done` | board policy | the product owner |

## How it used to work (reference history)

The repository-local kit in the first adopting project (Nov 12 to Dec 7, `git log -- .process`, last full tree at `9786bfb19~1`) ran the same journey as agent instructions plus scripts, with the Director agent doing by hand what the broker now does:

| Then (Nov 30 `.process/roles/director.md`, `adapters/herdr`) | Now (shared kit) |
|---|---|
| Director launches only what `select-next.sh --stream <label>` prints: `Not Ready` first, then the first new line that passes readiness; exit 3 means select nothing | `process-director next` / bootstrap, same ordering (`tracker.py:190-194`), plus parent-sibling grouping and a signed registration of the exact written criteria |
| Session cap: `herdr-adapter start` refuses at `sessionCap` (default **5**), counting open task sessions; `WAITING`/`BLOCKED` sessions were *not* counted | Cap default **3**, counted in distinct issues in the signed journal; a waiting session **does** count until released (`guide/herdr.md:11`, `director.py:267-308`) |
| State in `.plans/STATE.md`, written by the Director before and after each action with `director-state record`; resume procedure | Signed journal; `process-director resume` and the recovery brief; `director-state` scripts are still shipped but only enabled with the `sessionState` policy (`settings.py:67`) |
| Director starts each architect in a pane/tab with `--dangerously-skip-permissions`; the architect runs `state.sh agent-start` after plan approval to set In Progress | The broker launches the architect (`launch_argv` always passes `--dangerously-skip-permissions` for Claude, `harness.py:28-29`); the `startTask` writer runs only when the board is managed |
| Stall check every 15 min by `director-state stalls`, scheduled by `/start-timers` (job 7) | `stall-watchdog` job at :07 and :37 and a per-terminal observation (`stall_watch.py`), started by `start` itself |
| Supervisor events `OVERBUDGET`, `ROUNDS`, `STALL` and a reaper for orphaned python/heavy-run waiters (`director-guards supervise|reap`) | `director-guards` was retired with the rest of `.process/adapters/herdr` (D6); the broker verifies and stops finished worker containers, and there is no OVERBUDGET or ROUNDS event stream (turns are capped at five per stage instead) |
| Machine budget owned by the Director: day/night load ceilings, free memory, free SQL pools, heavy slots, API budget, open-PR WIP limit | `scripts/launch-rules` is run by the broker at admission (`admission.py:98-113`) but only for projects that carry `director` settings; a bare project gets `project-without-director-rules` (`admission.py:88-92`) |
| Test-suite limit through `test-slot` | unchanged (`scripts/test-slot`) |

Capabilities that existed and are missing or weaker now: a no-code way to set the day/night load profile of the whole Director (the values still exist in `director_settings.py` but only the launch-rules script reads them); the OVERBUDGET/ROUNDS/STALL events; the waiting-sessions-do-not-count rule; and the previously default cap of 5. None of these blocks the owner journey.

## Tools the flow calls and where each lives

| Tool | Kind | Lives in |
|---|---|---|
| `director-start`, `director-session`, `director-ask`, `director-automation` | Herdr-side helpers | `director/bin/` (installed to `$HERDR_APP_HOME/director/bin`) |
| `process-broker`, `process-director`, `process-worker`, `process`, `process-hook`, `process-job` | kit entry points | `.process/bin/` |
| `ready-check`, `criteria`, `complete-check`, `set-status.sh`, `new-issue.sh`, `edit-issue.sh`, `open-pr.sh`, `state.sh`, `plan-review`, `delivery-check.sh`, `review-queue`, `launch-rules`, `test-slot`, `heavy-lock`, `sql-lease`, `hot-files`, `run-checks.sh`, `qa-matrix`, `row-runner`, `train-assemble`, `train-promote`, `train-publish`, `train-record`, `train-bisect`, `trunk-check` | kit scripts | `.process/scripts/` |
| `hc`, `herdr-app` | Herdr Core / desktop commands | external to this repository |
| `gh`, `git`, `ssh-keygen`, `docker`, `node`, `python3` | host tools | external |
| Worker image (neutral template) | kit | `.process/templates/pnpm-worker.Dockerfile`; each project builds and registers its own image ID |
| Project values: matrix rows, `heavyRuns.projectScript`, `matrixFixture.projectScript`, `test-environment`, SQL pair tools | project-owned | the adopting project's own `tools/` |
| Process-generic project tools being moved into the kit (`sql-lease`, `move_map.py`, `sql_cleanup.py`, `run-cleanup` expansion of `@process/scripts/...`) | in progress | branch `hardening/tools-into-kit` (`docs/tools-migration.md` on that branch); not on `main` yet |

Nothing the journey up to and including the architect's team needs lives outside the kit and the two external Herdr commands. The project-owned tools matter from QA and the train build onward, and the neutral kit supplies only the template for them.

## Rehearsal

`process-development/tests/unit/test_start_to_train_rehearsal.py` with its helper `rehearsal_fixture.py` and the fakes in `process-development/tests/fixtures/rehearsal/` (`gh`, `hc`, `herdr-app`). It uses a temporary HOME, a neutral project (`example/widgets`, three Requirements and six Tasks), a bare git remote that is both the source and the signed journal, real SSH signing keys, and the real `director-start`, `director-session`, `process-broker serve`, `process-director` and `process-worker`. `gh` serves the backlog from a JSON file; `hc` records every call and keeps a terminal table. No network, no model, no Docker.

It asserts, in order: the hook submits and returns; the session becomes the Director and the three delivery switches turn on; selection observes the Tasks in the order 12, 11, 21 (same-parent group first, then the next parent) and never touches 22, 31, 32; exactly three architects launch, parented to the Director terminal, in the issue spaces; the Director then idles at the cap; each architect acknowledges, a wrong-role request is refused, and the architect's own refinement, the plan reviewer, the developer, the conformance reviewer and QA are launched in that order with their receipts and parent; the Ready PRs are picked up by `train-build` in PR order and the schedule has the hourly build and twice-daily promotion. The three architects' chains run concurrently, the first start uses a managed board and no pre-seeded cutover, and every issue gets the full chain. Two further cases pin the opt-in backlog hold (D1) and the managed Director launch (`open-director` without a terminal).

## Defects and decisions

- **D1 (fixed in `hardening/start-works-backlog`): the first `start` adopts the existing backlog.** Before, `intake_start` recorded the newest issue number as a cutover and every older `Planned` Task was held as legacy (`reconcile-existing-task-history`). Now the cutover is `{issue: 0, since: 1970-01-01, adoptedBacklog: <newest issue>}` unless the project sets `director.settings.holdExistingBacklog: true` (default false; `scripts/director_settings.py`, `config.json`, `docs/project-contract.md`). The recorded `adoptedBacklog` number is what the later gates use.
- **D2 (fixed): a managed board no longer stalls `start`.** A Task numbered at or below `adoptedBacklog` is admitted on its written readiness (`scope_intake.consider_row`, `analyst.task_review`), including the deterministic Requirement sizing; no analyst model session is required. Tasks filed after the first start still need the Requirement review the board policy asks for. A Task that fails readiness is no longer skipped silently: `correct-task-readiness` lists the failed conditions (`scope_intake.settle_scan`) and is a waiting state of the bootstrap. The rehearsal now uses a managed board shaped like a real adopting project.
- **D3 (kept by design): the architects of a start group launch concurrently** (`bootstrap.dispatch_start_group`; `test_bootstrap` requires that one slow architect does not delay the others). They are submitted in selection order (`groupOrder`, recorded at registration), but the order of the resulting `hc run` calls inside one group is not fixed. Across groups the order is fixed: the next parent is selected only after the first group has launched.
- **D4 (fixed): failures of `start` are visible.** `director-start` printed only "returned non-zero exit status 1" when the Director refused; it now prints the Director's reason. The broker's bootstrap observation line now carries the reason of a refusal instead of only its class.
- **D5 (new): `process doctor --project <checkout>`** tells in plain words whether `start` will work (`runtime/doctor.py`, documented in `docs/release.md`).
- **D6 (fixed in `hardening/followups-3`): the legacy `.process/adapters/herdr/*` entries are retired.** `director-adapter`, `director-guards` and `herdr-adapter` (and their `.py` forms) were removed from `runtime/cli.py`, `policy/executables.json`, the bundle list, the retained-executable contracts and `adapters/herdr/README.md`, together with `test_herdr_adapter*.py`. Nothing at runtime called them: the Director mod, the installer and the hooks use the broker, and `~/.process` holds only the previously installed copy. A project's own wrappers that exec `process entry director-adapter` must be removed by that project.
- **Not rehearsed hermetically: train assembly and promotion.** They need a hosted repository with real pull-request refs, a worker image with the project's toolchain, signed build provenance and GitHub writes. The rehearsal proves everything up to the signed `train-build` slot (Ready inventory, PR order, schedule). Docker is available on the development machine, but a faithful double of the project toolchain is project-specific, so the remaining step stays a live-run item.

## What the owner must do and see for a live run

1. A registered machine profile (`process register ... --profile`) with Claude, Codex and Copilot harnesses, an immutable worker image and, if the machine uses it, a matrix executor. A GitHub journal remote with branch protection (`registration.py:382-500`).
2. A GitHub Project with `Status`, `Iteration` and the board statuses, Tasks typed `Task` with parents, each Task body carrying `### Acceptance criteria` with `- [ ] 1. ...` lines and one `Lane:` line.
3. Run `process doctor --project <checkout>` and fix whatever it reports (D5).
4. In the Herdr session type `start`. Expect, within about a minute, a reply "Started `<slug>` in `<terminal>`. Task #N dispatched to issue-team." in `~/.process/state/start-requests/*.log`, then in the sidebar three issue spaces named `<repo> #<issue>`, each with an architect tab; then, as each architect works, tabs `plan-reviewer-<n>`, `developer-<n>`, `plan-reviewer-<n>` (conformance) and `qa-analyst-<n>`; the Director reports `reconcile-existing-action` at the cap until a slot is released.
5. For the train: at minute :00 the completed-work review, at :17 the build, at 01:30 and 13:30 (project time zone) the promotion. The hosted repository needs the train workflow and a Docker-capable runner for the build image (`templates/trusted-train.yml`).
6. Not provable offline: real model behavior in each role, hosted CI, Docker build of the train, the Herdr desktop attaching terminals, and GitHub writes (status, PR, comments).
