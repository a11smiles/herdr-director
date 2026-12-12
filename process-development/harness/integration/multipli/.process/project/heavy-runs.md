# Heavy runs in multipli

A heavy run is anything that starts or uses SQL Server or a Cosmos emulator,
plus the commands in `heavyRuns.commands` of `../project.json`. The machine-wide
lock below treats `heavyRuns.slots` (3) as total capacity: two development slots
and exactly one QA reservation. `reviewerSlots` defaults to one and is included
in that total. Other configured machine totals may be any integer of at least
two; the pinned policy supplies the effective capacity. Authenticated outer admission is sufficient for heavy-lane,
so it preserves those descriptors instead of taking another inner pool.

Codex's full matrix run (`../scripts/row-runner`) runs at most `codex.heavyRows`
(2) heavy rows at once, and never more than the development slots above. Each of
its SQL rows runs as one heavy command for its whole life: the heavy-run wrapper
admits `test-environment train` with the row's `row-runner on-fixture --` step
and its `row-timing` run inside it (`heavy_lane.py:146-186`), so the
slot covers the lease, the fixture, the row and cleanup, and the inner wrapper
keeps that admission. The step (#2640) runs the row in the fixture's clone,
where the adapter copies the build settings (`matrix_fixture.py:79–86,96–118`), with the fixture's variables; a
split SQL test step takes `on-fixture --in-place --` and keeps its folder, except the paired step, which uses the clone
(`../scripts/row-runner.py:166-178`, `:199-241`; `../scripts/suite-split.py:280-288`).

- Run every heavy command through `.claude/scripts/heavy-lane.sh` from the
  repository root, exactly as `.claude/settings.json` allows it, for example
  `.claude/scripts/heavy-lane.sh bash .process/project/test-stream.sh task`. A
  Claude agent runs only its task's streams that way; the wrapper refuses it
  the whole suite and e2e (`heavyRuns.suite`, #2303). Run any
  other way inside the sandbox, the tests fail with "The specified keychain
  could not be found".
- `heavy-lane.sh` runs only the commands in `heavyRuns.commands`, where a
  `dotnet test` may leave out `-m:1` and its `<relative path>` is a `.sln` or
  `.csproj` file with no `..` part. Right after a `.csproj` path come only the
  switches listed for it in `heavyRuns.optInProperties` (one string or a list;
  the Payments test project's include `--disable-build-servers`,
  `-p:UseSharedCompilation=false` and `-m:1`, the last only when no `-m:1`
  comes before the path), each at most once, in any order among themselves
  (the Identity test project may add either or both of its two). After the
  path and any switches, a `dotnet test` may add, in this order, a `--filter`
  expression of letters, digits and `_ . ~ = | !` (plus the characters
  `heavyRuns.filterCharacters` lists for that target: `&` for the Payments
  test project only), `--logger trx` and a relative `--results-directory`.
- It runs `dotnet` by its pinned path (`project/heavy_lane.py`, loaded only
  once the settings are checked), and refuses when `.claude/settings.json`
  lacks the write protection it derives from its own place (`.process/scripts`,
  `.process/project.json` and `.process/project`, each in `denyWrite` with its
  Edit rule in `permissions.deny`) or the `sandbox.writeProtected` entries of
  `../project.json`, or a protected folder above a script path a listed command
  names. `.process/scripts` holds `heavy-lock`, which heavy-lane runs outside the
  sandbox, and `.process/project.json` names the lock folder it uses.
- Every heavy command runs with the Roslyn compiler, Razor and MSBuild build
  servers switched off (the `UseSharedCompilation`, `UseRazorBuildServer` and
  `DOTNET_CLI_USE_MSBUILD_SERVER` switches), over any
  value the caller set (`project/heavy_lane.py`, NO_BUILD_SERVERS and
  `environment`), so a build starts no compiler (`VBCSCompiler`), Razor or
  MSBuild server. Such a server would inherit the slot's lock and keep the
  slot held for its idle timeout after the command ended (#1906). Builds
  compile without the shared server, so they run a little slower. A server
  some other build started is never stopped.
- Build and test a checkout in a temporary folder by its `/private/tmp/...`
  path, never through the `/tmp` link: there `dotnet build -m:1 api/Api.sln`
  fails with CS0234, the `Shared` namespaces missing.
- QA rows use the native matrix issuer's authenticated admission; setting an
  environment value alone cannot claim the reservation. Direct calls without authentic outer proof retain their
  existing admission path.

## The machine-wide lock

`.process/scripts/heavy-lock` is the kit's machine-wide heavy-run lock, and
`heavyRuns.wrapper` in `../project.json` is how multipli meets it:

- `heavy-lane.sh` checks a command first (usage, the allowed commands, the
  write protection, the pinned `dotnet`), then runs
  `.process/scripts/heavy-lock --wait <seconds> --wait <seconds> [--load]
  <command>`, `<seconds>` its own wait (default 1800). A refused command never
  waits for the lock. The environment it gives `heavy-lock` is built: no
  `HEAVY_LOCK_HOLDER` (only `heavy-lock` sets it, with its proof), and
  `DIRECTOR_SETTINGS_DIR` is the account's own
  `<home>/.config/director` (home from the account database, never `~` or
  `$HOME`), because this runs outside the sandbox and a settings folder the
  caller chose could name any lock folder.
  Called without `--wait`, `heavy-lock` waits
  `heavyRuns.waitSeconds` (1800 in `../project.json`), else its own default,
  also 1800 seconds (`heavy-lock.py`, WAIT).
- `heavy-lock` takes the lock and runs `heavyRuns.wrapper`,
  `.claude/scripts/heavy-lane.sh`, with those arguments and
  `HEAVY_LOCK_HOLDER` set to `<descriptor>:<pid>:<slot file>`, and the held
  slot file open at that descriptor, inherited by the run. The second run
  (heavy-lane) accepts the outer allocation only when that proof checks out:
  the descriptor is its own open file description holding the flock on a slot
  file of heavy-lock's lock folder, the slot's record names that pid, and the
  pid is an alive ancestor of heavy-lane. The native broker's executable and
  complete argument vector must identify the exact isolated admission entry,
  with that pid as its direct child. The kernel must also identify the slot's
  vnode as open at the claimed descriptor in that child. A caller-created
  held slot and ancestor record do not establish this binding: heavy-lane
  routes them through `heavy-lock`, so load ceilings and the reviewer lane apply. A
  leftover process of a run retains every authenticated descriptor and keeps
  the corresponding slots held until it ends. A developer load acquires all
  development slots atomically. The wrapper checks the complete allocation
  against the native issuer's parsed invocation, role and pinned policy;
  its current load request must be backed by an issuer load grant. A normal
  developer or QA grant cannot upgrade to load, while a genuine QA load keeps
  its authenticated single-slot allocation.
  What holds: a value that is not `<descriptor>:<pid>:<slot file>` with each
  number of at most 10 digits is no proof, and neither is any proof that fails
  one of the checks above; that run goes through `heavy-lock`, with no error.
  Claimed slots are opened without blocking and must be regular files. A
  record is read only after the issuer's native launch and held slot are verified.
  JSON decoder failures, including recursion limits, invalidate the proof and
  fall through to normal admission; valid long records remain supported.
  The admission entry pins the account's settings directory itself and
  ignores caller holder values. Equivalent canonical spellings of that
  directory retain the fast path; a different policy directory does not.
  Launching the native broker with that entry
  still performs real admission. The configured generic wrapper runs after
  acquisition, and its verified descendant preserves the outer descriptors
  without acquiring a second inner pool.
  macOS uses `/usr/bin/lockf`, `proc_pidinfo`, `proc_pidpath`, `proc_pidfdinfo`
  and `KERN_PROCARGS2`. Linux uses forked `/usr/bin/flock --close` and
  `/proc` executable, full argument vector, start time, parent and descriptor
  information. Admission chooses an independently verified absolute
  interpreter when the caller uses another installation or a virtual
  environment; the configured wrapper keeps its own Python. Admission requires
  an available verified `/usr/bin/python3` or `/opt/homebrew/bin/python3` on
  macOS, or `/usr/bin/python3` or `/usr/local/bin/python3` on Linux, along with
  that platform's broker and kernel inspection facilities. No
  process-name or display-string fallback is accepted.
  Each wrapper process loads the protected admission implementation once and
  reuses interpreter discovery. A new broker selects the first available
  fixed installation (Homebrew before system Python on macOS); proof checking
  resolves installations only until it verifies the claimed image. System
  Python remains supported for an existing supervisor or when Homebrew is absent.
  No arbitrary interpreter path is executed to verify a claim. Every native
  proof still reads and rechecks the live broker and child identities and
  lifetimes; descriptor records, allocation and pinned settings remain fresh.
  Discovery is not shared across processes. This avoids launching both Python
  installations again for each descriptor and nested validation.
  Before any wrapper can start, admission and supervisor cancellation compete
  for one atomic startup decision in the owned scratch directory. Admission
  claims it only after installing its stop handlers. If cancellation wins,
  the supervisor kills the native group immediately and admission cannot launch
  a wrapper. If admission won, the supervisor sends SIGINT to its broker group; the broker
  keeps waiting while admission owns the single grace period and cleans and
  reaps the wrapper group, then scratch is removed. The supervisor has no
  competing kill deadline. Repeated stopping signals cannot interrupt that cleanup.
- `heavy-lock` reads its slots and load ceilings from `heavyRuns` in
  `../project.json` at every launch: `slots` 3, `timeZone`
  `America/New_York`, and `loadCeilings`, the product owner's table
  (received by 21:15:11 EST on 2026-11-12): 08:00 to 21:00 at 25, and 21:00
  to 08:00 at 45. A development run starts only while the 1-minute load
  average is at or below the ceiling for the time.
- The machine settings file is `heavy-lock.json` in the Director's settings
  folder, outside the repository: the folder `DIRECTOR_SETTINGS_DIR` names
  when it is set and not empty, else `~/.config/director` (an absolute
  folder; a relative one exits 2). Its keys are `slots`, `reviewerSlots`,
  `timeZone`, `loadCeilings` and `lockDir`, and no others (an unknown key
  exits 2). The first four override the project's, each replacing the
  project's whole; `lockDir` overrides `heavyRuns.lockDir`.
  It is optional (when it is missing, the project's values hold) and read
  again at every launch. With neither it nor `heavyRuns`, `heavy-lock` defaults
  to three total slots, including one QA reservation, and applies no load ceiling.
- The lock authenticates QA from the native matrix issuer's isolated
  implementation, process identity, arguments and lifetime. The first QA row
  takes the reserved slot and bypasses development load ceilings, including
  while a developer load occupies both development slots. Concurrent QA has
  priority for the next free development slot while the reservation is occupied;
  existing work continues without preemption. Developers use the non-reserved
  capacity even when QA is absent. This implements the reservation and priority
  contract in #1999; environment markers remain compatibility data.
- The lock folder is `heavyRuns.lockDir` in `../project.json`,
  `/tmp/claude/heavy-lock-<uid>`, which every session can write, sandboxed
  or not; a `lockDir` in the machine settings file overrides it. Either is
  an absolute path with no NUL, every `<uid>` in it standing for this
  user's numeric ID, normalized (a trailing slash dropped) before the folder
  is made, mode 0700. The kit's own default, with
  neither, is `heavy-lock-<uid>` in the system temp folder
  (`tempfile.gettempdir()`, which follows `TMPDIR`), and that differs
  between a Claude sandbox and an unsandboxed session, so this project sets
  `lockDir` (architect ruling, received by 15:26:46 EST 2026-11-13).
- Over capacity or the ceiling, a caller waits up to that wait, printing
  why, then the time it waited as waiting time, not working time. When the wait runs out, it exits 3 naming
  each holder or the load. A holder whose process is gone is reclaimed, with
  one line naming it.

Source: `.claude/scripts/heavy_lane.py` (TARGET, OPT_IN, FILTER,
DOTNET_OPTIONS, REFUSED, DOTNET, POOLS), `.process/project/heavy_lane.py`
(NO_BUILD_SERVERS, `environment`), `.claude/scripts/write_protection.py`
(ENTRY, TOOLS_ENTRY, RULE) and `.claude/skills/team-orchestration/SKILL.md`
step 6, on origin/main; `.claude/scripts/write_protection.py` (KIT_ENTRY,
KIT_RULE, PROJECT_ENTRY, PROJECT_RULE), `.process/scripts/heavy-lock.py`
(`tuning`, `is_reviewer`, `attempt`, `settings_path`, `load_settings`,
LOCK_DIR, WAIT and `main`) and #1751 for the machine-wide lock.
