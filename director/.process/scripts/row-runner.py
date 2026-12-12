"""Run every row of Codex's full matrix run at the train head, rows that share no resource at the same time.
Run through row-runner, from the train checkout's root:

row-runner run [--serial] [--whole] --record <file>

The rows are the matrix of the checkout's .process/project.json. What a row needs is read, never typed: heavy from
its `heavy` key, SQL from matrixFixture.rows; every row may bind ports. Each row starts on one of three launch paths,
its `heavy` key, SQL from matrixFixture.rows, split from codex.splitRows; every row may bind ports. Each row starts
on one of four launch paths, every path absolute (the checkout's real path joined with the relative names below):

- a split row (codex.splitRows): ROW_TIMING run --record <record> --output <row log> --row <id> -- SUITE_SPLIT
  run --row <id> --record <record> [--offsets <o1,...>], from the checkout, never itself through the heavy wrapper:
  suite-split runs its build and its workers, each through the wrapper on its own slot. It takes all heavy capacity
  (heavy_cap() units) while it runs and, when it isn't a SQL row, that many reviewer-band offsets, passed as
  --offsets; a SQL split row's workers each lease their own pool. It keeps one record line, one results.json entry
  and its summary, suite-split's last line;
- a SQL row (every one is heavy): WRAPPER TEST_ENVIRONMENT train --task <id> ROW_RUNNER on-fixture -- ROW_TIMING
  run --record <record> --output <row log> --row <id> -- WRAPPER <the row's command>. The outer heavy wrapper holds
  one development slot for the whole of test-environment (lease, fixture, row, cleanup); the inner one keeps that
  admission (row-runner.py:238–244, test_environment.py:709–727). The on-fixture step runs the rest of the chain
  in test-environment's clone, <run>/clone, where the project's adapter wrote the settings files the row's build reads,
  with the fixture's environment (row-runner.py:199–224, qa-matrix.py:664–671, matrix_fixture.py:111–118). With every
  pool held, test-environment exits LEASE_REFUSED (13) before it runs anything, so that attempt writes no record
  line: the row hasn't run and is launched again (below);
- a heavy row that isn't SQL: ROW_TIMING run --record <record> --output <row log> --row <id> -- WRAPPER --pool
  codex --port-offset <n> <the row's command>, n a reviewer-band offset (REVIEWER_BAND);
- any other row: ROW_TIMING run --record <record> --output <row log> --row <id> -- <the row's command>, from its
  `cwd`, never through the heavy wrapper and never counted against heavy capacity, with the reviewer's pool (the
  variables of codex.environment) and codex.portOffsetVariable, E2E_PORT and E2E_DEV_PORT for its reviewer-band
  offset in its environment.

Order : one queue per resource: heavy capacity, the reviewer-
band offsets and the task pools. Each pass takes the waiting rows in matrix order and starts each one whose every
resource is free and has no earlier waiting row queued on it (a row that can't start queues on each resource it is
short of); resources free only between passes, so rows sharing a resource start in matrix order among themselves
and a row waiting on a resource never holds back a later row that needs none of it. At most heavy_cap() units of
heavy capacity are taken at once, one per heavy row, all of them by a split row: codex.heavyRows (the product
owner's 2) or the development slots heavy-lock allows (its effective slots less the one QA reservation), whichever
is smaller. No SQL row starts while an earlier-started one is still waiting for its heavy admission or its lease
(its row log doesn't exist yet), so SQL rows contending for one free pool lease it in matrix order. After a lease
refusal no SQL row starts until one of the run's SQL rows ends or RETRY seconds pass; the refused row goes back to
its place in matrix order. --serial starts one row at a time, in matrix order, on the same paths. --whole runs every
split row unsplit, as the matrix gives it, with only its manifest added (suite-split's whole(), into its artifact
folder), on the heavy or SQL path, for the before side of the split's evidence; every other row runs as without it.

Evidence: each row's own output is <id>.log in the record's folder (row-timing's --output), the outer command's
output <id>.out and error <id>.err beside it; results.json there holds one entry per matrix id, in matrix order:
id, command, cwd, head (the checkout's full SHA), path, exit (the row's own, from its record line), summary (the last
non-empty line of its log), outerExit, outerLine (the outer error's last non-empty line) and result (result_for: a
split row whose summary reports a blocked worker and no failed one, or a build BLOCKED, is BLOCKED).
For a command containing qa-matrix's PR number placeholder, the checkout branch's PR must be at the tested commit.
The runner resolves its number before launching rows and rechecks its head afterward. A missing or changed PR blocks
the rows that depend on it. The resolved command is recorded alongside the row's exit (row-runner.py:506–512,557–589,616–633).
run.json holds the run's start and end (row-timing's current_time, read before the first launch and after the last
row's cleanup) and wallSeconds; the last stdout line is "run wall: <seconds> s (<start> to <end>)".

Exit codes: 0 when every row ran and passed; 1 when any row is FAIL or BLOCKED; 2, with one line on stderr and no row
run, for a bad argument (USAGE), a project.json with no usable matrix, a head git can't name, or a record folder that
isn't one.

row-runner on-fixture [--in-place] -- <command>..., test-environment's command on the SQL path: runs the command
where qa-matrix's on_fixture puts a fixture row on the round fixture test-environment provisioned (FIXTURE_RUN names its
run folder): the folder it was started from, relative to this checkout, in the fixture's clone, or with --in-place (a
split row's SQL worker, built in the checkout) the folder it was started from; with the fixture's variables either way.
See row-runner.py:171–224,644–654 for argument handling, clone placement, inherited slots and command exit.
"""
import json
import os
import re
import runpy
import subprocess
import sys
import time
# G5: L17-L19,L21 -> L214-L224,L238-L244 ../project/test_environment.py:L709-L727 qa-matrix.py:L658-L671 ../project/matrix_fixture.py:L96-L118
USAGE = "usage: row-runner run [--serial] [--whole] --record <file>"
FIXTURE_USAGE = "usage: row-runner on-fixture [--in-place] -- <command>..."
FIXTURE_RUN = "PROCESS_FIXTURE_RUN_DIRECTORY"
PORT_OFFSET = "PROCESS_PORT_OFFSET"
HERE = os.path.dirname(os.path.realpath(__file__))
PROJECT = os.path.join(".process", "project.json")
LOCAL_KIT = os.path.basename(os.path.dirname(HERE)) == ".process" and not os.path.isfile(os.path.join(HERE, "..", "release-manifest.json"))
COMMANDS = os.path.join(".process", "scripts") if LOCAL_KIT else HERE
ROW_RUNNER = os.path.join(COMMANDS, "row-runner")
TEST_ENVIRONMENT = os.path.join(COMMANDS, "test-environment")  # the kit's own supervisor, unless testEnvironment.supervisor names another
ROW_TIMING = os.path.join(COMMANDS, "row-timing")
SUITE_SPLIT = os.path.join(COMMANDS, "suite-split")
REVIEWER_BAND = tuple(10500 + 50 * step for step in range(12))  # the reviewer's 10500..11050
PORT_BASES = {"E2E_PORT": 3100, "E2E_DEV_PORT": 3101}
LEASE_REFUSED = 13  # test-environment's EXIT["held"]: every pool held, nothing run
CANT_START = 127  # row-timing's exit when the command can't start
LOCK_LINE = "heavy-lock: "  # heavy-lock's own refusal lines (qa-matrix.py LOCK_LINE)
RETRY = 5.0  # seconds before a refused SQL row is tried again when no SQL row of the run ends first
# suite-split's last line when a worker or its build was blocked and none failed
SPLIT_BLOCKED = re.compile(r"suite-split: (?:[0-9]+ workers, [0-9]+ passed, 0 failed, [1-9][0-9]* blocked|"
                           r"build BLOCKED .*)")
