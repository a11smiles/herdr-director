# The test environment supervisor

`scripts/test-environment` (logic in `scripts/test_environment.py`, whose docstring is the full reference and holds the exit
code table) runs one command in the train, daily-merge or review environment of a project: it leases one SQL pool through
`scripts/sql-lease.py`, deploys the pool's containers when `sqlPools.server` names a server, chooses a free local port
offset, writes the metadata files, prints the variables it sets in a fixed block on stdout and runs the command with them in
its own process group, then drops the round fixture, releases the lease and removes the run folder however the run ends.

```
test-environment <train|daily-merge|review> [--task <label>] <command>...
```

Nothing in the supervisor names a project. Everything a project decides is in the `testEnvironment` section of its
`project.json` (every key is in [project-contract.md](project-contract.md)); with no section the run sets only the pool's own
variable (`sqlPools.variable`), checks no port and writes no metadata file.

| What the project decides | Key |
| --- | --- |
| The variables the command gets (and from which of `{pool}`, `{offset}`, `{offset+<n>}`, `{run}`) | `testEnvironment.variables` |
| The variables dropped when inherited | `testEnvironment.removedVariables` |
| The ports each candidate offset must find free on 127.0.0.1 | `testEnvironment.ports` |
| The candidate bands (pool step, candidate step, candidates) | `testEnvironment.offsets` |
| The files that carry each server kind's `{container, port, memory_bytes}` | `testEnvironment.metadataVariables` |
| The fixture adapter's drop lines worth printing | `testEnvironment.adapterEcho` |
| The review pool, its ownership variable, offset range and claim folder | `testEnvironment.review` |
| A command the project controls (cancellation), the review pair's servers, the review cleanup | `testEnvironment.hooks`: `selection`, `review_metadata`, `review_cleanup`, `OWNED` |
| The supervisor itself, when the project keeps its own | `testEnvironment.supervisor` (default: the kit's) |

The round fixture is the file `matrixFixture.projectScript` names (a Python file under `scripts.projectFolder` or
`project/`); the variable that names its run folder is `matrixFixture.runDirectoryVariable` (default
`PROCESS_FIXTURE_RUN_DIRECTORY`). `scripts/row-runner.py` runs a SQL matrix row through the supervisor, and
`scripts/qa-matrix.py` can run as its command.

The retained suite `process-development/tests/carried/scripts/tests/run_test_environment.py` runs the supervisor against a
synthetic project and a synthetic docker.
