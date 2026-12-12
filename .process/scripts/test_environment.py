"""Set the environment for the train, the daily-merge or the review mode and start one command in it. Usage, through test-environment:
test-environment <train|daily-merge|review> [--task <label>] <command>...

The command leases one SQL pool (the lease sql-lease.py makes: its functions are loaded and called here, never its
main or run_leased, so there is one allocator and one policy), deploys the pool's SQL containers by sql-lease.py's
ensure_pool, never a copy, when sqlPools names a server, chooses the local port offset from the pool's band of
candidates, the first whose every port of the profile is free, writes one metadata file per kind, prints the variables it
sets in a fixed block on stdout and runs the command with them in its own process group. Nothing a caller exports or
prefixes is read: the variables of testEnvironment.variables are set to this run's values over any inherited ones, and
those of testEnvironment.removedVariables are dropped. The project names every variable, port and band in the
testEnvironment section of its project.json (docs/project-contract.md); with none the run sets only the pool's own
variable (sqlPools.variable) and checks no port.

The mode is exactly train, daily-merge or review. Review uses the fixed sqlPools.reserved.<review pool> pair (the review
pool is testEnvironment.review.pool, default codex) and takes its metadata from the project's hook review_metadata. It
claims one configured review.portOffsets value through cleanup. It exits 40 for missing offsets, 41 at the review cap
(the number of review.portOffsets) and 14 for a busy port profile.
The lease label is "<mode>-<task>" (the mode alone without --task); the task matches sql-lease.py's LABEL, and the
label does too (at most 64 characters). The pool at place k (from 1) in sqlPools.pools owns the testEnvironment.offsets.candidates
(default 20) candidate offsets poolStep*k + candidateStep*j (defaults 1000 and 50), j from 0, tried in ascending j; the
first whose whole profile binds is the offset, so a listener on one candidate moves the run to the next instead of
failing it. The profile is the testEnvironment.ports ports, each plus the candidate, each bound on 127.0.0.1 only, while
the lease is held. With none free, exit 14 with one line naming the pool, the candidates tried and the busy port and
variable of the last. A project keeps two candidates' profiles from sharing a port by choosing a candidateStep that no
difference between two base ports is a multiple of; a pool is held by one run, so concurrent runs never try the same
offset. Before the lease is taken the command is looked up for presence only: a name with a "/" must exist at that path,
any other name must exist in a folder of PATH; the execute bit is not read, so a file that isn't executable or a folder
is found (29, not 15).

Round variables come from the project's own fixture adapter, the file project.json's matrixFixture.projectScript names
when the project declares one. Once the run folder and metadata are ready, the command creates a private clone of the
pinned commit, then invokes the configured adapter for the round. The provision command receives the clone, output path
and child environment. The supervisor validates the private environment file with the matrix reader (qa-matrix.py) and
adds those settings to the child. The status block prints each returned name as NAME=<set>. The child also receives
the variable matrixFixture.runDirectoryVariable names (default PROCESS_FIXTURE_RUN_DIRECTORY) set to <run>. The SQL row runs in
the clone alongside the copied settings (row-runner.py on-fixture). Cleanup drops the fixture before releasing the lease.
The matrix route runs qa-matrix as the command's child: test-environment <mode> --task <n> bash <kit>/scripts/qa-matrix.sh <args>;
qa-matrix then provisions its own fixture for its rows, reading the metadata paths from the command's environment.

Project hooks: testEnvironment.hooks names a Python file inside the checkout (loaded once by path, never copied) that may define
selection(mode, command) -> None or {"environment": {name: value}, "register": f(record) or None, "cancelled": f(record) or None,
"record": <record>} (a command the project controls, whose variables are set for it and whose cancellation record is registered
before the lease and polled at every checkpoint), review_metadata(kind) -> the {"container", "port", "memory_bytes"} object of the
review pair's server of that kind, and review_cleanup(run) -> None or one line naming why the review run's own resources (those
the command made under <run>/setup-state and <run>/review-ownership) could not be removed and confirmed absent. A project without
the hook has no such step.

stdout, once the lease, the ports and the run folder are in hand and before the command starts: "test-environment:
<mode> ready", one NAME=value line per variable in order, "test-environment: end". A failure before that prints nothing
on stdout and one stderr line, "test-environment: <cause>"; a reclaim of a stale holder is reported first, on stderr, with
sql-lease's own line. The run folder (mode 0700, <temporary folder, its real path>/test-environment-<uid>/<pool>) holds the lock folder
the command may use, the scratch clone and the two metadata files the deploy writes; it is removed (the clone with it), and the
pool's lease record emptied, however the run ends (after exit 32 only <run>/fixture stays).

Exit codes (stable, one per cause, each with its own stderr message, never two causes on one code; see EXIT; 10 and 12
are retired and never reused):
  0 the command exited 0               11 invalid mode (names train, daily-merge and review)   13 every pool is held (names each holder)
  14 every candidate offset of the pool's band has a port in use              15 the command could not be found
  16 the command exited nonzero (the message names its code, and the signal when the code is 128 plus one)
  17 this process received SIGINT, SIGTERM or SIGHUP, at any point after the arguments were read (the command's group is
     killed and the lease released first; one during a failed deploy's cleanup lets the cleanup finish, then ends it)
  18 no command given                  19 bad, missing or too long --task label        20 the command starts with "-"
  21 project.json unusable             22 settings file unusable (sql-lease's messages kept)
  23 more than 5 pools to lease        24 no SQL pools configured                       25 nothing to lease (poolCount 0, or only the reviewer's pool)
  26 lease folder unusable             27 lease record can't be written                 28 run folder unusable
  29 the command was found (even a file that isn't executable, or a folder) but could not be started   30 no mode given   40 review: sqlPools.reserved or sqlPools.reserved.<review pool> is missing (one line naming it; nothing leased, deployed, made or started)
  31 the round fixture could not be provisioned (one line naming the cause: a metadata file of the two the command set
     that is not a regular file, with no adapter call and no drop, or the adapter's own refusal, with its drop; the lease
     released, the run folder removed, nothing on stdout)
  32 the round fixture's cleanup failed (named, with "recovery records kept at <run>/fixture" when the adapter left that
     folder: it alone stays, mode 0700, and the next run of the pool replaces it; the lease is still released)
  33 the scratch copy can't be made: "the scratch copy can't be made: <git's one-line cause>", nothing on stdout, the
     lease released, the run folder removed (the adapter is not called, so no drop is owed)
  34 docker is unavailable (can't be run, not running or not answering, also while a container is looked for, created, started, removed, awaited or inspected for its metadata): the line names the pool's containers and the cause
  35 a container can't be created or started while docker answers (a stopped one that can't start is removed and created again once first)
  36 a container this run created, or created again, did not answer SQL within sqlPools.server.readySeconds: the line
     names it and the seconds (one this run did not create that fails its wait is removed and created again once first)
  37 a container has a pool container's name but isn't the pool's (never touched), or is no longer the pool's when its
     metadata is written
  38 a metadata file can't be written
  39 after a failed deploy the cleanup left a container this run made (a removal failed, docker stopped answering, or a
     foreign container holds the name): one line names each and the cause of the failure; it outranks 17 and 34 to 38
Each of 34 to 37 is told apart by the type of sql-lease.py's failure, never by its message; each prints nothing on
stdout, releases the lease and removes the pool containers this run made or started that did not answer SQL (see
docs/project-contract.md, SQL containers). The deploy runs when sqlPools names a server; without one the command calls no
docker and writes no metadata file.
A signal is seen by a checkpoint or, once the run folder is made, raised where it arrives: there is no window in which it
is only queued, so one sent just before the command starts ends the run at once, with no command and no lease.
"""
import contextlib
import fcntl
import functools
import importlib.util
import json
import os
import re
import runpy
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
HERE = os.path.dirname(os.path.realpath(__file__))
KIT = os.path.dirname(HERE)
MODES = ("train", "daily-merge", "review")
USAGE = "usage: test-environment <train|daily-merge|review> [--task <label>] <command>..."
EXIT = {"ok": 0, "mode": 11, "held": 13, "port": 14, "not found": 15, "failed": 16, "signal": 17, "no command": 18,
        "task": 19, "flag": 20, "project": 21, "settings": 22, "cap": 23, "no pools": 24, "none leasable": 25,
        "lease folder": 26, "record": 27, "run folder": 28, "start": 29, "no mode": 30, "fixture": 31,
        "cleanup": 32, "scratch": 33, "docker": 34, "container": 35, "not ready": 36,
        "not the pool's": 37, "metadata": 38, "cleanup left": 39, "reserved": 40, "review cap": 41}  # 10 and 12 are retired
SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
FIXTURE_RUN = "PROCESS_FIXTURE_RUN_DIRECTORY"  # the default of matrixFixture.runDirectoryVariable, read by row-runner.py on_fixture
SECTION = "testEnvironment"
VARIABLE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
TEMPLATE = re.compile(r"\{(?:pool|offset|run|offset\+[0-9]{1,5})\}")
CLAIM_ROOT_DEFAULT = None  # testEnvironment.review.claimRoot, else the system temporary folder
# The one address each port is bound on: loopback only, never an all-interface address.
ADDRESSES = ((socket.AF_INET, "127.0.0.1"),)
RECLAIMED = "sql-lease: reclaimed %s from a stale holder that is gone"  # sql-lease.py:600, word for word
def load_lease():
    """The module of the shared kit's sql-lease.py: the one allocator and policy, never a project copy."""
    spec = importlib.util.spec_from_file_location("sql_lease", os.path.join(HERE, "sql-lease.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
sql_lease = load_lease()


class Stop(Exception):
    """The run ends with exit code `code` and one stderr line, `message`."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


def say(line):
    print(line, file=sys.stderr, flush=True)


class Config:
    """The testEnvironment section of project.json, read and checked once: every key optional, each default neutral."""

    def __init__(self, project):
        found = project.get(SECTION)
        found = {} if found is None else found
        self.root = os.path.dirname(os.path.dirname(sql_lease.project_path()))
        bad = lambda key, what: Stop(EXIT["project"], "project.json %s: %s.%s must be %s" % (sql_lease.project_path(), SECTION, key, what))
        if not isinstance(found, dict):
            raise Stop(EXIT["project"], "project.json %s: %s must be an object" % (sql_lease.project_path(), SECTION))
        names = found.get("metadataVariables", {})
        if not isinstance(names, dict) or not all(isinstance(kind, str) and isinstance(name, str) and VARIABLE_NAME.fullmatch(name)
                                                    for kind, name in names.items()):
            raise bad("metadataVariables", "an object of server kind to variable name")
        self.metadata = tuple(names.items())
        entries = found.get("variables", [])
        if not isinstance(entries, list) or not all(
                isinstance(each, dict) and set(each) == {"name", "value"} and isinstance(each["name"], str)
                and VARIABLE_NAME.fullmatch(each["name"]) and isinstance(each["value"], str)
                and all(TEMPLATE.fullmatch(part) for part in re.findall(r"\{[^}]*\}", each["value"])) for each in entries):
            raise bad("variables", "a list of {name, value} with value text using only {pool}, {offset}, {offset+<n>} and {run}")
        self.variables = tuple((each["name"], each["value"]) for each in entries)
        removed = found.get("removedVariables", [])
        if not isinstance(removed, list) or not all(isinstance(name, str) and VARIABLE_NAME.fullmatch(name) for name in removed):
            raise bad("removedVariables", "a list of variable names")
        self.removed = tuple(removed)
        ports = found.get("ports", [])
        if not isinstance(ports, list) or not all(
                isinstance(each, dict) and set(each) == {"base", "variable"} and type(each["base"]) is int
                and 1 <= each["base"] <= 65535 and isinstance(each["variable"], str) for each in ports):
            raise bad("ports", "a list of {base, variable} with base a port number")
        self.ports = tuple((each["base"], each["variable"]) for each in ports)
        offsets = found.get("offsets", {})
        keys = ("poolStep", "candidateStep", "candidates")
        if (not isinstance(offsets, dict) or set(offsets) - set(keys)
                or not all(type(value) is int and value >= 1 for value in offsets.values())):
            raise bad("offsets", "an object of poolStep, candidateStep and candidates, each a positive integer")
        self.pool_step, self.candidate_step, self.candidates = (offsets.get("poolStep", 1000), offsets.get("candidateStep", 50),
                                                                 offsets.get("candidates", 20))
        echo = found.get("adapterEcho")
        try:
            self.echo = None if echo is None else re.compile(echo)
        except (re.error, TypeError):
            raise bad("adapterEcho", "a regular expression")
        review = found.get("review", {})
        if (not isinstance(review, dict) or set(review) - {"pool", "ownershipVariable", "offsetRange", "claimRoot"}):
            raise bad("review", "an object of pool, ownershipVariable, offsetRange and claimRoot")
        self.review_pool = review.get("pool", "codex")
        self.ownership = review.get("ownershipVariable")
        span = review.get("offsetRange", [10500, 11050])
        if (not isinstance(self.review_pool, str) or not self.review_pool
                or (self.ownership is not None and not (isinstance(self.ownership, str) and VARIABLE_NAME.fullmatch(self.ownership)))
                or not isinstance(span, list) or len(span) != 2 or not all(type(n) is int for n in span)):
            raise bad("review", "valid: pool text, ownershipVariable a variable name, offsetRange two integers")
        self.span = tuple(span)
        claim = review.get("claimRoot", tempfile.gettempdir())
        if not isinstance(claim, str) or not os.path.isabs(claim):
            raise bad("review.claimRoot", "an absolute path")
        self.claim_root = os.path.realpath(claim)
        hooks = found.get("hooks")
        if hooks is not None and not (isinstance(hooks, str) and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_./-]*\.py", hooks)
                                      and ".." not in hooks.split("/")):
            raise bad("hooks", "a Python file path inside the repository")
        self.hook_file = hooks
        self.hook_names = None

    def hooks(self):
        """The names of the hooks file (an ordinary file with no link in its path), run once; {} when none is named."""
        if self.hook_names is None:
            self.hook_names = {}
            if self.hook_file:
                path = os.path.join(self.root, self.hook_file)
                try:
                    if os.path.realpath(path) != os.path.join(os.path.realpath(self.root), *self.hook_file.split("/")) \
                            or not stat.S_ISREG(os.lstat(path).st_mode):
                        raise OSError(0, "not an ordinary file with no link in its path")
                    self.hook_names = runpy.run_path(path)
                except (OSError, ImportError, SyntaxError) as error:
                    raise Stop(EXIT["project"], "project.json %s: %s.hooks %s can't be used: %s" % (
                        sql_lease.project_path(), SECTION, self.hook_file, getattr(error, "strerror", None) or type(error).__name__))
        return self.hook_names


CONFIG = None


def config():
    """The Config of this run's project.json (read at the first call; project.json unusable is 21)."""
    global CONFIG
    if CONFIG is None:
        try:
            project = sql_lease.read_json(sql_lease.project_path(), "project.json")
        except sql_lease.Failure as error:
            raise Stop(EXIT["project"], str(error))
        CONFIG = Config(project)
    return CONFIG


def parse(args):
    """(mode, label, command) of `args`; a Stop for no mode (30), a bad mode (11), a bad --task label (19), no command
    (18) or a command starting with `-` (20). The mode is checked first."""
    if not args:
        raise Stop(EXIT["no mode"], "no mode given: the valid modes are train, daily-merge and review")
    mode, rest = args[0], args[1:]
    if mode not in MODES:
        raise Stop(EXIT["mode"], "invalid mode %r: the valid modes are train, daily-merge and review" % mode)
    label = mode
    bad_task = Stop(EXIT["task"], "the --task label is missing, is not a valid label or is too long; " + USAGE)
    if rest[:1] == ["--task"]:
        if len(rest) < 2 or not sql_lease.LABEL.fullmatch(rest[1]):
            raise bad_task
        label = "%s-%s" % (mode, rest[1])
        rest = rest[2:]
    if not sql_lease.LABEL.fullmatch(label):
        raise bad_task
    if not rest:
        raise Stop(EXIT["no command"], "no command given; " + USAGE)
    if rest[0].startswith("-"):
        raise Stop(EXIT["flag"], "the command %r starts with '-'; %s" % (rest[0], USAGE))
    return mode, label, rest


def bind_once(family, address, port):
    """Binds `port` on `address` and lets it go; an OSError when it can't."""
    probe = socket.socket(family, socket.SOCK_STREAM)
    try:
        probe.bind((address, port))
    finally:
        probe.close()


def busy_port(offset):
    """(port, variable) of the first port of testEnvironment.ports plus `offset` that any ADDRESSES address can't bind, else None."""
    for base, variable in config().ports:
        for family, address in ADDRESSES:
            try:
                bind_once(family, address, base + offset)
            except OSError:
                return base + offset, variable
    return None


def choose_offset(pool, first, count):
    """The first offset of `pool`'s `count` candidates, `first` plus candidateStep times 0 to count - 1, whose whole
    profile binds, tried in ascending order. A Stop (14) naming the pool, the candidates tried and the busy port of the last one when none does."""
    busy = None
    for j in range(count):
        offset = first + config().candidate_step * j
        busy = busy_port(offset)
        if busy is None:
            return offset
    raise Stop(EXIT["port"], "%s has no free offset in %d candidates; at the last, %d, port %d is in use (%s)"
               % (pool, count, offset, busy[0], busy[1]))


@contextlib.contextmanager
def review_offset():
    """Keep the exclusive port claim until the command and its cleanup finish."""
    settings = config()
    project = sql_lease.read_json(sql_lease.project_path(), "project.json")
    offsets = project.get("review", {}).get("portOffsets")
    low, high = settings.span
    if (not isinstance(offsets, list) or len(offsets) != 3
            or any(type(n) is not int or not low <= n <= high for n in offsets)
            or len({base + n for base, _ in settings.ports for n in offsets}) != len(offsets) * len(settings.ports)):
        raise Stop(EXIT["reserved"], "review.portOffsets must specify three disjoint offsets in the reviewer range")
    path = os.path.join(settings.claim_root, "review-port-claims-%d" % os.getuid())
    try:
        folder = sql_lease.open_folder(path)
        try:
            busy = None
            for offset in offsets:
                claim, _ = sql_lease.try_pool(folder, str(offset), path)
                if claim is None:
                    continue
                with claim:
                    unavailable = busy_port(offset)
                    if unavailable is None:
                        yield offset, claim
                        return
                    busy = unavailable
            if busy is not None:
                raise Stop(EXIT["port"], "no reviewer offset available; port %d is in use (%s)" % busy)
            raise Stop(EXIT["review cap"], "review cap of %d reached" % len(offsets))
        finally:
            os.close(folder)
    except sql_lease.Failure as error:
        raise Stop(EXIT["lease folder"], str(error)) from error


def make_run_folder(pool):
    """The run folder of pool `pool` (see the docstring), made empty beside its lock folder; whatever a killed run or the
    user left at its path (a folder, a file or a link, dangling or not) is replaced, never followed, because the pool,
    held by this run alone, is its only user. A Stop (28) when it can't be made."""
    parent = os.path.join(os.path.realpath(tempfile.gettempdir()), "test-environment-%d" % os.getuid())  # no link in the path
    run = os.path.join(parent, pool)
    try:
        try:
            os.mkdir(parent, 0o700)
        except FileExistsError:
            pass  # the parent already exists; the lstat check below validates it
        found = os.lstat(parent)
        if not stat.S_ISDIR(found.st_mode) or found.st_uid != os.getuid() or found.st_mode & 0o077:
            raise Stop(EXIT["run folder"], "%s is not a private folder of this user" % parent)
        try:
            left = os.lstat(run)
        except FileNotFoundError:
            left = None
        if left and stat.S_ISDIR(left.st_mode):
            shutil.rmtree(run)
        elif left:
            os.unlink(run)  # a file or a link: removed itself, never followed
        os.mkdir(run, 0o700)
        os.mkdir(os.path.join(run, "lock"), 0o700)
    except OSError as error:
        raise Stop(EXIT["run folder"], "%s can't be made: %s" % (run, error.strerror))
    return run


def remove_run_folder(run, keep=None):
    """Removes the run folder, or, when `keep` names an entry directly under it, everything but that entry."""
    try:
        if keep is None:
            shutil.rmtree(run)
        else:
            for name in os.listdir(run):
                path = os.path.join(run, name)
                if name == keep:
                    continue
                if os.path.isdir(path) and not os.path.islink(path):
                    shutil.rmtree(path)
                else:
                    os.unlink(path)
    except OSError as error:
        say("test-environment: %s can't be removed: %s" % (run, error.strerror))


def expand(text, pool, offset, run):
    """`text` with {pool}, {offset}, {offset+<n>} and {run} replaced."""
    def one(match):
        word = match.group(0)[1:-1]
        if word == "pool":
            return pool
        if word == "run":
            return run
        return str(offset + (int(word[len("offset+"):]) if "+" in word else 0))
    return TEMPLATE.sub(one, text)


def values(variable, pool, offset, run):
    """[(name, value)] for the command, in output order: the pool's variable, then testEnvironment.variables."""
    return [(variable, pool)] + [(name, expand(value, pool, offset, run)) for name, value in config().variables]


def signal_name(number):
    try:
        return signal.Signals(number).name
    except ValueError:
        return "signal %d" % number


def exit_message(code):
    """The cause line for a command that exited with `code`."""
    message = "the command exited with code %d" % code
    if code > 128 and code - 128 in signal.valid_signals():
        message += " (128 + signal %d, %s)" % (code - 128, signal_name(code - 128))
    return message


def configure(environ, mode):
    """(sqlPools, machine settings, review's reserved pool or None) as sql-lease's loaders read them, each cause its own Stop: for review the reserved key first (40, reserved_pool), then
    project.json unusable (21), settings unusable (22), no pools configured (24), and, for train and daily-merge only, more than sql-lease's cap of pools to lease (23) or none to lease (25). sql_lease.load is not used, because it joins several of these causes."""
    reserved = reserved_pool() if mode == "review" else None
    try:
        pools = sql_lease.load_pools()
    except sql_lease.Failure as error:
        raise Stop(EXIT["project"], str(error))
    try:
        settings = sql_lease.load_settings(environ, pools)
    except sql_lease.Failure as error:
        raise Stop(EXIT["settings"], str(error))
    if not pools:
        raise Stop(EXIT["no pools"], "no SQL pools are configured")
    names = [] if reserved else sql_lease.leasable(pools, settings)
    if len(names) > sql_lease.MAX_TASK_POOLS:
        raise Stop(EXIT["cap"], "more than %d task pools can be leased (%d): lower poolCount or list fewer pools"
                   % (sql_lease.MAX_TASK_POOLS, len(names)))
    if not names and not reserved:
        raise Stop(EXIT["none leasable"], "no pool can be leased: poolCount and reviewerPool leave none")
    return pools, settings, reserved


def lease(pools, settings, environ, label):
    """(pool, its held lease files, its stale holder or None) for `label`; a Stop for a lease folder that can't be used
    (26) or every pool held (13). Nothing is held when it raises."""
    plan = (sql_lease.leasable(pools, settings), pools["pools"])
    try:
        paths, admission_path = sql_lease.lease_paths(pools, settings, environ)
        folders = sql_lease.open_folders(paths)
        try:
            with sql_lease.open_admission(admission_path) as admission:
                return sql_lease.acquire(folders, admission, plan, 0, say, lambda: sql_lease.current(environ))
        finally:
            sql_lease.close_folders(folders)
    except sql_lease.Failure as error:
        raise Stop(EXIT["lease folder"], str(error))
    except sql_lease.Refused as error:
        text = str(error)
        raise Stop(EXIT["held"], text[len("sql-lease: "):] if text.startswith("sql-lease: ") else text)


def container_names(pools, pool):
    """The names of pool `pool`'s containers, one per kind of sqlPools.kinds."""
    return [sql_lease.container_name(pools, pool, kind) for kind in pools["kinds"]]


def deploy_stop(error, pools, pool):
    """The Stop (34 to 37) for the sql_lease failure `error` by its type, never its message, or None for a Failure of
    no deploy cause."""
    if isinstance(error, sql_lease.DockerUnavailable):
        return Stop(EXIT["docker"], "docker is unavailable for %s: %s" % (" and ".join(container_names(pools, pool)), error))
    for kind, cause in ((sql_lease.ContainerFailed, "container"), (sql_lease.NotReady, "not ready"),
                        (sql_lease.NotPools, "not the pool's")):
        if isinstance(error, kind):
            return Stop(EXIT[cause], str(error))
    return None


def deploy(pools, pool, environ, defer, checkpoint):
    """Deploys pool `pool`'s containers by sql_lease.ensure_pool (a stopped one that can't start, or one this run didn't
    create that doesn't answer in time, is removed and made again once), when sqlPools names a server; otherwise nothing,
    and no docker call. On any failure, a signal's Stop included, it first calls `defer` (a signal from then on is only
    kept, never raised), then removes each container this run asked docker to make or start, unless it answered SQL
    (sql_lease.remove_unanswered, which touches only a container that is the pool's), so the cleanup always runs to its
    end. A container this run made that is still there after the cleanup (a removal that failed, a docker that stopped
    answering, a name a foreign container took) ends the run with 39, naming each and the cause of the failure: 39
    outranks 17 and every cause's own code, and with nothing left 17 outranks the cause's code (`checkpoint` ends the
    run with 17 if a signal came meanwhile), else the run ends with the Stop (34 to 37) of the cause. A container that
    fails its wait is on that list because the run created, recreated or started it. A container the run never changed
    stays as it was. A signal whose handler raises its Stop after the failure and before `defer` has cleared the arming
    (a handler raises once) is caught: the cleanup runs, once, then the Stop (17, or 39 when something is left) ends the
    run, so no point after the failure can skip the cleanup."""
    changed, answered, cleaned, left = [], [], [], []

    def clean_up():
        left.extend(sql_lease.remove_unanswered(pools, pool, environ, [name for name in changed if name not in answered]))
        cleaned.append(True)

    def left_behind(why):
        return Stop(EXIT["cleanup left"], "%s left behind (a removal failed, docker stopped answering or the name is not "
                    "the pool's) after the run failed: %s" % (" and ".join(left), why))

    try:
        try:
            sql_lease.ensure_pool(pools, pool, environ, changed, answered, True)
        except BaseException as error:
            defer()
            clean_up()
            stop = deploy_stop(error, pools, pool) if isinstance(error, sql_lease.Failure) else None
            if left:
                raise left_behind(stop.message if stop else error.message if isinstance(error, Stop) else repr(error))
            checkpoint()
            if stop:
                raise stop
            raise
    except Stop as stop:
        if not cleaned:
            clean_up()
            if left:
                raise left_behind(stop.message)
        raise


def write_metadata(pools, pool, environ, found):
    """Writes the metadata files, the paths `found` ((name, value) pairs of values()) gives to
    each testEnvironment.metadataVariables variable, when sqlPools names a server; otherwise nothing.
    Each holds {"container", "port", "memory_bytes"} read from docker inspect (never a password), written by
    write_private: mode 0600, made new, never through a link.
    A Stop: 37 for a container that is no longer the pool's, 34 for a docker that can't be run, 38 for a file that can't
    be written.
    Review never comes here: its pair is the reviewer's fixed one, so reserved_metadata writes its files from the
    project's review_metadata hook with no docker call, by the same write_private, so the two writers share one file
    rule."""
    server = pools.get("server")
    if not server:
        return
    paths = dict(found)
    for kind, variable in config().metadata:
        name = sql_lease.container_name(pools, pool, kind)
        try:
            live = sql_lease.inspected(name, environ)
        except sql_lease.DockerUnavailable as error:
            raise Stop(EXIT["docker"], "docker is unavailable for %s: %s" % (name, error))
        if live is None or not sql_lease.is_pools(live, server, pool, kind):
            raise Stop(EXIT["not the pool's"], "%s is no longer pool %s's %s server" % (name, pool, kind))
        binding = live["ports"][sql_lease.SQL_PORT][0]
        text = json.dumps({"container": name, "port": int(binding["HostPort"]), "memory_bytes": live["memory"]})
        write_private(paths[variable], text)


def present(command, path):
    """Whether `command` exists: for a name with a "/", something is at that path; otherwise something of that name is in
    a folder of `path` (os.defpath when None). Only absence is "not found": the execute bit and the kind of file are not
    read, so a file that isn't executable or a folder is found, and fails later, at the start (29)."""
    if os.sep in command:
        return os.path.lexists(command)
    folders = (os.defpath if path is None else path).split(os.pathsep)
    return any(os.path.lexists(os.path.join(folder or os.curdir, command)) for folder in folders)


def fixture_script():
    """The adapter project.json's matrixFixture.projectScript names (the file qa-matrix runs), or None when the project
    declares no matrixFixture; a Stop (21) when the declaration or the file can't be used. The rule is qa-matrix's
    fixture_path: a Python file directly under scripts.projectFolder (default tools) or project/."""
    project = sql_lease.read_json(sql_lease.project_path(), "project.json")
    found = project.get("matrixFixture")
    if found is None:
        return None
    matrix = load_matrix()
    try:
        matrix.set_project_folder(project)
        script = found.get("projectScript") if isinstance(found, dict) else None
        path = matrix.fixture_path(config().root, script)
    except matrix.Failure as error:
        raise Stop(EXIT["project"], "project.json %s: matrixFixture.projectScript must name a Python file under the project's "
                   "scripts folder or project/ (%s)" % (sql_lease.project_path(), error))
    if not os.path.isfile(path):
        raise Stop(EXIT["project"], "project.json %s: matrixFixture.projectScript can't be read: %s"
                   % (sql_lease.project_path(), path))
    return path


def load_matrix():
    """The module of qa-matrix.py, in the kit's scripts folder, loaded by path so its fixture_environment is the one
    qa-matrix reads the adapter's result with; never copied."""
    spec = importlib.util.spec_from_file_location("qa_matrix", os.path.join(HERE, "qa-matrix.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

def stop_adapter(process):
    """Allow a live adapter to terminate its preparation group before reaping the adapter and its own group."""
    if process.poll() is None:
        with contextlib.suppress(ProcessLookupError, PermissionError, subprocess.TimeoutExpired):
            os.killpg(process.pid, signal.SIGTERM)
            process.wait(timeout=5)
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, signal.SIGKILL)
    process.wait()


def run_adapter(script, action, run, child, keep=()):
    """(exit code, the last nonempty line of stdout) of `script` run as its CLI, `<script> <action> --repo <run>/clone
    --output <run>/fixture` (the scratch copy make_clone made, never the checkout), with the child's environment (so it reads the two metadata paths), in a group of its own that is
    killed however it ends."""
    command = [sys.executable, "-I", "-B", script, action, "--repo", os.path.join(run, "clone"), "--output",
               os.path.join(run, "fixture")]
    process = None
    mask = signal.pthread_sigmask(signal.SIG_BLOCK, SIGNALS)
    try:
        try:
            process = subprocess.Popen(command, env=child, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                       stderr=subprocess.DEVNULL, text=True, errors="replace", start_new_session=True,
                                       pass_fds=keep,
                                       preexec_fn=lambda: signal.pthread_sigmask(signal.SIG_SETMASK, mask))
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, mask)
        out, _ = process.communicate()
    finally:
        if process is not None:
            stop_adapter(process)
    lines = [line.strip() for line in out.splitlines() if line.strip()]
    if action == "drop":
        for line in lines:
            if config().echo is not None and config().echo.fullmatch(line):
                print("test-environment: " + line, flush=True)
    return process.returncode, lines[-1] if lines else ""


def git_step(arguments, environ):
    """The stdout of git run on `arguments`; a Stop (33) with the one-line cause of its failure (the last nonempty line of
    its stderr without the leading "fatal: " or "error: ", or "git exited <code>" when it gave none)."""
    try:
        done = subprocess.run(["git"] + arguments, env=environ, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True, errors="replace")
    except OSError as error:
        raise Stop(EXIT["scratch"], "the scratch copy can't be made: git can't be run: %s" % error.strerror)
    if done.returncode:
        lines = [line.strip() for line in done.stderr.splitlines() if line.strip()]
        raise Stop(EXIT["scratch"], "the scratch copy can't be made: " + reason(
            lines[-1] if lines else "", ("fatal: ", "error: "), "git exited %d and gave no cause text" % done.returncode))
    return done.stdout.strip()


def make_clone(run, environ):
    """Makes <run>/clone (mode 0700), a clone of the checkout detached at the commit its HEAD names, which is where the
    adapter runs, as .process/scripts/qa-matrix.py:258-261 makes its own; a Stop (33) naming git's cause when it can't be."""
    clone = os.path.join(run, "clone")
    try:
        os.mkdir(clone, 0o700)
    except OSError as error:
        raise Stop(EXIT["scratch"], "the scratch copy can't be made: %s: %s" % (clone, error.strerror))
    environ = {name: value for name, value in environ.items() if not name.startswith("GIT_")}  # git reads the checkout, not the caller's
    head = git_step(["-C", config().root, "rev-parse", "--verify", "HEAD^{commit}"], environ)
    if environ.get("PROCESS_MATRIX_HEAD", head) != head:
        raise Stop(EXIT["scratch"], "the checkout moved from the recorded matrix commit")
    git_step(["-C", config().root, "clone", "--quiet", "--no-checkout", config().root, clone], environ)
    git_step(["-C", clone, "checkout", "--quiet", "--detach", head], environ)
    if "PROCESS_MATRIX_HEAD" in environ and git_step(["-C", clone, "rev-parse", "--verify", "HEAD^{commit}"], environ) != head:
        raise Stop(EXIT["scratch"], "the fixture clone does not match the recorded matrix commit")


def reason(line, prefixes, fallback):
    """The adapter's own refusal in `line` after the first of `prefixes` it starts with (never its raw output: only a
    short printable line), else `fallback`."""
    for prefix in prefixes:
        if line.startswith(prefix) and 0 < len(line) - len(prefix) <= 200 and line.isprintable():
            return line[len(prefix):]
    return fallback


def check_metadata(pool, found):
    """A Stop (31) naming the first of the metadata files the command set that is not a regular file: the adapter is
    not called, so nothing is owed a drop."""
    paths = dict(found)
    for kind, variable in config().metadata:
        if not os.path.isfile(paths[variable]):
            raise Stop(EXIT["fixture"], "fixture provisioning failed: the SQL %s metadata file for %s is missing (the "
                       "pool's SQL containers are not deployed)" % (kind, pool))


def provision(script, run, child, keep=()):
    """The round fixture's environment additions {name: value}, from the adapter's provision and qa-matrix's own
    fixture_environment; a Stop (31) naming the adapter's refusal when it fails."""
    try:
        code, last = run_adapter(script, "provision", run, child, keep)
        if code:
            # the adapter's phrase for an error it won't describe points at records that are removed after a failed provision
            raise Stop(EXIT["fixture"], "fixture provisioning failed: " + reason(
                last, ("fixture provision failed: ",), "the adapter exited %d and gave no refusal text" % code
            ).replace("; inspect private recovery records", ""))
    except OSError as error:
        raise Stop(EXIT["fixture"], "fixture provisioning failed: the adapter can't be run: %s" % error.strerror)
    try:
        matrix = load_matrix()
    except (OSError, SyntaxError):
        raise Stop(EXIT["fixture"], "fixture provisioning failed: qa-matrix.py can't be loaded")
    try:
        return matrix.fixture_environment(run)
    except matrix.Failure as error:
        raise Stop(EXIT["fixture"], "fixture provisioning failed: " + str(error).replace("qa-matrix: ", "", 1))


def cleanup_fixture(script, run, child, keep=()):
    """None when the adapter's drop succeeded, else the cause line of the failure (32); never raises."""
    try:
        code, last = run_adapter(script, "drop", run, child, keep)
    except OSError as error:
        return "fixture cleanup failed: the adapter can't be run: %s" % error.strerror
    if code == 0:
        return None
    return "fixture cleanup failed: " + reason(last, ("fixture cleanup failed; ", "fixture drop failed: "),
                                               "the adapter exited %d and gave no refusal text" % code)


def arm(armed):
    """Makes the next signal raise its Stop where it arrives. Called before the checkpoint that ends the lead-up, so a
    signal is seen by that checkpoint or raised by the handler, and never only queued."""
    armed.append(True)

def interrupted(pending):
    """Raises the Stop (17) naming the first signal in `pending`, the signals this process received; returns when it
    holds none. execute's checkpoint."""
    if pending:
        raise Stop(EXIT["signal"], "interrupted by %s" % signal_name(pending[0]))

def require_command(command, environ):
    """Refuses (15) a command whose first word `environ`'s PATH can't find, before anything is leased."""
    if not present(command[0], environ.get("PATH")):
        raise Stop(EXIT["not found"], "%s can't be run: not found" % command[0])

def record_lease(held, label):
    """Writes the lease record of `held` for `label`; a Stop (27) when it can't be written."""
    try:
        sql_lease.record(held, label)
    except OSError as error:
        raise Stop(EXIT["record"], "the lease record can't be written: %s" % error.strerror)

def tell_reclaimed(stale):
    """Prints sql-lease's reclaim line for `stale`, the holder the lease reclaimed, when it reclaimed one."""
    if stale:
        say(RECLAIMED % stale)

def arm_and_check(armed, checkpoint):
    """Arms the stop handler, then runs the checkpoint: a signal that came before is seen there, one after raises."""
    arm(armed)
    checkpoint()

def armed_call(armed, checkpoint, action):
    """action()'s result, run armed, so a signal raises its Stop where it arrives (a long docker call, a hung
    inspection, the command's start); the handler is disarmed however it ends."""
    try:
        arm_and_check(armed, checkpoint)
        return action()
    finally:
        armed.clear()

def pool_offset(pools, pool):
    """The offset choose_offset picks in the band of `pool`'s place k (from 1) in sqlPools.pools: offsets.candidates
    candidates from offsets.poolStep * k."""
    return choose_offset(pool, config().pool_step * (pools["pools"].index(pool) + 1), config().candidates)

def child_environment(environ, found):
    """The command's environment: `environ` less each testEnvironment.removedVariables variable, then every variable of `found` over it."""
    child = {name: value for name, value in environ.items() if name not in config().removed}
    child.update(found)
    return child

def round_fixture(script, pool, found, run, child, owed, checkpoint, keep=()):
    """The round names the block lists: none when the project declares no adapter `script`. Else the pool's metadata
    files are checked (before the adapter is called, so no drop is owed), the clone the adapter runs in is made in
    `run` (never the checkout; removed with the run folder), an item is put in `owed` (from here a drop is owed,
    whatever the provisioning does), the round is provided into `child`, and the checkpoint runs."""
    if not script:
        return []
    check_metadata(pool, found)
    make_clone(run, child)
    owed.append(True)
    names = provide_round(script, run, child, keep)
    checkpoint()
    return names

def provide_round(script, run, child, keep=()):
    """Publish the fixture's environment and its configured directory variable to the row."""
    fixture = sql_lease.read_json(sql_lease.project_path(), "project.json")["matrixFixture"]
    run_variable = fixture.get("runDirectoryVariable", FIXTURE_RUN)
    provided = provision(script, run, child, keep)
    child.update(provided)
    child[run_variable] = run
    return round_names(provided, run_variable)

def round_names(provided, run_variable):
    """List the adapter's names in order followed by its directory variable."""
    return sorted(provided) + [run_variable]

def block(mode, found, names):
    """The fixed block printed before the command: the mode line, each (name, value) of `found`, each round name in
    `names` as <set>, never its value, and the end line."""
    return "\n".join(["test-environment: %s ready" % mode] + ["%s=%s" % pair for pair in found]
                     + ["%s=<set>" % name for name in names] + ["test-environment: end"])

def provide_and_run(mode, command, script, pool, found, run, child, held, owed, checkpoint):
    """The command's exit code, run only after the round fixture is provided and the block printed."""
    head = child.get("PROCESS_MATRIX_HEAD")
    keep = tuple(file.fileno() for file in held) if mode == "review" else ()
    names = round_fixture(script, pool, found, run, child, owed, checkpoint, keep)
    for name in config().hooks().get("OWNED", ()):
        if name not in names:
            child.pop(name, None)  # the adapter's own say decides whether the row keeps it
    print(block(mode, found, names), flush=True)
    runner = os.path.join(HERE, "row-runner")
    if script and head and command[:2] == [runner, "on-fixture"]:
        return run_verified_fixture(command, child, held, run, head, runner)
    return run_command(command, child, held)

def run_verified_fixture(command, child, held, run, head, runner):
    """Check the clone before and after the child runs, using the supervisor's environment for Git (test_environment.py:695–706)."""
    git = shutil.which("git", path=os.defpath)
    if git is None:
        raise Stop(EXIT["failed"], "system git is unavailable to verify the fixture source")
    environment = {"PATH": os.defpath, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
    at_head = runpy.run_path(runner + ".py")["at_head"]
    matches = functools.partial(at_head, os.path.join(run, "clone"), head, git, environment)
    if not matches():
        raise Stop(EXIT["failed"], "fixture source differs from the recorded matrix commit")
    code = run_command(command, child, held)
    if not matches():
        raise Stop(EXIT["failed"], "fixture source changed during the row")
    return code

def row_slot_descriptors(command):
    """The authenticated heavy slots to retain on the SQL row's next step."""
    scripts = HERE
    fixture_step = [os.path.join(scripts, "row-runner"), "on-fixture"]
    if command[:2] != fixture_step and command[0] != os.path.join(scripts, "row-timing"):
        return ()
    return runpy.run_path(os.path.join(scripts, "row-timing.py"))["slot_descriptors"]()

def run_command(command, child, held):
    """The exit code of `command`, run by sql_lease.run with `child` and the descriptors of the lease `held`; a Stop
    (29) when it can't be started, and (17) when sql_lease's stop handler ended it."""
    try:
        return sql_lease.run(command, child, tuple(f.fileno() for f in held) + row_slot_descriptors(command))
    except OSError as error:
        raise Stop(EXIT["start"], "%s can't be run: %s" % (command[0], error.strerror))
    except SystemExit as error:  # sql_lease.run's stop handler, after it killed the command's group
        raise Stop(EXIT["signal"], "interrupted by %s" % signal_name(error.code - 128))

def command_exit(code):
    """EXIT["ok"] for a command that exited 0; else a Stop (16) naming how it ended."""
    if code:
        raise Stop(EXIT["failed"], exit_message(code))
    return EXIT["ok"]

def kept_records(problem, run):
    """<run>/fixture, the adapter's recovery records a failed cleanup (`problem`) keeps, when it is a real folder; else
    None."""
    if problem and run and os.path.isdir(os.path.join(run, "fixture")) and not os.path.islink(os.path.join(run, "fixture")):
        return os.path.join(run, "fixture")
    return None

def release(held, run, kept):
    """Releases the lease `held`, then removes the run folder, keeping its fixture folder when `kept`, even when the
    release fails."""
    try:
        sql_lease.release_all(held, True)
    finally:
        if run:
            remove_run_folder(run, "fixture" if kept else None)

def cleanup_stop(problem, kept):
    """Raises the Stop (32) for the failed cleanup `problem`, naming `kept` when it has one; a Stop in flight is told
    first, since this one replaces it."""
    inflight = sys.exc_info()[1]
    if isinstance(inflight, Stop):
        say("test-environment: %s" % inflight.message)
    raise Stop(EXIT["cleanup"], problem + ("; recovery records kept at %s" % kept if kept else ""))

def finish_review_setup(run):
    """The project's review_cleanup hook's answer for this run's own resources (the folders under `run` the command made):
    None when each is removed and its absence confirmed, else one line naming why not. No hook, nothing to verify."""
    hook = config().hooks().get("review_cleanup")
    if hook is None:
        return None
    try:
        return hook(run)
    except Exception as error:  # a hook that raises is a failed verification, never a crash that skips the cleanup
        return "could not verify review ownership (" + type(error).__name__ + ")"


def finish(script, run, child, owed, held, review=False, claim=None):
    """The end of every run, however it ends: the round fixture dropped when a drop is `owed`, before the lease is
    released, then the lease released and the run folder removed, then a failed drop's Stop (32)."""
    problem = cleanup_fixture(script, run, child, (claim.fileno(),) if claim else ()) if owed else None
    if review and run:
        setup_error = finish_review_setup(run)
        if setup_error:
            sql_lease.release_all(held, True)
            raise Stop(EXIT["cleanup"], "; ".join(filter(None, (problem, setup_error,
                                                               "recovery records kept at " + run))))
        if owed and not problem:
            print("test-environment: round fixture cleanup verified", flush=True)
    kept = kept_records(problem, run)
    release(held, run, kept)
    if problem:
        cleanup_stop(problem, kept)

def lead_up(armed, checkpoint, pools, pool, environ, held, label, stale, claimed_offset=None):
    """Prepare the leased SQL pair or return the review's exclusively claimed offset."""
    checkpoint()
    if held:
        record_lease(held, label)
        tell_reclaimed(stale)
        # a signal during a long docker call ends the run at once, after deploy's cleanup
        armed_call(armed, checkpoint, functools.partial(deploy, pools, pool, environ, armed.clear, checkpoint))
    checkpoint()
    offset = pool_offset(pools, pool) if held else claimed_offset
    checkpoint()
    return offset

def inspect_metadata(armed, checkpoint, pools, pool, environ, found, held):
    """Writes the metadata files of the run's values `found` (armed): write_metadata's, or with nothing `held` (review) reserved_metadata's; then runs the checkpoint."""
    # a signal cancels a hung inspection at once; the checkpoint sees any that came before
    armed_call(armed, checkpoint, functools.partial(write_metadata if held else reserved_metadata, pools, pool, environ, found))
    checkpoint()

def command_run(armed, checkpoint, run_round):
    """EXIT["ok"], or a Stop, for the command run_round() provides and runs (armed), then the checkpoint: a signal that
    came after the command ended is 17, not the command's exit."""
    # from here a signal raises where it arrives, so one sent just before the command starts ends the run at once
    code = armed_call(armed, checkpoint, run_round)
    checkpoint()
    return command_exit(code)

def select_command(mode, command):
    """The project's selection hook's answer for `command`: None, or {"environment": {name: value}, "register": f(record)
    or None, "cancelled": f(record) or None, "record": <record>} for a command the project controls."""
    hook = config().hooks().get("selection")
    return hook(mode, list(command)) if hook is not None else None


def execute(args, environ, pending, armed, owner=None):
    """The exit code of one run; a Stop for each failure. `pending` collects the signals this process receives; while
    `armed` holds an item, a signal raises the Stop (17) at once, where it arrives, and takes the item out."""
    def checkpoint():
        if owner is not None and os.getppid() != owner:
            raise Stop(EXIT["signal"], "review caller exited")
        interrupted(pending)
    global CONFIG
    CONFIG = None  # project.json is read again for every run
    mode, label, command = parse(args)
    require_command(command, environ)
    chosen = select_command(mode, command)
    if chosen is not None and chosen.get("register") is not None:
        record = chosen.get("record")
        try:
            chosen["register"](record)
        except (OSError, ValueError):
            raise Stop(EXIT["signal"], "the controlled round was cancelled or has no coordinator")
        if chosen.get("cancelled") is not None:
            def checkpoint():
                interrupted(pending)
                if chosen["cancelled"](record):
                    raise Stop(EXIT["signal"], "the controlled round was cancelled")
    pools, settings, reserved = configure(environ, mode)
    script = fixture_script()
    pool, held, stale = (reserved, [], None) if reserved else lease(pools, settings, environ, label)  # review: no lease
    run, child, owed = None, None, []
    with (review_offset() if reserved else contextlib.nullcontext((None, None))) as (claimed, claim):
        try:
            offset = lead_up(armed, checkpoint, pools, pool, environ, held, label, stale, claimed)
            run = make_run_folder("%s-%d-%d" % (pool, offset, os.getpid()) if reserved else pool)
            found = values(pools["variable"], pool, offset, run)
            inspect_metadata(armed, checkpoint, pools, pool, environ, found, held)
            child = child_environment(environ, found)
            for name in config().hooks().get("OWNED", ()):
                child.pop(name, None)  # never inherited: only the run's own selection sets it
            if chosen is not None:
                child.update(chosen.get("environment") or {})
            ownership = config().ownership
            if ownership:
                child.pop(ownership, None)
            if reserved:
                ledger = Path(run, "review-ownership")
                ledger.mkdir(mode=0o700)
                (ledger / "admission.lock").touch(mode=0o600, exist_ok=False)
                if ownership:
                    child[ownership] = str(ledger)
            workload_locks = [claim] if claim is not None else held
            return command_run(armed, checkpoint, functools.partial(provide_and_run, mode, command, script, pool, found,
                                                                    run, child, workload_locks, owed, checkpoint))
        finally:
            finish(script, run, child, owed, held, review=bool(reserved), claim=claim)


def supervise_review(args, environ):
    """Keep the review's owner alive through adapter cleanup if the calling process is killed."""
    owner = os.getpid()
    mask = signal.pthread_sigmask(signal.SIG_BLOCK, SIGNALS)
    try:
        child = os.fork()
    except BaseException:
        signal.pthread_sigmask(signal.SIG_SETMASK, mask)
        raise
    if child == 0:
        code = 1
        try:
            os.setsid()
            code = run_main(args, environ, mask, owner)
        finally:
            try:
                sys.stdout.flush()
                sys.stderr.flush()
            finally:
                os._exit(code)
    def forward(number, _frame):
        with contextlib.suppress(ProcessLookupError):
            os.kill(child, number)
    previous = {number: signal.signal(number, forward) for number in SIGNALS}
    try:
        signal.pthread_sigmask(signal.SIG_SETMASK, mask)
        status = os.waitpid(child, 0)[1]
        code = os.waitstatus_to_exitcode(status)
        return 128 - code if code < 0 else code
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)


def main(args, environ=None):
    return supervise_review(args, environ) if args and args[0] == "review" else run_main(args, environ)


def run_main(args, environ=None, mask=None, owner=None):
    environ = os.environ if environ is None else environ
    pending, armed = [], []

    def on_signal(number, frame):
        pending.append(number)
        if armed:
            armed.clear()  # once: the cleanup that follows is never cut short by a second raise
            raise Stop(EXIT["signal"], "interrupted by %s" % signal_name(number))

    previous = {number: signal.signal(number, on_signal) for number in SIGNALS}
    try:
        if mask is not None:
            signal.pthread_sigmask(signal.SIG_SETMASK, mask)
        return execute(args, environ, pending, armed, owner)
    except Stop as stop:
        say("test-environment: %s" % stop.message)
        return stop.code
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)


def reserved_pool():
    """The review run's pool, testEnvironment.review.pool (default codex), the key sqlPools.reserved.<pool> of project.json; sqlPools.reviewerPool and
    the machine settings' reviewerPool are never read for it. It reads project.json's raw sqlPools (an unusable file is
    21) before load_pools: no sqlPools, or no sqlPools.reserved object, is a Stop (40) naming sqlPools.reserved, and a
    reserved without codex one (40) naming sqlPools.reserved.codex; nothing is leased, deployed, made or started."""
    try:
        found = sql_lease.read_json(sql_lease.project_path(), "project.json").get("sqlPools")
    except sql_lease.Failure as error:
        raise Stop(EXIT["project"], str(error))
    reserved = found.get("reserved") if isinstance(found, dict) else None
    if not isinstance(reserved, dict):
        raise Stop(EXIT["reserved"], "review needs sqlPools.reserved in project.json; it is missing")
    pool = config().review_pool
    if pool not in reserved:
        raise Stop(EXIT["reserved"], "review needs sqlPools.reserved.%s in project.json; it is missing" % pool)
    return pool


def reserved_metadata(pools, pool, environ, found):
    """Writes review's metadata files, the paths `found` gives to each testEnvironment.metadataVariables variable, from the
    project's review_metadata(kind) hook (so each is exactly the server the project approves for its reserved pool). No
    docker call: the reserved pair is the reviewer's fixed one, never deployed or touched. Same arguments as
    write_metadata; a Stop (38) for a file that can't be written, and (38) for a project without the hook."""
    hook = config().hooks().get("review_metadata")
    if hook is None and config().metadata:
        raise Stop(EXIT["metadata"], "review needs the review_metadata hook of testEnvironment.hooks; the project has none")
    paths = dict(found)
    for kind, variable in config().metadata:
        write_private(paths[variable], json.dumps(hook(kind)))


def write_private(path, text):
    """Writes `text` to the new file `path`, mode 0600, never through a link; a Stop (38) when it can't be written."""
    try:
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "w") as f:
            f.write(text)
    except OSError as error:
        raise Stop(EXIT["metadata"], "%s can't be written: %s" % (path, error.strerror))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