POLL = 0.05
RETRY_ROW = "retry"
# G5: L20 -> L214-L224,L238-L244 ../project/test_environment.py:L709-L727 qa-matrix.py:L658-L671 ../project/matrix_fixture.py:L96-L118 L238-L244
# G5: L22 -> L214-L224,L238-L244 ../project/test_environment.py:L709-L727 qa-matrix.py:L658-L671 ../project/matrix_fixture.py:L96-L118 L199-L224 qa-matrix.py:L664-L671 ../project/matrix_fixture.py:L111-L118
class Refusal(Exception):
    """A bad argument or project: one line on stderr, exit 2, no row run."""


def fixture_supervisor(project):
    """The SQL row's supervisor: testEnvironment.supervisor of project.json (a path inside the checkout, or
    @process/scripts/<name> for a kit script) when it names one, else the kit's own test-environment."""
    named = (project.get("testEnvironment") or {}).get("supervisor")
    if named is None:
        return TEST_ENVIRONMENT
    if (not isinstance(named, str) or not re.fullmatch(r"(?:@process/scripts/)?[A-Za-z0-9_.][A-Za-z0-9_./-]*", named)
            or any(part in ("", ".", "..") for part in named.split("/"))):
        raise Refusal("project.json testEnvironment.supervisor must be a relative path inside the checkout or @process/scripts/<name>")
    return os.path.join(COMMANDS, named[len("@process/scripts/"):]) if named.startswith("@process/scripts/") else named

