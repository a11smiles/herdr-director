# Testing Director and the shared process

Run everything from the repository root. Nothing here depends on a particular project.

## The suites

| Suite | Command | What it covers |
|---|---|---|
| Director (mod) | `node tests/run.mjs` | Unit tests for `mods/director/lib` (`tests/unit/*.test.mjs`, plus Python helper tests `*.test.py`) and the render test (`tests/render/`). See `tests/README.md`. |
| Unit | `python3 process-development/run-tests.py --suite unit` | The shared runtime's unit tests (`process-development/tests/unit`). About four minutes. |
| Retained | `python3 process-development/run-tests.py --suite retained` | Carried scripts' own suites. Hosted CI splits it into four balanced shards: `--shard 1/4` to `4/4`. |
| Integration | `python3 process-development/run-tests.py --suite integration` | Project registration, broker recovery, stage limits, signing, worker isolation, train assembly. Needs Git, OpenSSH, Node.js, Python 3, `hc` and a Docker engine, with the two disposable images built as `process-development/README.md` shows. |
| Offline | `python3 process-development/run-tests.py --suite offline` | Unit, retained and integration together (the default). |
| Provider | `python3 process-development/run-tests.py --suite provider` | Real model providers. It consumes provider usage, is never part of CI and never part of a pull request's evidence unless someone runs it deliberately. |
| Adoption (opt-in) | `PROCESS_VETTING_MULTIPLI_CLONE=<checkout> python3 process-development/run-tests.py --suite adoption` | The maintainer harness: the project-adoption rehearsals (`process-development/harness/tests/project_adoption`) and the harness's own unit tests (`process-development/harness/tests/unit`), run in a harness root staged from this checkout. It replays a sample adopting project's pinned revision, so the variable must name a checkout of that project; it is never part of CI. The whole suite is longer than the runner's 55-minute budget, so run it in shards with `--shard INDEX/TOTAL` (for example `--shard 1/4` to `4/4`; commands are dealt round-robin, slowest first). `test_matrix_tools` alone takes about 70 minutes, so the runner splits it into four slices of its cases (`ADOPTION_SLICES` in `run-tests.py`, each run with `PROCESS_TEST_SHARD=INDEX/4`, which the module's `load_tests` honours through `harness/tests/project_adoption/shard_support.py`); the slices land in different shards and together run every case once. Run one slice by hand from a root built with `stage-harness.py` with `PROCESS_TEST_SHARD=2/4 PYTHONPATH=.:tests/project_adoption python3 -B -m unittest test_matrix_tools`. Reports go to `PROCESS_VETTING_DIR` (default: the git-ignored `process-development/vetting`). |

To run one unit, integration or provider case, name it by module, class and method and repeat `--case` for several:

    python3 process-development/run-tests.py --suite unit --case test_dispatch.DispatchTests.test_five_per_stage

The runner copies the shipped `.process` tree, the tests and the packaging into a temporary directory, gives the tests a disposable `HOME`, and runs them there, so a run never reads or writes your own `~/.process`. It has a 55-minute budget (`--timeout-seconds`, at most 3300).

## The maintainer harness

