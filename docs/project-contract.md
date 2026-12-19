# The project contract: what is fixed and what a project configures

The shared process (`.process/`) serves any repository. A project adapts it through its own `.process/project.json` (the schema is `.process/policy/project.schema.json`; the shared defaults are `.process/config.json`) and, for machine-level choices, the Director settings folder. This page says which vocabulary the process contract fixes, so a project knows what it cannot rename, and which names and locations a project may set. When a name is fixed, a project adopts it as is; nothing here is project-specific.

## Fixed by the process contract

These words appear in the shared scripts, runtime, roles and templates, and are matched literally. A project's tracker and pull requests must use them.

| Area | Fixed vocabulary | Where it is matched |
|---|---|---|
| Issue types | `Requirement`, `Task`, `Feature` (the kinds baseline-bug filing uses are separately set by `baselineBugs.bugKind` and `taskKind`) | Hierarchy checks in the runtime (`debt_filing`, `requirement_context`, `task_links`, `scope_split`, `task_publication`, `iteration_fit`, `train_candidates`): a Requirement belongs to a Feature, a Task to a Requirement |
| Hierarchy | Feature, then Requirement, then Task, joined by parent links | The same modules |
| Risk lanes | `Trivial`, `Standard`, `High` | `commit-check.py`, `complete-check.py`, `delivery_check.py`, `definitions/risk-lanes.md` |
| Task and commit fields | A `Lane: <lane>` line in the task issue, in every commit message and in the PR body | `complete-check.py`, `commit-check.py`, `delivery_check.py`, `templates/pr-body.md` |
| PR body fields | One `Closes #<task>` line, `Refs #<parent>` when the task has a parent, one `Lane:` line, and `Head: <sha>` naming the PR head commit; each on its own line | `commit-check.py`, `delivery_check.py` |
| Role identities | `product-owner`, `application-architect`, `business-analyst`, `project-manager`, `codex-reviewer`, `codex-train-operator` (and the optional `qa-analyst`) in the board policy; `project.json` `owners` may add duties to a role or add roles, not rename the standard ones | `config.json` `boardPolicy`, `runtime/settings.py` |
| Recorded records | The plan, review, receipt and train-record formats and their file names | `runtime/`, `scripts/train-record.schema.json`, `policy/*.schema.json` |
| Hosts | A GitHub repository and (for the board policy) a GitHub Project | `config.json` `repository.host`, `tracker.kind` |

Trying to rename a fixed word is not an error the schema catches; the matching check simply fails to find it. Changing one means changing the shared process, which is a signed release (see `docs/release.md`).

## Configurable by the project

Everything below is read from `project.json` at the default branch (or the machine settings folder where noted). The shared defaults in `.process/config.json` apply only where the project does not set the key.