# G5: L25 -> L245-L249; L29 -> L250-L271; L51-L52 -> L506-L512,L557-L589,L611-L628; L53 -> L506-L512,L557-L589,L611-L628 L506-L512,L557-L589,L616-L633
# G5: L61-L64 -> L171-L224,L644-L656; L65 -> L171-L224,L644-L656 L171-L224,L644-L654; L85 -> L86
class Row:
    def __init__(self, index, entry, sql, split=False, project=None):
        self.index, self.id, self.command = index, entry["id"], list(entry["command"])
        self.cwd, self.heavy, self.sql = entry.get("cwd"), bool(entry.get("heavy")), sql
        self.split, self.environment = split, {}
        project = project or {}
        self.wrapper = (project.get("heavyRuns") or {}).get("wrapper")
        self.checkout_sql_tools = sql and (project.get("codex") or {}).get("checkoutSqlRowTools") is True
        self.test_environment = fixture_supervisor(project)
        self.offset_variable = (project.get("codex") or {}).get("portOffsetVariable", PORT_OFFSET)
        groups = (project.get("codex") or {}).get("exclusiveRowGroups", {})
        self.exclusive = {("exclusive", name) for name, members in groups.items() if self.id in members}

    def needs(self):
        """The resources the row takes while it runs."""
        found = {"heavy"} if self.heavy else set()
        return found | ({"pool"} if self.sql else {"offset"}) | self.exclusive

    def units(self, cap):
        """The heavy capacity the row takes while it runs: all of it for a split row."""
        return cap if self.split else int(self.heavy)

    def offsets(self, cap):
        """How many reviewer-band offsets the row takes while it runs."""
        return 0 if self.sql else cap if self.split else 1


def kit_script(name):
    """The names of the kit script `name` beside this one, loaded once, never copied."""
    return runpy.run_path(os.path.join(HERE, name), run_name=name.replace("-", "_").replace(".py", ""))

# G5: L133-L134 -> L135-L140
def matrix_of(project):
    """The project's matrix; a Refusal unless it is a non-empty list of rows, each with a string id and a non-empty
    command of strings."""
    matrix = project.get("matrix")
    if not isinstance(matrix, list) or not matrix or not all(
            isinstance(entry, dict) and isinstance(entry.get("id"), str) and isinstance(entry.get("command"), list)
            and entry["command"] and all(isinstance(word, str) for word in entry["command"]) for entry in matrix):
        raise Refusal("row-runner: %s has no usable matrix" % PROJECT)
    return matrix

# G5: L144-L145 -> L146-L149
def read_rows(project):
    """The matrix as Rows, in its order, each a SQL row when matrixFixture.rows lists it and a split row when
    codex.splitRows does; a Refusal for a matrix that isn't a list of rows with ids and commands."""
    sql = set((project.get("matrixFixture") or {}).get("rows") or ())
    split = set((project.get("codex") or {}).get("splitRows") or ())
    matrix = matrix_of(project)
    return [Row(index, entry, entry["id"] in sql, entry["id"] in split, project) for index, entry in enumerate(matrix)]

# G5: L153 -> L154-L155
def development_slots(project, environ, lock):
    """heavy-lock's effective slots for this project and machine, less the one QA reservation."""
    settings = lock["load_settings"](environ)
    return lock["tuning"](project.get("heavyRuns") or {}, settings).get("slots", lock["CAPACITY"]) - 1


def heavy_cap(project, environ, lock=None):
    """min(codex.heavyRows, heavy-lock's effective slots less the one QA reservation), at least 1."""
    lock = lock or kit_script("heavy-lock.py")
    slots = development_slots(project, environ, lock)
    rows = (project.get("codex") or {}).get("heavyRows", 1)
    return max(1, min(rows, slots))

# G5: L167 -> L168-L168
def fixture_step(checkout, in_place=False, checkout_tools=False):
    """The words that run a command on test-environment's round fixture: row-runner on-fixture [--in-place] --."""
    return [sql_tool(checkout, ROW_RUNNER, checkout_tools), "on-fixture"] + (["--in-place"] if in_place else []) + ["--"]


def sql_tool(checkout, entry, checkout_tools):
    """Select the exact checkout launcher when the project's SQL supervisor authenticates that path."""
    if checkout_tools:
        return os.path.join(checkout, ".process", "scripts", os.path.basename(entry))
    return os.path.join(checkout, entry)

# G5: L172 -> L173-L177 L76-L76
def fixture_arguments(args):
    """(in_place, command) of on-fixture's words `[--in-place] -- <command>...`; a Refusal (FIXTURE_USAGE) otherwise."""
    in_place = args[:1] == ["--in-place"]
    rest = args[1:] if in_place else args
    if len(rest) < 2 or rest[0] != "--":
        raise Refusal(FIXTURE_USAGE)
    return in_place, rest[1:]

