# Launch rules

Run `launch-rules <task> [--sql] [--heavy] [--file <repository-relative-path>]...`
before starting a task session. Readiness is checked upstream. This command takes a
live availability snapshot; the task must still acquire its SQL lease and heavy
slot through the existing tools. A passing snapshot reserves nothing.

With no `director` section in `project.json`, the command exits 0 silently and
reads no measurements or machine settings. An enabled Director prints exactly
`launch` and exits 0 only when every required check passes. Exit 1 holds the
launch and names every failed check with its measurement and bound. Exit 2
means invalid input or a failed measurement; an unknown measurement never passes.
Provider failures do not hide other independently obtainable failed checks.
Diagnostics redact credentials and private data and never echo provider stderr.

| Check | Passing boundary and source |
| --- | --- |
| Open PRs | Fewer than `openPrLimit` (default 3). Every open PR counts unless all its closing task issues have status `Ready` on the configured tracker. An unlinked PR or missing status counts. PRs, linked tasks and project items are paged separately; a failed or invalid page fails closed. |
| In Progress Tasks | The same check start-task.sh makes (`set_status.start_refusal`), and only for a launch that would move a Task from Todo, Planned or no Status into In Progress: fewer than 10 other Tasks are In Progress on the configured tracker; only issues of type Task count. A launch of an issue that is not a Task, or of a Task already In Progress, is not refused. A refusal prints start-task's text, naming the first 10 by number and title; a count that cannot be read, or a read that outlasts the 30-second timeout, is unknown (exit 2). |
| Load | One-minute load must be below the ceiling for the current window. The project supplies the windows through `heavyRuns.loadCeilings` and their time zone through `heavyRuns.timeZone`. Machine heavy-lock settings can override these values. If no table is configured, no load ceiling applies. |
| Free memory | At least `memoryFloorGiB` (default 8). Literal free memory: macOS `vm_stat` free pages times its reported page size; Linux `/proc/meminfo` `MemFree`, in KiB. Available, inactive and reclaimable memory are not added. |
| SQL, with `--sql` | `sql-lease free` reports availability. Its no-pools-configured result is a clean skip. Reviewer capacity cannot substitute for a task pool. |
| Heavy, with `--heavy` | Canonical heavy-lock development admission reports availability 1; refusal reports 0, with threshold at least 1. Its actual allocator determines capacity and excludes reviewer-only availability. Holder details are omitted. The temporary probe closes its descriptor without changing its holder record. |
| API | At least `apiFloorPoints` (default 1000) GraphQL points remaining, queried after the PR listing. REST points cannot substitute. |
| Hot files | No requested file overlaps another live task's claim in the repository's shared claim store. Own and stale claims do not block. Paths are normalized within the repository; the probe does not change claims. |

## Live settings and ownership

GitHub reads use one connection of at most 100 nodes per request: PR identities,
each PR's closing issue identities, then each distinct issue's project items.
Status lookups are deduplicated within one decision and discarded afterward.
Project-item pages continue until the configured project's status is found or
the connection is exhausted. Every linked issue is considered. The GraphQL
reserve check follows the complete scan. Workload queries request their own
`rateLimit.cost` and `remaining` for attributable diagnostics when validated;
static page sizes are not measurements of API point cost.

Each decision rereads the component settings. `DIRECTOR_SETTINGS_DIR` names an
absolute machine settings folder; the default is `~/.config/director`. Each
component has its own file, as its existing admission command does:

| Values | Project defaults | Machine override |
| --- | --- | --- |
| PR, memory and GraphQL thresholds | `director.settings`, then the shared defaults | `director.json` |
| Load table, time zone, heavy capacity and lock directory | `heavyRuns`, then heavy-lock's documented defaults | `heavy-lock.json` |
| SQL pool count, reviewer reservation and lease directory | `sqlPools`, then sql-lease's documented defaults | `sql-lease.json` |

Set the load ceilings in the heavy-lock settings and SQL capacity in the sql-lease settings.
The probes read the same component settings used for acquisition. Changes apply on the next decision.

## Verification

Run `python3 -I -B .process/scripts/tests/run_launch_rules.py`. Tests use synthetic
projects, settings, claims and resource locks under `/tmp`, with in-process
provider substitutions. The production CLI has no supplied-measurement input.
GitHub and resource subprocess calls are bounded; arguments are passed as arrays.
