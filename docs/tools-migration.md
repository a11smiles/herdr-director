# Moving process-generic tools out of a project's `tools/` folder

A project that adopted the shared process may keep a `tools/` folder of its own. That folder should hold only what is specific to the project's product, domain and stack. Anything the process itself needs, whatever the project, belongs in the shared kit (`.process/scripts/`, `.process/runtime/`, and so on), is project-neutral, and reads the project's values from `project.json`.

This page records the inventory of one adopting project's `tools/` folder at its default branch (74 tracked files plus their test files) and what became of each file. Names of the project's own tools are kept only where the table has to say which file it means; the kit never refers to them.

Classes:

- **A** already in the kit with the same or a newer function: remove from the project.
- **B** process-generic and not yet in the kit: ported into the kit in this change, then removed from the project.
- **C** specific to the project's product, domain or stack: stays.
- **S** a project file that mixed a generic engine with the project's own values: split. The engine moved into the kit and reads the values from `project.json`; only the values and hooks stay in the project.

## Inventory

| Tool | Class | Kit equivalent or destination | Rationale | Callers in the project |
|---|---|---|---|---|
| `sql-lease`, `sql-lease.py` | A | `scripts/sql-lease`, `scripts/sql-lease.py` | The kit's copy is newer (optional `server.sqlcmd`, project selection through `train_project`, stricter lock ordering); the project copy only lacked those. | `test_environment.py` and `sql_pair.py` load it; docs link it; `project.json` write-protected lists. Now all point at the kit script |
| `move_map.py` | B | `scripts/move_map.py` (data file given by `--data`, default `move_map_data.json` in the current folder; the repository is the current folder) | Generates, renders and checks the move inventory of the tracked `.process/` paths at a pinned revision. It names nothing of the project. | `tests/run_move_map.py`, `tests/run_archive_relocation.py` |
| `sql_cleanup.py` | B | `scripts/sql_cleanup.py`, run from a project's `cleanup.kinds` as `@process/scripts/sql_cleanup.py` | Every pattern, owner marker, fixture path and server comes from `cleanup.sql` in `project.json`. `run-cleanup` now expands an `@process/scripts/<file>` argv element to the installed kit script. | `project.json` `cleanup.kinds` (four commands); `test_hosted_metadata_entry.py` |
| `tests/run_move_map.py` | B | `process-development/tests/carried/scripts/tests/run_move_map.py` (retained suite `move-map`) | Synthetic repositories only; the two cases that read the project's real pin stayed out. | none (preflight table) |
| `tests/run_sql_cleanup.py` | B and C | Adapter cases: retained suite `sql-cleanup`. The project's own cleanup configuration and fixture-tool cases stay | The first half uses a stub fixture tool; the second reads the project's `project.json`. | preflight table, write-protected list |
| `tests/run_check_mirrors.py` | B and C | Mirror-checker cases: retained suite `check-mirrors`. The case that checks the project's own mirrors from a clone stays | The kit already ships `check-mirrors`; its regression suite belongs beside it. | `.claude/scripts/tests/run_check_mirrors.py` delegate, preflight |
| `tests/run_sql_lease.py` | B and C | Script cases: retained suite `sql-lease`. The notes, schema and `project.json` checks stay | Same reasoning as the lease script. | preflight table |
| `tests/run_sql_allocator_clock.py` | B | retained suite `sql-allocator-clock` | Tests only `sql-lease.py`. | preflight table |
| `tests/test_shared_project_commands.py` | B | `process-development/tests/unit/test_shared_project_commands.py` | Runs the kit's shared commands against a synthetic project. | preflight table |
| `heavy_lane.py` | C | kit `scripts/heavy_lane.py` loads it as `heavyRuns.projectScript` | Holds the machine lock folder, the pinned dotnet path and the project's port and variable names. | `project.json` `heavyRuns.projectScript`; write-protected lists |
| `check_runtime.py` | C | kit `run_checks.py` loads it when present | Names the project's round variables that the check runner must drop. | `run_checks.py` (kit), write-protected lists |
| `matrix_fixture.py` | C | kit `qa-matrix.py` loads it as `matrixFixture.projectScript` | Builds the project's fixture suite environment and schema login. | `project.json`, `test_environment.py` |
| `fixture_rows.py` | C | none | Reads the project's C# test sources and fixture tool to check `matrixFixture.rows`. | `project.json` matrix row `fixture-rows` |
| `test_streams.py`, `test-stream.sh` | C | none | Stream commands run `dotnet test` and `vitest` per stream. | `project.json`, project guides, skills |
| `test_environment.py`, `test-environment`, `test-environment.md` | S | `scripts/test-environment`, `scripts/test_environment.py`; the project keeps its `testEnvironment` section of `project.json` and a small hooks file | The lease, port-candidate search, signal handling and exit-code contract are generic. Variable names, ports, offsets and the fixture module are `testEnvironment` keys ([project-contract.md](project-contract.md), [test-environment.md](test-environment.md)); the project's cancellation and review pair logic is a hooks file named by `testEnvironment.hooks`. | `project.json`, skills, `row-runner` (kit) |
| `sql_pair.py`, `sql_pair_capacity.py`, `sql_pair_state.py`, `sql-pair/*.md` | S | `scripts/sql_pair.py`, `sql_pair_capacity.py`, `sql_pair_state.py`, `sql_pair_config.py` | The pair operator's logic is generic; labels, memory sizes, docker path and authority folder are `sqlPools.pair` keys ([sql-pair.md](sql-pair.md)). | write-protected lists; tests |
| `pair_control.py`, `paired_web.py`, `controlled_bff_pair.py`, `controlled-bff-pair.sh` | C | none | The project's web and API controlled-worker pair. | `project.json` (`splitRows` paired driver), a test README |
| `workspace_install.py`, `worker-pnpm.sh`, `worker.Dockerfile`, `worker.Dockerfile.dockerignore`, `worker-nuget.sha512`, `worker-python-requirements.txt` | C | the kit ships the neutral `templates/pnpm-worker.Dockerfile` | The project's worker image: its .NET SDK, NuGet feed, Playwright and pinned pnpm. | `project.json`, hosted-metadata test |
| `approved-path-moves.json`, `move_map_data.json`, `review-dispositions.json` | C | read by the kit as project data | The project's own migration record and review rulings. | kit `plan_review.py` reads the first and third by path |
| `README.md`, `heavy-runs.md`, `sql-pools.md`, `matrix-fixture.md` | C | none | The project's notes on its constraints and pools. | skills, README index |
| `tests/run_heavy_lane.py`, `run_run_checks.py`, `run_matrix_fixture_adapter.py`, `run_qa_matrix_fixture.py`, `run_row_runner_fixture.py`, `run_fixture_rows.py`, `run_stream_commands.py`, `run_suite_guard.py`, `run_test_environment.py`, `run_controlled_bff_pair.py`, `run_worker_pnpm.py` | S | retained suites `heavy-lane`, `test-environment` | The generic classes of `run_heavy_lane` and `run_test_environment` now run in the kit against a synthetic project. The classes that exercise the project's own hooks, variables and fixtures stay in the project. `run_run_checks` and the fixture/stream/controlled-worker suites drive the project's own gate, hooks and `.claude` helpers and stay. | preflight table |
| `tests/run_sql_pair*.py`, `run_sql_pool_leases.py`, `run_archive_relocation.py`, `test_*_delegate.py`, `test_checkout_only_runners.py`, `test_hosted_metadata_entry.py`, `test_historical_archive.py`, `process_test_fixture.py`, fixtures and recorded cases | C | none | Read the project's own files, records and compatibility entries. | preflight table |

## Test-environment, SQL pair and hard-coded paths

The kit no longer assumes a project folder: `scripts.projectFolder` (default `tools`) names it for `qa-matrix.py`, `heavy_lane.py` and `run_checks.py`; `testEnvironment.supervisor` (default the kit's own) names the SQL row supervisor for `row-runner.py` and the promotion matrix; `review.approvedMovesFile` names the approved-moves record for `plan_review.py`. See [project-contract.md](project-contract.md).

## How a project follows this change

1. Install a kit release that contains `scripts/move_map.py`, `scripts/sql_cleanup.py` and the `@process/` expansion in `run-cleanup`.
2. In `project.json`, change each `cleanup.kinds` command that ran `tools/sql_cleanup.py` to `@process/scripts/sql_cleanup.py`, and remove the deleted files from any write-protected or risk-path list.
3. Delete the A and B files from `tools/` and point every caller at `scripts/sql-lease`, `scripts/move_map.py` or `scripts/sql_cleanup.py` of the installed kit.