# G5: L181 -> L182-L187 L77-L77
def fixture_checkout():
    if LOCAL_KIT:
        return os.path.dirname(os.path.dirname(HERE))
    sys.path.insert(0,HERE)
    try:
        from train_project import project_file
        return os.path.dirname(os.path.dirname(project_file(HERE)))
    except ValueError as error:
        raise Refusal(str(error)) from error
    finally:
        sys.path.pop(0)


def fixture_run(environ):
    """The run folder of the round fixture test-environment provisioned (FIXTURE_RUN); a Refusal when it isn't set."""
    project = read_project(fixture_checkout())
    variable = (project.get("matrixFixture") or {}).get("runDirectoryVariable", FIXTURE_RUN)
    run = environ.get(variable)
    if not run:
        raise Refusal("row-runner: %s isn't set, so there is no round fixture to run on" % variable)
    return run

# G5: L191-L192 -> L193-L196
def caller_folder(in_place):
    """None with --in-place, else the folder this process was started from, relative to this checkout ("" for its
    root)."""
    if in_place:
        return None
    folder = os.path.relpath(os.path.realpath(os.getcwd()), fixture_checkout())
    return "" if folder == "." else folder

# G5: L200-L201 -> L202-L206 L604-L629
def fixture_place(run, environ, folder):
    """(cwd, environment) qa-matrix's on_fixture gives a row in `folder` on the fixture at `run`; a Refusal, without
    qa-matrix's prefix, for its Failure."""
    matrix = kit_script("qa-matrix.py")
    try:
        return matrix["inherited_fixture"](run, environ, folder)
    except matrix["Failure"] as failure:
        raise Refusal("row-runner: %s" % str(failure).replace("qa-matrix: ", "", 1))

# G5: L210 -> L211-L211
def fixture_slot_descriptors():
    """The row's authenticated heavy slot descriptors."""
    return kit_script("row-timing.py")["slot_descriptors"]()

# G5: L215-L218 -> L219-L223 L77-L77
def on_fixture(args, environ=None):
    """The exit code of the command after `--`, run where qa-matrix's on_fixture puts a fixture row on the round
    fixture test-environment provisioned (its run folder in FIXTURE_RUN): the folder it was started from, relative to
    this checkout, in the fixture's clone, or with --in-place the folder it was started from, with the fixture's
    variables. A Refusal for a bad argument or when there is no fixture to run on (FIXTURE_RUN unset)."""
    environ = os.environ if environ is None else environ
    in_place, command = fixture_arguments(args)
    run = fixture_run(environ)
    cwd, environment = fixture_place(run, environ, caller_folder(in_place))
    return subprocess.call(command, cwd=cwd, env=environment, pass_fds=fixture_slot_descriptors())

# G5: L227 -> L228-L229 L83-L83
def timing_words(row, checkout, record):
    """The words that time the row into the record: ROW_TIMING run --record <record> --output <row log> --row <id> --."""
    return [sql_tool(checkout, ROW_TIMING, row.checkout_sql_tools), "run", "--record", record, "--output", log_path(record, row.id, "log"),
            "--row", row.id, "--"]

# G5: L233 -> L234-L235 L84-L84
def split_launch(row, checkout, record, timing, offset):
    """The split row's argv: `timing`, then SUITE_SPLIT run for it, with --offsets when it was given any."""
    return (timing + [os.path.join(checkout, SUITE_SPLIT), "run", "--row", row.id, "--record", record]
            + (["--offsets", ",".join(str(each) for each in offset)] if offset else []))

# G5: L239 -> L240-L242
def sql_launch(row, checkout, timing):
    """The SQL row's argv: wrapper, test environment, fixture step, timing, wrapper and the row's command."""
    wrapper = os.path.join(checkout, row.wrapper)
    return ([wrapper, os.path.join(checkout, row.test_environment), "train", "--task", row.id] + fixture_step(checkout, checkout_tools=row.checkout_sql_tools)
            + timing + [wrapper] + row.command)

# G5: L246 -> L247-L247
def heavy_launch(row, checkout, timing, offset):
    """The heavy row's argv: timing, the configured wrapper with the reviewer's pool and offset, and the command."""
    return timing + [os.path.join(checkout, row.wrapper), "--pool", "codex", "--port-offset", str(offset)] + row.command

# G5: L251-L252 -> L253-L256
def plain_environment(environment, reviewer, offset, variable):
    """`environment` with the reviewer's pool, offset variable, E2E_PORT and E2E_DEV_PORT for the
    reviewer-band offset `offset`."""
    environment.update(reviewer)
    environment[variable] = str(offset)
    environment.update((name, str(base + offset)) for name, base in PORT_BASES.items())
    return environment


