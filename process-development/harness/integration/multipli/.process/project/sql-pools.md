# SQL pools in multipli

A task leases its own SQL Server containers for its run, never shared with
another task, and no long-lived session owns a pool (#1847). `sqlPools` in
`../project.json` holds the data:

- `--pool <pool>` selects the pool, on `sql_fixture.py`, `preflight.sh`,
  `heavy-lane.sh` (`--pool codex`), `qa-matrix.sh` and the local-state harness.
  Each script also reads `MULTIPLI_SQL_POOL` when it has no `--pool`; no agent
  types that variable (the command guard refuses it, #2301). A pool name matches
  `sqlPools.namePattern`; any other value is refused before docker runs
  (`sql_fixture.py:87-89`).
- A pool's containers are `multipli-<pool>-sql-worker` and
  `multipli-<pool>-sql-repository` (`sqlPools.containerPattern`;
  `sql_fixture.py:91`).
- A pool is one of `sqlPools.pools`, leased to a task in turn (see Task leases),
  or `codex`. `project.json` keeps no list of session pools: a pool that a
  running task holds shows in its lease, and a pool's containers carry the
  `multipli.sql-pool` label, which
  `docker ps -a --format '{{.Label "multipli.sql-pool"}}'` lists.
- `codex` always selects the Codex review pair, never a leased pool; with the
  variable unset, the shared default servers are used
  (`sql_fixture.py:83-86`). It is the only reserved pool.

## Task leases

A task session leases a pool for its run (#1807):

- `sqlPools.pools` is the fixed set `pool-1` to `pool-5`, leased in turn.
  `.process/scripts/sql-lease run --task <NNN> <command>...` takes the first
  free pool exclusively, runs the command in that pool,
  and releases it when the command exits, fails or is interrupted. The
  command keeps the lease file open, so the pool stays held while the command
  runs even if `sql-lease` itself is killed. A pool whose holder is gone is
  reclaimed, and the reclaim is reported on stderr.
- Once it holds the lease, and before the command starts, `run` creates the
  pool's containers when they are missing, starts them when they are
  stopped (after a reboot, say), and waits up to `sqlPools.server.readySeconds`
  for each to answer SQL (#2303; product owner, 2026-11-22, recorded in the
  #2303 amendment comment 7091740831: "if SQL needs pools and they don't
  exist, then the pools should automatically be created"). It builds
  them from `sqlPools.server`: the pinned image, the `multipli.sql-pool` and
  `multipli.fixture` labels, one free local port bound to 1433, and the
  memory limits. Each new container gets a fresh random SA password, passed to
  docker only through its environment, and never on a command line or in a
  file, log or output of the lease; docker itself keeps it in the container's
  own settings, where the fixtures read it. A container with the pool's name
  but not its labels or binding is refused and left alone, nothing is ever
  removed, and the Codex pair is never touched. If docker isn't running or a
  container never answers, `run` exits 2 and releases the lease; so it does
  when docker stops answering while a container is looked for, made, started,
  removed or awaited (a failed call is followed by `docker version`), as soon as it
  fails, not after the container's wait. The
  `test-environment` command deploys the leased pool with the same function but
  its rule differs (`test-environment.md`, SQL containers): it also removes
  the pool containers its own failed run made or started and that never
  answered, and removes and creates again once a stopped one that can't start
  or a running one it didn't create that never answers. Every such removal
  inspects the container, requires it to be the pool's and removes it by the ID
  inspect returned, never by name; a container it can't remove is reported (exit
  39 there).
- No two tasks hold the same pool at once. With every pool held, `run` exits
  3 naming each holder, and never takes the Codex pool.
- The pool set is at most 5 task pools plus the one reserved for Codex. A
  `poolCount` over 5, or more than 5 pools left to lease (the first
  `poolCount` pools, every pool when there is no `poolCount`, less
  `reviewerPool`), in `project.json` and the settings together, makes
  `sql-lease` exit 2 naming the rule. The reason it refuses rather than
  trimming the list to 5: a configuration over the cap is a mistake the
  Director should see, not something to run quietly with fewer pools.
- Every pool held counts against the live limit (the number of pools to
  lease), whichever pool of `sqlPools.pools` it is and whichever of the three
  folders holds it, so a pool held outside the first `poolCount` pools counts
  against the limit; lowering `poolCount` to 4 while 4 pools are held leases
  nothing more, and `free` exits 3. A holder that is gone doesn't count.
  A lease counts and claims under one lock (`sql-pool-admission` in the
  repository's common git folder), so leases made at once never pass the limit.
- `--wait` takes 1 to 10 digits; a longer number, or a record's process ID
  outside 1 to 2147483647, is refused as usage or read as an unreadable
  record, on every Python.
- `.process/scripts/sql-lease free` takes no lease. When a pool can be leased
  now it prints `free: <n> of <count> pools` on stdout and exits 0; with every
  pool held it exits 3 with one stderr line,
  `sql-lease: no pool is free: all <count> pools are held: <pool> pid <pid>
  task <label>; ...`. With no `sqlPools.pools` it prints
  `free: no SQL pools configured` and exits 0. It exits 2, with one stderr
  line naming the file or folder, when the settings, `project.json` or the
  lease folder can't be used. The Director's "a SQL pool is free" launch
  check (#1805) runs it.
- Beyond what the schema spells out, `sql-lease` exits 2 for a pool name with
  `/` or NUL or one that is `.` or `..` (even when `namePattern` allows it),
  for a `variable` holding `=` or NUL, for a `poolCount` that isn't a whole
  number (5.0 is refused although the schema's `integer` accepts it), and for
  a `leaseDir` holding NUL; `poolCount` and `leaseDir` are checked in the
  settings as well as in `project.json`.
- Director settings live in the Director's settings folder, outside the
  repository: `~/.config/director` by default, or the absolute folder that
  `DIRECTOR_SETTINGS_DIR` names. Each script has its own file there;
  sql-lease's is `sql-lease.json`. The folder must be an absolute path; a
  relative one makes `sql-lease` exit 2. The file is optional, and each key
  it holds overrides the `sqlPools` default, and a key the script doesn't
  read (an unknown key) makes `sql-lease` exit 2:
  - `poolCount`: a whole number from 0 to the number of pools; default
    `sqlPools.poolCount` (5 in this project), else every pool;
  - `reviewerPool`: a pool name matching `sqlPools.namePattern`; default
    `sqlPools.reviewerPool` (`codex` in this project), else none;
  - `leaseDir`: an absolute path (`<uid>` is the user's numeric ID); default
    `sqlPools.leaseDir`, else, with neither file setting it, the system
    temporary folder (tempfile.gettempdir(), TMPDIR when set) joined with
    sql-lease-<uid>. Python's `tempfile.gettempdir()` picks the first folder
    it can create a file in, of `TMPDIR`, `TEMP`, `TMP`, `/tmp`, `/var/tmp`
    and `/usr/tmp`, else the current folder. This project's `project.json`
    sets `/tmp/claude/sql-lease-<uid>` as `sqlPools.leaseDir` so sandboxed
    and unsandboxed runs share one folder; `/tmp/claude/sql-lease-<uid>` is
    a setting, not the default.

  Both files are read again at every call and at every retry of a waiting
  lease, so lowering `poolCount` from 5 to 4 refuses the next lease with no
  restart. A settings file that isn't an ordinary file (a FIFO, a device or
  a folder, or a link to one) makes `sql-lease` exit 2.
- A pool is held in three folders, so no `leaseDir`, in the machine settings
  or in any worktree's `project.json`, lets two tasks in worktrees of one
  repository share a pool. Two separate clones of the repository do not share
  the git-folder lock (each has its own `.git`, and nothing else is common to
  both), so they hold a pool exclusively only while their `leaseDir` settings,
  in the machine settings or in `project.json`, name one folder. A lease
  takes its pool's file lock in the settings' lease folder, in the project's
  own lease folder (`sqlPools.leaseDir`, else the built-in default) and in
  `sql-pool-locks` in the repository's common git folder (`git rev-parse
  --git-common-dir`), which every worktree of the repository shares and no
  setting moves. It writes the same record to all three; a pool held in any
  is held. Folders that are the same one count once. Each folder follows the
  same rules (this user's, mode 0700, lease files 0600, never a link), and a
  checkout whose git folder can't be found makes `sql-lease` exit 2. The
  required lease-file mode: `sql-lease` makes each lease file 0600, and a
  lease file that group or others can write (any group or other write bit,
  for example 0666, 0660, 0620 or 0602) is refused before its record is read
  or its lock taken, by `run` and `free` alike, with one stderr line,
  `sql-lease: <lease file> is open to other users' writes (mode <mode>)`, and
  exit 2; the file is left as it was. Read bits alone (for example 0644) are
  accepted, since the 0700 folder already keeps other users out. A stale
  record is reclaimed and reported once per folder: a lease names the first
  one it finds, and a record left in another folder is named by the lease
  that next finds it there.
- The pool's password and metadata file are never printed, logged or
  committed. `sql-lease` never reads them: a lease record holds only the
  holder's process ID and task label. The rule for the holder: build the
  metadata file in its own scratch folder, mode 0600, and never print it.

## Retired session pools

The four long-lived session pools `sqlPools.sessions` listed, `a`, `a2`, `b` and
`c4`, are retired (#1847): the session no longer creates or owns them, and
`project.json` no longer lists them. A task leases one of `pool-1` to `pool-5`
instead. Only `codex` stays reserved, for the reviewer. Retiring a pool changes
no running container: remove any `multipli-<pool>-sql-worker` or
`multipli-<pool>-sql-repository` that is left for one of these names with
`docker rm -f`, once nothing uses it.

Source: `shared/tools/sql_fixture.py` (`selected_servers`, lines 80-91),
`shared/tools/session_sql_pool_rows.json` and `shared/README.md`, on
origin/main, and the containers' labels; the task leases from #1807.