The release and qualification tooling (`release_snapshot.py`, `build-release.py`, `qualify.py`, `rehearse.py`, `report-release.py`, `distribution_evidence.py`) is in `process-development/`, with its registers (`harness/register`), audit programs (`harness/audit`), tests (`harness/tests`) and the adoption rehearsal fixtures (`harness/integration/multipli`, a sample adopting project's overlay; shared shipped code never depends on it). These tools expect one root holding `kit/`, `tests/`, `register/`, `integration/` and the scripts side by side. Build it from the checkout with `python3 process-development/stage-harness.py <new directory>`; `kit/` is a copy of this repository's `.process/`. Nothing reads from or writes to `~/.process`: the harness locates itself from its own files, the adopting project's checkout is the explicit `PROCESS_VETTING_MULTIPLI_CLONE`, and reports, scratch builds and packaged releases go to `PROCESS_VETTING_DIR` (default `process-development/vetting`, git-ignored).

## Measuring coverage

Coverage tooling is not a dependency of the repository. Install it in a throwaway environment.

Python (coverage.py, with branch coverage and subprocess measurement):

    python3 -m venv "$TMPDIR/venv" && "$TMPDIR/venv/bin/pip" install coverage
    work=$(mktemp -d)
    cp -R .process "$work/kit"; mkdir "$work/tests" "$work/home"; chmod 700 "$work/home"
    cp -R process-development/tests/unit "$work/tests/unit"
    cp -R process-development/packaging "$work/packaging"
    cp process-development/audit-executables.py process-development/model-check.py "$work/"
    cd "$work" && printf '[run]\nbranch = True\nsource = kit\npatch = subprocess\n' > .coveragerc
    env -i PATH="$PATH" HOME="$work/home" GIT_CONFIG_NOSYSTEM=1 \
      "$TMPDIR/venv/bin/python3" -B -m coverage run -m unittest discover -s tests/unit
    "$TMPDIR/venv/bin/python3" -m coverage combine; "$TMPDIR/venv/bin/python3" -m coverage report --skip-empty

This lays the files out the way the runner does, so the report names `kit/...` paths. Add `-p 'test_name*.py'` to measure one module (verified with a single module). Measure the whole unit suite for a meaningful figure; a single module reports low coverage by design.

JavaScript: Node writes raw V8 coverage when `NODE_V8_COVERAGE=<dir>` is set, for example `NODE_V8_COVERAGE=<dir> node tests/run.mjs`. Convert it with a coverage reporter of your choice (for example c8's `report --temp-directory <dir>`); that conversion is not part of the repository's tooling.

## Hosted-lane constraints

The hosted lanes (`.github/workflows/director-tests.yml`, Ubuntu) run the Director and unit suites inside `unshare --mount --pid --fork --mount-proc`, as an unprivileged user. A test that passes on a laptop can fail there, so write tests that hold in both places:

- The test process is PID 1 of its namespace and never reaps children. Zombies are not collected. Do not wait for a process to disappear by polling `kill(pid, 0)` or `/proc`; wait on a child you started, and clean up only the PIDs you started (never `pkill -f`).
- Git has no identity. Commands that commit must pass `-c user.name=... -c user.email=...` or set the identity in the test's own repository; never read the developer's global config.
- There are no macOS APIs: no Keychain, `launchctl`, `osascript`, `pbcopy`, and BSD-only flags. Linux and macOS tools differ (`sed -i`, `date`, `stat`); use Python for portable file work. There is also no `timeout` or `setsid` on macOS, so do not rely on them in scripts that must run on both.
- No network, live providers or Docker in the unit lane. Docker is only for the integration lane.
- Tests must be deterministic: no wall-clock sleeps standing in for synchronization, no dependence on directory order, no dependence on the machine's timezone or locale.
- Tests must be self-contained under a temporary `HOME`; they must not depend on a project, a repository name, a tracker layout or a user.

## Writing tests: at most three per method

Give each method (function) of shipped code at most three direct unit tests. Before adding one, search for existing tests of that method and extend or reuse them. Choose the three that carry the most information: the main path, the principal boundary or failure, and one case that distinguishes the method from a plausible wrong implementation. Further behaviours belong in a retained or integration test that exercises the method through its real caller. Never weaken or delete an existing test to make room.

CI enforces this with `python3 -B scripts/check-test-rule.py` (the `test-rule` job of `.github/workflows/repo-guards.yml`; run it locally before pushing). It parses the tests with `ast` and counts, for every function whose name is defined exactly once under `.process/`, the `test*` methods in `process-development/tests/unit` and `tests/` that call it as the subject of an assertion (inside `assert*`/`assertRaises`, or its result read by one). A table-driven test with `subTest` counts once, so consolidate cases into a table instead of adding methods. Calls that only prepare state (including a result that is passed on to another call, or only used to locate a file), calls passed as arguments of another call, names reached through an import alias or a helper that only forwards its parameters (these resolve to the shipped function, so renaming cannot hide a call), names shared by several definitions, names that collide with builtins or the standard library, and names also defined as test helpers are not counted. A function that truly needs more tests gets a line `name<TAB>limit<TAB>reason` in `scripts/test-rule-allowlist.txt` (the file is absent while no function needs an exception; every entry must state why, and an entry that is no longer needed fails the check); a missing reason, or an entry that is no longer needed, fails the check. `--list` prints every function with its count.