def launch(row, checkout, record, offset, reviewer):
    """(argv, cwd, environment) for the row on its launch path; `offset` a tuple of offsets for a split row."""
    timing = timing_words(row, checkout, record)
    environment = dict(os.environ, **row.environment)
    if row.split:
        return split_launch(row, checkout, record, timing, offset), checkout, environment
    if row.sql:
        return sql_launch(row, checkout, timing), checkout, environment
    if row.heavy:
        return heavy_launch(row, checkout, timing, offset), checkout, environment
    return (timing + row.command, os.path.join(checkout, row.cwd) if row.cwd else checkout,
            plain_environment(environment, reviewer, offset, row.offset_variable))


def log_path(record, row, kind):
    return os.path.join(os.path.dirname(record), "%s.%s" % (row, kind))

# G5: L278 -> L279-L287
def reap(running, finish):
    """(row, offsets taken, outcome) of each running row finish() says has ended, each taken out of `running`."""
    ended = []
    for key in list(running):
        row, handle, taken = running[key]
        outcome = finish(row, handle)
        if outcome is None:
            continue
        del running[key]
        ended.append((row, taken, outcome))
    return ended

# G5: L291 -> L292-L292
def requeue(pending, row):
    """`pending` with the refused `row` back in its place in matrix order."""
    return sorted(pending + [row], key=lambda each: each.index)

# G5: L296-L297 -> L298-L300 L90-L90
def next_hold(hold, row, outcome, clock):
    """The time before which no SQL row starts, after `row` ended with `outcome`: RETRY seconds from now after a lease
    refusal, none once a SQL row ends, else `hold` as it was."""
    if outcome == RETRY_ROW:
        return clock() + RETRY
    return None if row.sql else hold

# G5: L304 -> L305-L305
def lifted(hold, clock):
    """`hold`, or None once its time has come."""
    return None if hold is not None and clock() >= hold else hold

# G5: L309 -> L310-L310
def heavy_taken(running, cap):
    """The heavy capacity the running rows take."""
    return sum(row.units(cap) for row, _, _ in running.values())

# G5: L314 -> L315-L315
def sql_waiting(running, admitted):
    """Whether a running SQL row is still waiting for its heavy admission or its lease."""
    return any(row.sql and not admitted(row, handle) for row, handle, _ in running.values())

# G5: L319-L320 -> L321-L322
def shortfall(row, heavy, cap, pool_closed, free):
    """The resources the row needs and can't have now: heavy capacity beyond `cap` with `heavy` taken, a pool while
    `pool_closed`, or more reviewer-band offsets than the `free` ones."""
    full = (("heavy", heavy + row.units(cap) > cap), ("pool", pool_closed), ("offset", free < row.offsets(cap)))
    return {name for name, short in full if name in row.needs() and short}

# G5: L326-L327 -> L328-L331
def waits(row, short, queued):
    """Whether the row waits: it is `short` of a resource or needs one an earlier waiting row is `queued` on. A waiting
    row is queued on each resource it is short of."""
    if short or row.needs() & queued:
        queued |= short
        return True
    return False

# G5: L335-L336 -> L337-L338
def take_offsets(offsets, row, cap):
    """(taken, offset): the row's reviewer-band offsets taken from the front of `offsets`, and what start() gets: a
    tuple of them for a split row, else the one taken or None."""
    taken = [offsets.pop(0) for _ in range(row.offsets(cap))]
    return taken, tuple(taken) if row.split else taken[0] if taken else None

# G5: L342-L344 -> L350-L364; L345-L348 -> L350 L350-L364; L349 -> L350 L350-L364 L314-L319,L350-L364
def start_ready(pending, running, offsets, cap, serial, held, start, admitted):
    """Starts, in matrix order, each pending row whose every resource is free and that no earlier waiting row is queued
    ahead of (one at a time when `serial`); `held` closes the pool. Each started row moves from `pending` to `running`
    with the offsets it took."""
    # Rows are checked in matrix order and resources free only between passes, so an earlier waiting row always
    # gets a freed resource first and a later row that needs none of what it waits for starts at once; a row that
    # can't start queues on each resource it is short of, so a later row never takes one from it.
    # A SQL row still waiting for its heavy admission or its lease holds back every later SQL row, so rows that
    # contend for one free pool lease it in matrix order (row-runner.py:314–319,350–364).
    heavy, queued = heavy_taken(running, cap), set()
    occupied = {group for active, _, _ in running.values() for group in active.exclusive}
    waiting = sql_waiting(running, admitted)
    for row in list(pending):
        if serial and running:
            break
        short = shortfall(row, heavy, cap, held or waiting, len(offsets))
        if waits(row, short | (row.exclusive & occupied), queued):
            continue
        taken, offset = take_offsets(offsets, row, cap)
        running[row.id] = (row, start(row, offset), taken)
        pending.remove(row)
        heavy += row.units(cap)
        occupied.update(row.exclusive)
        waiting = waiting or row.sql