| Setting | Key | Default |
|---|---|---|
| Hold the backlog that exists at the first `start` (safety opt-in) | `director.settings.holdExistingBacklog` | `false`: the first `start` adopts every existing Task. `true`: the newest issue number and time are recorded as a cutover and every older Planned Task is reported as `reconcile-existing-task-history` until the scope authority signs it |
| Status names (capitalisation or wording of each board status) | `tracker.statuses.names` | The names in `boardPolicy.statuses` |
| Which statuses are open for dispatch | `tracker.openStatuses` | `boardPolicy.openStatuses` |
| Board owner, number, status and iteration fields, done status | `tracker.owner`, `tracker.number`, `tracker.statusField`, `tracker.iterationField`, `tracker.doneStatus` | Owner of `repository.slug`; fields `Status`, `Iteration` |
| Question issue type and statuses | `tracker.questions` | `Question`; `Asked`, `Resolved` |
| Iteration limits of open work an agent may file into one iteration | `tracker.iterationRequirementCap` (open Requirements and Bugs), `tracker.iterationTaskCap` (open Tasks). Either may also be set per project by the machine's owner in the broker configuration (`~/.process/brokers/<id>.json`) as `"tracker": {"iterationRequirementCap": N, "iterationTaskCap": N}`; the project file's own value wins, then the broker configuration, then the default | 15 Requirements, 150 Tasks. Only open work counts (not closed, not Done); Features and Questions never do; a Bug counts as a Requirement |
| Issue labels | `labels.type`, `labels.question` | `enhancement`, `bug`, `debt`, `documentation`, `question` |
| Baseline bug and task filing | `baselineBugs.bugKind`, `taskKind`, `taskLane`, `status`, `taskBudgetMinutes` | `Bug`, `Task`, `Standard`, `Todo`, 60 |
| Extra owner duties and roles | `owners` | none |
| Repository slug and default branch | `repository.slug`, `repository.defaultBranch` | `main` |
| Review queue statuses and escalation accounts | `review.queue.needsReviewStatus`, `notReadyStatus`, `escalationAuthors` | `Needs Review`, `Not Ready`, the authenticated login |
| Where recorded plan-review rulings live | `review.dispositionsFile` | `.process/project/review-dispositions.json` |
| Train branch prefix, schedule, time zone, merge method and statuses | `train.*` | `train/`, two promotions a day, `merge` |
| Heavy-run lock folder | `heavyRuns.lockDir` (absolute, `<uid>` expands to the numeric user ID; the machine settings file's `lockDir` overrides it) | `heavy-lock-<uid>` in the system temporary folder (`tempfile.gettempdir()`, `TMPDIR` when set) |
| Test-slot lock folder | `TEST_SLOT_DIR` in the environment (test use) | `test-slot-<uid>` in the system temporary folder |
| SQL lease folder | `sqlPools.leaseDir` (same rules) | `sql-lease-<uid>` in the system temporary folder |
| SQL client inside a pool's container | `sqlPools.server.sqlcmd` | `sqlcmd` on the container's `PATH`, else the newest `/opt/mssql-tools*/bin/sqlcmd` |
| SQL cleanup adapter | `cleanup.sql` (`fixture`, `servers`, `databasePattern`, `loginPattern`, `markerProperty`, `owners`, `queryCommand`, `timeoutSeconds`), run as `@process/scripts/sql_cleanup.py` from the project's `cleanup.kinds` commands | none (the adapter refuses without it) |
| Kit scripts named in a cleanup command | A `cleanup.kinds` or `cleanup.discover` argv element of the form `@process/scripts/<file>` is replaced by that script of the installed kit | none |
| Move inventory data (`move_map.py json --data <file>`) | the data file named on the command line, `move_map_data.json` in the current folder by default | none |
| Repository folder of project-owned scripts | `scripts.projectFolder` (one plain folder name): `heavyRuns.projectScript` and `matrixFixture.projectScript` may name a file in it or in `project/`; `run_checks.py` loads `check_runtime.py` from it | `tools` |
| Approved path-move inventory | `review.approvedMovesFile` (a relative path read at the merge base) | `.process/project/approved-path-moves.json` |
| Test-environment supervisor (train, daily-merge and review) | `testEnvironment.supervisor`: a path inside the checkout, or `@process/scripts/<name>`; the SQL rows of `row-runner` and the matrix lease run through it | the kit's `scripts/test-environment` |
| Variables, ports and bands of a test environment | `testEnvironment.metadataVariables` (server kind to the variable naming its metadata file), `variables` (`{name, value}` in output order; a value may use `{pool}`, `{offset}`, `{offset+<n>}` and `{run}`), `removedVariables`, `ports` (`{base, variable}`), `offsets` (`poolStep`, `candidateStep`, `candidates`) | only the pool's own `sqlPools.variable`; no port; 1000, 50, 20 |
| Fixture adapter echo, review mode of a test environment | `testEnvironment.adapterEcho` (a full-match regular expression for the adapter's drop lines to print), `testEnvironment.review` (`pool`, `ownershipVariable`, `offsetRange`, `claimRoot`) | none; `codex`, none, 10500 to 11050, the system temporary folder |
| Hooks of a test environment | `testEnvironment.hooks`: a Python file inside the checkout, loaded by path, defining any of `selection(mode, command)` (a command the project controls: returns `None` or `{"environment", "register", "cancelled", "record"}`), `review_metadata(kind)` (the review pair's `{container, port, memory_bytes}`), `review_cleanup(run)` (`None`, or one line saying why the review run's own resources are not gone) and `OWNED` (variable names dropped when inherited and when the adapter does not name them) | no hook |
| SQL pair operator (`scripts/sql_pair.py`, [sql-pair.md](sql-pair.md)) | `sqlPools.pair`: `ownerLabel`, `poolLabel`, `memory` (`{kind: bytes}`), `docker` (absolute), `sqlcmd`, `authority`, with `sqlPools.containerPattern` and `sqlPools.pools` | `ownerLabel`, `memory` and `docker` are required |
| Mirrors, test switches, cleanup kinds, coaching, schedules | `mirrors`, `testSwitches`, `cleanup`, `coaching`, `schedules` | see `.process/config.json` |

## Machine and platform assumptions

The shared scripts find tools through fixed, per-platform candidate lists that are used only where the folder exists (Homebrew's prefixes on macOS, `/usr/bin` and `/usr/local/bin` elsewhere). The lists are not taken from the caller's environment, because they decide which interpreters and session binaries the admission checks trust. The heavy-run owner check recognises Claude Code sessions on every platform, and Codex sessions installed in a known macOS location or in any folder along `PATH` that root owns and no other account can write (a user-writable folder is never trusted, since an agent could have placed a file there).

Director's local-inference helpers are macOS-first. `inference-server` runs `llama-server` as launchd jobs: its `apply`, `remove`, `start`, `stop` and `reconcile` commands refuse with exit 2 and a message on other systems, while `status`, `key`, `sample` and `doctor` still work. `gpu-usage` samples the Apple GPU through IOReport on macOS, reads the first NVIDIA GPU through `nvidia-smi` elsewhere when it is installed, and otherwise exits 1 with a JSON error.

## What the first `start` does with an existing backlog

Typing `start` in a registered project adopts the backlog that is already on the board. Every open Task in the current iteration whose written readiness holds (numbered acceptance criteria, exactly one `Lane:` line, no open Questions or blockers, Requirement sizing within limits) is eligible at once, ordered as described in `docs/process-trace.md`. A managed board that asks for a Requirement review (`tracker.requirementCoverage`) does not make the adopted Tasks wait for an analyst session; the review applies to Tasks filed after the first start. A Task that fails its readiness is not held silently: the Director reports `correct-task-readiness` with the failed conditions in the reply to `start`.

The scope-authority rule still applies where it must: a pending Task scope amendment must be verified before delivery, a Task with an existing closing pull request is reconciled through the migration path, and a project that sets `director.settings.holdExistingBacklog` keeps the cutover for tasks that predate the first start.

Run `process doctor --project <checkout>` to see in plain words whether `start` will work on this machine for the project.
