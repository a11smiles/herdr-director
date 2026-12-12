# The SQL pair operator

`scripts/sql_pair.py`, with `sql_pair_capacity.py`, `sql_pair_state.py` and `sql_pair_config.py` beside it, creates and
removes one task-owned pair of SQL server containers inside a pool `scripts/sql-lease.py` already leases. The operator is
source work in progress: it is not approved for resource use, and no actual docker, container, shared lease or capacity
acceptance has been performed by its tests, which use synthetic docker and isolated temporary leases only.

## Project settings

Nothing in the three modules names a project. They read the `sqlPools` section of `project.json`
(`scripts/sql_pair_config.py`; every key is in [project-contract.md](project-contract.md)):

| Setting | Key | Use |
| --- | --- | --- |
| Pool names | `sqlPools.pools` | the only pools a plan may name |
| Container names | `sqlPools.containerPattern` | a pair container is the pattern with `<pool>` and `<kind>` |
| Server kinds and memory | `sqlPools.pair.memory` | `{kind: bytes}`: one container per kind, in this order, each with that docker memory limit |
| Pool label | `sqlPools.pair.poolLabel`, else `sqlPools.server.poolLabel` | carries the pool name on each container |
| Owner label | `sqlPools.pair.ownerLabel` | carries the run's nonce on each container |
| Docker | `sqlPools.pair.docker` | the absolute path of the one pinned docker executable |
| SQL client | `sqlPools.pair.sqlcmd`, else `sqlPools.server.sqlcmd`, else `/opt/mssql-tools18/bin/sqlcmd` | probed, then run, inside each verified container |
| Capacity ledger folder | `sqlPools.pair.authority` | default `<system temporary folder>/sql-vm-capacity-<uid>` |
| Project lease folder | `sqlPools.leaseDir` | the capacity module requires the pool's lock file there |

A project that leaves out a required key gets one `sql-pair:` line and exit 2 before docker is touched.

## Commands

`python3 -I -B sql_pair.py lifecycle --plan <absolute JSON> --state <absolute JSON>` and the same with `recover`. The plan
holds exactly `pool`, `task` (`issue-<positive integer>`), `image` (a full immutable `sha256:` ID of an image already
local) and one `<kind>_port` for each kind of `sqlPools.pair.memory`, distinct integers from 1024 to 65535. Plan and state
are distinct siblings in an owned 0700 folder; existing inputs are regular owned 0600 files. The forms expose no caller
command, module, script or SQL selector.

`owned_pair` keeps the allocator's actual returned file objects through creation, readiness, the caller's in-process work
and cleanup. Each container is created with the pool and owner labels, a loopback-only 1433 binding, its memory limit and
private environment files, and is probed with the fixed `sqlcmd` help option before the literal readiness query. Its
metadata is `container`, `port` and `memory_bytes` for each kind. The monotonic lifetime is 600 seconds, 240 of them
reserved for cleanup.

## Recovery and capacity

Before each create the state journal records an unpredictable nonce and the intended configuration. Recovery reacquires
the assigned pool and cleans up only: it may inspect an exact intended name to reconcile an unknown ID, persists a verified
ID before deleting, and never deletes by name. A mismatch stays pending. The journal keys are exactly `plan`, `nonce`,
`entries` and `cleanup`; an entry's status is `pending-create`, `pending-remove`, `ready` or `removed`.

`sql_pair_capacity.py` serializes every pool through one user-owned 0700 folder (the capacity ledger folder above), whose
own flock is the authority. `ledger.json` keeps every reservation, released ones as tombstones; nothing reclaims a charge by
age, process ID or lock availability, and a deleted or corrupt ledger fails closed. A reservation needs the actual lease
handles: the capacity module proves exclusion with an independently opened descriptor, then proves the supplied
description owns the flock of the pool's file in the project lease folder.

## Tests

`process-development/tests/carried/scripts/tests/run_sql_pair*.py` (retained suite `sql-pair`) run the modules against a
synthetic project, a synthetic docker and temporary leases.