def run_rows(rows, cap, serial, start, finish, admitted, clock=time.monotonic, sleep=time.sleep):
    """Runs every row once through start(row, offset) -> handle and finish(row, handle) -> None while it runs, RETRY_ROW
    when it didn't run, else its outcome; admitted(row, handle) says whether a running SQL row is past its lease and
    heavy admission; returns {id: outcome}."""
    pending, running, outcomes = list(rows), {}, {}
    offsets, hold = list(REVIEWER_BAND), None
    while pending or running:
        for row, taken, outcome in reap(running, finish):
            offsets = sorted(offsets + list(taken))
            hold = next_hold(hold, row, outcome, clock)
            if outcome == RETRY_ROW:
                pending = requeue(pending, row)
            else:
                outcomes[row.id] = outcome
        hold = lifted(hold, clock)
        start_ready(pending, running, offsets, cap, serial, hold is not None, start, admitted)
        if pending or running:
            sleep(POLL)
    return outcomes


def record_line(record, row):
    """The record's line for `row`, or None."""
    try:
        with open(record, encoding="utf-8") as f:
            lines = [json.loads(text) for text in f.read().splitlines() if text.strip()]
    except (OSError, ValueError):
        return None
    found = [line for line in lines if isinstance(line, dict) and line.get("id") == row]
    return found[-1] if found else None


def last_line(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = [text.strip() for text in f.read().splitlines() if text.strip()]
    except OSError:
        return ""
    return lines[-1] if lines else ""

# G5: L409-L410 -> L411-L411
def passed_result(outer):
    """The result of a row whose own command exited 0: PASS when the outer chain exited 0 too, else BLOCKED (a step
    after the row, its cleanup, failed)."""
    return "PASS" if outer == 0 else "BLOCKED"

# G5: L415 -> L416-L416
def lock_refused(row, summary):
    """Whether heavy-lock refused the heavy row: its summary is one of heavy-lock's own refusal lines."""
    return row.heavy and summary.startswith(LOCK_LINE)

# G5: L420 -> L421-L421
def split_blocked(row, summary):
    """Whether the split row's summary reports a blocked build, or a blocked worker and no failed one."""
    return row.split and bool(SPLIT_BLOCKED.fullmatch(summary))

# G5: L425-L426 -> L427-L429
def failed_result(row, inner, summary):
    """The result of a row whose own command exited `inner`, not 0: BLOCKED when it couldn't start, when heavy-lock
    refused it (lock_refused) or when its split summary says so (split_blocked); else FAIL."""
    if inner == CANT_START or lock_refused(row, summary) or split_blocked(row, summary):
        return "BLOCKED"
    return "FAIL"


def result_for(row, outer, line, summary):
    """PASS, FAIL or BLOCKED from the outer exit and the row's own record `line` (None when it never ran)."""
    if line is None:
        return "BLOCKED"
    inner = line.get("exit")
    return passed_result(outer) if inner == 0 else failed_result(row, inner, summary)

# G5: L441 -> L442-L446
def read_project(checkout):
    """The checkout's project.json; a Refusal when it can't be read."""
    try:
        with open(os.path.join(checkout, PROJECT), encoding="utf-8") as f:
            project = json.load(f)
        resolver = os.path.join(HERE, "heavy_wrapper.py")
        if os.path.isfile(resolver):
            return runpy.run_path(resolver)["project_with_wrapper"](project, resolve_matrix=True)
        return project
    except (OSError, ValueError):
        raise Refusal("row-runner: %s can't be read" % PROJECT)

# G5: L450 -> L451-L453
def record_file(record):
    """The record's absolute path; a Refusal unless it is a .jsonl file in a folder that exists."""
    if not record.endswith(".jsonl") or not os.path.isdir(os.path.dirname(os.path.abspath(record))):
        raise Refusal("row-runner: the record must be a .jsonl file in a folder that exists")
    return os.path.abspath(record)

# G5: L457 -> L458-L462
def head_of(checkout, git="git", environ=None):
    """The checkout's full head SHA; a Refusal when git can't name it."""
    head = subprocess.run([git, "-C", checkout, "rev-parse", "HEAD"], env=environ, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, universal_newlines=True)
    if head.returncode != 0:
        raise Refusal("row-runner: git can't name the checkout's head")
    return head.stdout.strip()

# G5: L466-L467 -> L468-L474 L604-L629
def unsplit(project, rows, record, checkout):
    """--whole: each split row of `rows` takes the unsplit command and manifest suite-split's whole() gives, into the
    run's artifact folder, which is made; it runs on its heavy or SQL path."""
    split = kit_script("suite-split.py")
    folder = split["artifact_folder"](record)
    os.makedirs(os.path.join(checkout, folder), mode=0o700, exist_ok=True)
    for row in rows:
        if row.split:
            row.command, row.environment = split["whole"](project, row.id, folder, checkout)
            row.split = False

# G5: L478 -> L479-L482; L482 -> L477-L482
def remove_stale_log(record, row):
    """Removes the log an earlier pass of the row left, which is neither admission nor summary."""
    try:
        os.remove(log_path(record, row, "log"))
    except FileNotFoundError:
        pass  # no earlier pass left a log, so there is nothing to remove

# G5: L486 -> L487-L492
def start_row(row, offset, checkout, record, reviewer):
    """The row's (argv, cwd, process), or None if its checkout moved before launch."""
    if not at_head(checkout, row.environment["PROCESS_MATRIX_HEAD"]):
        return None
    argv, cwd, environment = launch(row, checkout, record, offset, reviewer)
    remove_stale_log(record, row.id)
    with open(log_path(record, row.id, "out"), "wb") as out, open(log_path(record, row.id, "err"), "wb") as err:
        return argv, cwd, subprocess.Popen(argv, cwd=cwd, env=environment, stdout=out, stderr=err)

# G5: L496-L497 -> L498-L498 L87-L87
def lease_refused(row, outer, line):
    """Whether the row is a SQL row that doesn't split whose chain exited LEASE_REFUSED with no record line: every
    pool was held, so it hasn't run."""
    return row.sql and not row.split and outer == LEASE_REFUSED and line is None

# G5: L502 -> L503-L503
def path_of(row):
    """The row's launch path: split, sql, heavy or plain."""
    return "split" if row.split else "sql" if row.sql else "heavy" if row.heavy else "plain"

# G5: L507 -> L508-L511
def result_entry(row, outer, line, record, head):
    """The row's results.json entry from its outer exit `outer` and its record `line` (None when it never ran)."""
    summary = last_line(log_path(record, row.id, "log"))
    return {"id": row.id, "command": row.command, "cwd": row.cwd or ".", "head": head, "path": path_of(row),
            "exit": None if line is None else line.get("exit"), "summary": summary, "outerExit": outer,
            "outerLine": last_line(log_path(record, row.id, "err")), "result": result_for(row, outer, line, summary)}

# G5: L515 -> L516-L531 L95-L95
def finish_row(row, handle, record, head, checkout):
    """None while the row's process runs, RETRY_ROW when its lease was refused, else its results.json entry."""
    if handle is None:
        outcome = result_entry(row, None, None, record, head)
        outcome.update(summary="", outerLine="row-runner: checkout moved before launch")
        return outcome
    argv, cwd, process = handle
    outer = process.poll()
    if outer is None:
        return None
    line = record_line(record, row.id)
    if not at_head(checkout, head):
        outcome = result_entry(row, outer, line, record, head)
        outcome.update(result="BLOCKED", outerLine="row-runner: could not verify the checkout at " + head)
        return outcome
    if lease_refused(row, outer, line):
        return RETRY_ROW
    return result_entry(row, outer, line, record, head)

# G5: L535 -> L536-L536
def log_started(record, row):
    """Whether the row's log exists: row-timing opened it, so a SQL row is past its heavy admission and its lease."""
    return os.path.exists(log_path(record, row.id, "log"))

# G5: L540-L541 -> L542-L546 L604-L629
def write_evidence(record, rows, outcomes, begin, end, wall):
    """results.json, one entry per row in matrix order, and run.json, the run's start, end and wall seconds, in the
    record's folder."""
    folder = os.path.dirname(record)
    with open(os.path.join(folder, "results.json"), "w", encoding="utf-8") as f:
        json.dump([outcomes[row.id] for row in rows], f, indent=1)
    with open(os.path.join(folder, "run.json"), "w", encoding="utf-8") as f:
        json.dump({"start": begin.isoformat(), "end": end.isoformat(), "wallSeconds": wall}, f)

# G5: L550 -> L551-L554
def report(rows, outcomes, begin, end, wall):
    """Prints each row's result and the run wall line; 0 when every row passed, else 1."""
    for row in rows:
        print("%s: %s" % (row.id, outcomes[row.id]["result"]))
    print("run wall: %d s (%s to %s)" % (wall, begin.isoformat(), end.isoformat()))
    return 0 if all(outcomes[row.id]["result"] == "PASS" for row in rows) else 1

# G5: L558 -> L559-L567
def pull_request_number(checkout, head):
    """The number of the checkout branch's PR if it is still at head."""
    try:
        output = subprocess.check_output(["gh", "pr", "view", "--json", "number,headRefOid"], cwd=checkout,
                                         stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        pr = json.loads(output)
        if pr["headRefOid"] == head and type(pr["number"]) is int and pr["number"] > 0:
            return str(pr["number"])
    except (OSError, subprocess.CalledProcessError, KeyError, TypeError, ValueError):
        return None
    return None

# G5: L571 -> L572-L577
def bind_pull_request(rows, checkout, head):
    """Bind rows containing the QA matrix's PR placeholder to the current PR at the tested commit."""
    matrix = kit_script("qa-matrix.py")
    required = [row for row in rows if any(matrix["PLACEHOLDER"] in arg for arg in row.command)]
    number = pull_request_number(checkout, head) if required else None
    for row in required:
        row.command = matrix["row_command"]({"command": row.command}, number)
    return required, number

# G5: L581 -> L582-L588
def check_pull_request(required, number, outcomes, checkout, head, record):
    """Mark PR-dependent evidence BLOCKED when the PR was absent, moved, or could not be verified."""
    if not required or (number and pull_request_number(checkout, head) == number):
        return
    for row in required:
        if row.id not in outcomes:
            outcomes[row.id] = result_entry(row, None, None, record, head)
            outcomes[row.id]["summary"] = ""
        outcomes[row.id].update(result="BLOCKED", outerLine="row-runner: could not verify the PR at " + head)

# G5: L592 -> L593-L598
def at_head(checkout, head, git="git", environ=None):
    """Whether the checkout and its tracked source still match the recorded commit."""
    try:
        return head_of(checkout, git, environ) == head and subprocess.run(
            [git, "-C", checkout, "diff", "--quiet", "--no-ext-diff", head, "--"], env=environ,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
    except (Refusal, OSError):
        return False

# G5: L602-L603 -> L604-L629
def run(record, serial, environ=None, whole=False):
    """The exit code of one run of every matrix row of the checkout this process runs in; a Refusal before any row
    runs for a project, matrix, record or head that can't be used."""
    environ = os.environ if environ is None else environ
    checkout = os.path.realpath(os.getcwd())
    project = read_project(checkout)
    rows = read_rows(project)
    record = record_file(record)
    head = head_of(checkout)
    timing = kit_script("row-timing.py")
    if whole:
        unsplit(project, rows, record, checkout)
    required, number = bind_pull_request(rows, checkout, head)
    runnable = [row for row in rows if number or row not in required]
    for row in runnable:
        row.environment["PROCESS_MATRIX_HEAD"] = head
    cap = heavy_cap(project, environ)
    reviewer = dict((project.get("codex") or {}).get("environment") or {})
    begin, began = timing["current_time"](), time.monotonic()
    outcomes = run_rows(runnable, cap, serial, lambda row, offset: start_row(row, offset, checkout, record, reviewer),
                        lambda row, handle: finish_row(row, handle, record, head, checkout),
                        lambda row, handle: log_started(record, row))
    check_pull_request(required, number, outcomes, checkout, head, record)
    if not at_head(checkout, head):
        for result in outcomes.values():
            result.update(result="BLOCKED", outerLine="row-runner: could not verify the checkout at " + head)
    end, wall = timing["current_time"](), round(time.monotonic() - began)
    write_evidence(record, rows, outcomes, begin, end, wall)
    return report(rows, outcomes, begin, end, wall)

# G5: L633-L634 -> L635-L641 L75-L75 L604-L629
def run_arguments(args):
    """(record, serial, whole) from the words after `run`: [--serial] [--whole] --record <file>; a Refusal (USAGE)
    otherwise."""
    rest, serial = args, False
    if rest[:1] == ["--serial"]:
        rest, serial = rest[1:], True
    rest, whole = (rest[1:], True) if rest[:1] == ["--whole"] else (rest, False)
    if len(rest) != 2 or rest[0] != "--record":
        raise Refusal(USAGE)
    return rest[1], serial, whole

# G5: L645 -> L646-L655 L604-L629
def main(args):
    """The exit code of `run` or `on-fixture`; 2, with the Refusal's one line on stderr, for a refusal."""
    try:
        if args[:1] == ["on-fixture"]:
            return on_fixture(args[1:])
        if args[:1] != ["run"]:
            raise Refusal(USAGE)
        record, serial, whole = run_arguments(args[1:])
        return run(record, serial, whole=whole)
    except Refusal as refusal:
        print(refusal, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
