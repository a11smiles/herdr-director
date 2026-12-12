"""Hold one of SLOTS machine-wide heavy-run slots while a command runs. Run through the shell script beside this file:
<script>.sh [--wait <seconds>] [--load] [--pool <name>] <command> [<argument>...], --wait a whole number of seconds
(default WAIT). --pool <name>, the reviewer's pool (the value codex.environment gives the pool variable), runs the command
with exactly the variables codex.environment holds, over the caller's, so no variable is typed on the command.
--port-offset <n> sets the project script's PORT_OFFSET variable to <n>, a whole number up to its largest and, with
--pool, from the reviewer's lowest; it also sets each variable of the script's PORT_BASES to its base plus <n>,
so an explicit port left in the environment can't win over it. On a dotnet test command both may instead end it (dotnet test <project>
--pool <name> --port-offset <n>), so the command matches a pattern that names the program first.

Every project-specific value is data in the project's project.json (the kit's .process/project.json), read by
configure: the slots and the default wait (heavyRuns.slots, heavyRuns.waitSeconds), the commands it runs
(heavyRuns.commands) and the build properties each target may add (heavyRuns.optInProperties), the lock pool
(codex.environment, less the SQL pool variable of sqlPools.variable) and extra write protection (sandbox.writeProtected).
A key the project leaves out is skipped, and one line on stderr names each skipped part. A project.json that can't be
read or holds a wrong value exits 2, running nothing, naming the key. Only the lock root and the pinned tool are project
logic: the file heavyRuns.projectScript names, under project/ beside project.json, is loaded (hooks) when it is named:
its LOCK_ROOT, and its pinned(command), environment(command) and check_dotnet() when it has them.

Because this script runs outside the sandbox, what it runs must not be writable from inside it. It derives from its own
place what the harness settings (SETTINGS, fixed) must write-protect, and refuses, exit 2 naming each missing entry,
running nothing and loading no project script, unless each is there (protection_refusal): its scripts folder, project.json
and project folder under KIT, each in sandbox.filesystem.denyWrite with its Edit rule in permissions.deny, and a
protected folder above every script path a listed command names (python3 tools/x.py, tools being scripts.projectFolder). project.json can add entries
(sandbox.writeProtected) and never remove one, and the check is never skipped. A wrapper at an old path execs this file
in its own namespace with KIT set to the kit folder, FORCED_SCRIPT to the project script and EXTRA_PROTECTED to its own
folder.

With --load, a load run holds every development slot, while authenticated QA can use its reserved slot. Native outer
admission is sufficient: this wrapper verifies and retains every outer descriptor without acquiring another pool or
rewriting the issuer's records. Direct calls without authentic outer proof keep legacy inner admission. LOADERS busy
loops run beside the command until it ends; each loop ends once its parent has gone. heavyRuns.slots is total capacity,
and this wrapper's SLOTS is one less.

Every session on the machine shares LOCK_DIR, a fixed folder named by the project's name and this user's uid under the
lock root (LOCK_ROOT of the project script, else the real path of /tmp). With the pool variable (POOL_VARIABLE) set to
exactly the value codex.environment gives it, LOCK_DIR is that pool's own folder beside it (<name>-<script name>s-<value>-
<uid>), so its runs and the shared ones never wait on each other; any other value of it is refused (POOL_REFUSED).
It is made, mode 0700, when missing, its parent too; a LOCK_DIR that is a link, isn't a
folder, isn't this user's or is open to other users is refused. A link is refused even when it points to a folder:
a shared temporary folder could otherwise send the slots to a folder someone else chose. Its parent must be this user's,
or root's with the sticky bit, and open to others only with the sticky bit, so no one else can rename the lock folder
away. A refusal that comes from a folder this user can't write or use (the lock root made by another user, say) is one
line naming the folder, its owner (account name and uid, else the uid) and its mode: no other folder is ever used, so
every process of one user keeps one lock folder. LOCK_DIR is checked again on
the descriptor it is opened with, which a holder keeps for its whole wait and opens every slot in, so a folder swapped
in under its name later is never used. It holds one file per slot, slot-1 to slot-<SLOTS>,
opened with O_NOFOLLOW; a slot that opens as anything but an ordinary file of this user's with one link is refused
before anything is written to it. A holder holds an exclusive fcntl.flock on its slot file, on a descriptor the command inherits
(and so every process it starts, unless one closes it), and writes its record there as one JSON object: its session (the first SESSION_VARIABLES variable set, as
NAME=value), its process ID and its command. The kernel drops the flock once every process holding that descriptor has ended
by any means, SIGKILL included, so a slot is released as soon as this script, its command and the command's children
have all gone, with nothing to clean up; a slot file's
record counts only while its flock is held.

acquire tries each slot in order with a non-blocking flock and takes the first it gets. When every slot is held, it
prints one line to stderr naming the holders and then tries again every RETRY seconds for up to `wait` seconds;
when the wait runs out, it refuses. The command runs in the current folder with this process's environment (changed by
the project script's environment, when it has one) once a slot is held, in its own process group; an interrupt (SIGINT)
or SIGTERM kills that whole group, then frees the slot.

It runs only the commands heavyRuns.commands lists (`heavy`), each as an exact argument list and never through a shell,
so a sandbox exception for the script runs nothing else: any other command is refused before any slot is touched. A
listed word that starts with - may be left out of the command; a last word <relative path> stands for a relative path
to a .sln or .csproj file, then the target's optInProperties (each at most once, in any order; a flag taken before the
target, -m:1 say, counts as used), then --filter <expression> (letters, digits and _ . ~ = | !, and the characters
heavyRuns.filterCharacters adds for that target only; never a space, quote, ; $ ( ) < > ` or backslash), --logger trx and --results-directory <relative path>, each at most once and in that order.

A project's heavyRuns.suite (commands and use) lists the commands a Claude agent may not run, the whole suite and e2e
: a caller with CLAUDE_CODE_SESSION_ID set, and neither CODEX_THREAD_ID nor CI, asking for one is refused, exit 2,
naming heavyRuns.suite.use, before any settings read or slot. Codex, CI and a caller outside a Claude session are never
refused. A project that leaves it out refuses nothing.

Each slot record also names the ports the run keeps (ports: each PORT_BASES value of the project script plus the run's
port offset). Once a command runs, a run ledger that slot reuse never overwrites records it: RUNS/<G>.json in LOCK_DIR
(made mode 0700, checked as LOCK_DIR is; the file opened with O_NOFOLLOW and checked as a slot file is) holds the
session, the group leader's ID (pid), this process's (holder), the group G, the slot, the ports, the command and the
leader's kernel start time (started). An entry is never removed or expired; a later run of the same group number G
replaces it. The ledger is under the sandbox-writable lock root, so it is informational: it finds a run's slot and
ports, and decides no ownership. A run's owning session and process group are the kernel process table's,
which the supervisor writes by forking the run and the run can't rewrite (a process's parent, group and start time are
the kernel's): run_owner reads them, G's leader's kernel parent being this wrapper, which a heavy-lock admission
started directly or through test-slot, and the owner the nearest session binary above that (session_binary). <script>.sh stop [--kill] <G> (stop)
ends such a run without taking a slot, running a command or going
through heavy-lock: it prints `already stopped <G>`, exit 0, for a run that has ended; it refuses, exit 2, signaling
nothing, a G no entry of LOCK_DIR or the pool folders beside it records, a live run whose kernel owner isn't the
caller's (kernel_owner) or can't be read, or a live group that isn't the run's (the run's slot file, flocked with a
record naming the holder and G, must be held by a live member of G on the run's descriptor, and a live leader in G must
have the entry's start time; checked again before SIGKILL); else sends SIGTERM to G and waits up to STOP_WAIT (10) seconds:
`stopped <G> (freed slot-<k>)`, exit 0, or a line naming the slot it still holds and the ports it keeps, exit 1. With
--kill, SIGKILL then follows and a second STOP_WAIT: `stopped <G> (freed slot-<k>, killed)`, exit 0, or that line after
SIGKILL, exit 1.

Exit codes: the command's own (128 + N when signal N ends it or this process, 127 when it can't be started); 2,
running nothing, with one line on stderr: bad arguments (usage), a project.json that can't be used (ERROR), a command
that isn't a listed one (REFUSED), a checkout whose settings lack the write protection project.json lists
(protection_refusal; checked after the command is, before any slot is touched), a tool the project script finds unusable
(check_tools; checked after the settings, before any slot is touched), or a LOCK_DIR or slot file that can't be used; 3,
running nothing, every slot still held when the wait ran out, with one line naming each holder's slot, session,
process ID and command.
"""
import contextlib
import fcntl
import functools
import json
import os
import pwd
import re
import runpy
import shlex
import signal
import stat
import subprocess
import sys
import time
import types

DEFAULT_WAIT = 1800  # seconds a holder waits for a slot when project.json gives no heavyRuns.waitSeconds
RETRY = 0.05  # seconds between acquire's tries, as rows.RETRY
# python3's -X option that makes it ignore every __pycache__ (a planted .pyc is loaded even under -B): the same string
# is in the shell script, and the check runner gives it to each runner it runs.
NO_BYTECODE = "pycache_prefix=/nonexistent/kit-no-bytecode"
PROG = os.path.basename(__file__)[:-len(".py")].replace("_", "-")  # this script's name, as its shell script is named
SCRIPT_FOLDER=os.path.dirname(os.path.realpath(__file__))
if globals().get("KIT"):
    SCRIPT_FOLDER=os.path.join(KIT,"scripts")
elif os.path.basename(os.path.dirname(SCRIPT_FOLDER))!=".process" or os.path.isfile(os.path.join(SCRIPT_FOLDER, "..", "release-manifest.json")):
    sys.path.insert(0,SCRIPT_FOLDER)
    from train_project import project_file
    KIT=os.path.dirname(project_file(SCRIPT_FOLDER))
else:
    KIT=os.path.dirname(SCRIPT_FOLDER)
FORCED_SCRIPT = globals().get("FORCED_SCRIPT")  # a wrapper's project script, whatever project.json names, else None
EXTRA_PROTECTED = globals().get("EXTRA_PROTECTED") or []  # entries a wrapper's own place needs protected too
SETTINGS = ".claude/settings.json"  # the harness's settings file, fixed: project.json never names it
SCRIPT_SUFFIX = re.compile(r"[^/]+\.(?:py|sh|js|mjs|cjs|rb|pl)")  # a bare word that names a script file
PROJECT_FOLDER = "project"  # under KIT: a folder heavyRuns.projectScript may name a file in
REPO_FOLDER = "tools"  # scripts.projectFolder of project.json: the repository folder of project-owned scripts, the other one
SAFE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")  # a project name, or a pool value: one plain folder-name part
SAFE_VARIABLE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
PLACEHOLDER = "<relative path>"
LOCK_SCRIPT = "heavy-lock"  # the kit's machine-wide heavy-run lock, beside this script's folder's others
HOLDER_VARIABLE = "HEAVY_LOCK_HOLDER"  # set by that lock, "<descriptor>:<pid>:<slot file>", for the run inside it
PROOF = re.compile(r"([0-9]{1,10}):([0-9]{1,10}):(.+)")  # HOLDER_VARIABLE's whole value; a longer number is no proof
MAX_STEPS = 4096  # parents is_ancestor walks up before it gives up (a real chain is a few dozen)
SLOT_NAME = re.compile(r"(?:slot|reviewer)-[0-9]+")  # a slot file's name in heavy-lock's lock folder
SETTINGS_VARIABLE = "DIRECTOR_SETTINGS_DIR"  # names the folder of the lock's own settings file (heavy-lock.json)
# State read from project.json by configure (the values here are what a project.json leaves out):
NAME = ""  # the project's name
ERROR = None  # why project.json can't be used, else None
SKIPPED = []  # the optional parts project.json leaves out
SLOTS = 1
WAIT = DEFAULT_WAIT
COMMANDS = ()  # each heavyRuns.commands row, as a list of words
SUITE = ()  # each heavyRuns.suite.commands row: what a Claude agent may not run, as a list of words
SUITE_USE = ""  # heavyRuns.suite.use: what it runs instead
OPT_IN = {}  # target path -> frozenset of the build switches it may add
FILTERS = {}  # target path -> the test its --filter value must pass (FILTER for a target not in it)
UNSAFE_FILTER = re.compile(r"[\s;$()`'\"\\<>]")  # what heavyRuns.filterCharacters may never add to a --filter
WRITE_PROTECTED = []  # the entries project.json's sandbox.writeProtected adds to what required() derives
SCRIPT = None  # the project script's name under project/, else None
HOOKS = None  # the project script's names, loaded by hooks()
POOL_VARIABLE = None
REVIEWER_ENV = {}  # codex.environment, whole: the variables --pool gives a command
POOL = None
POOLS = {None: ""}
POOL_REFUSED = None
LOCK_NAME = ""  # the lock folder's name; LOCK_DIR itself, when a caller sets it, is that folder's path
USAGE = "usage: %s.sh [--wait <seconds>] [--load] [--pool <name>] [--port-offset <n>] <command> [<argument>...]" % PROG
STOP_WAIT = 10  # seconds stop waits for a run to end after each signal it sends
STOP_USAGE = "usage: %s.sh stop [--kill] <group>; waits up to %d s for the run to end after each signal" % (PROG, STOP_WAIT)
STOP_POLL = 0.2  # seconds between stop's checks that the run has ended
GROUP_NUMBER = re.compile(r"[0-9]{1,10}")  # stop's <group>: a whole number (above 1, so never this group or init's)
RUNS = "runs"  # the run ledger's folder in LOCK_DIR: one <group>.json per run, never overwritten by slot reuse
PROC = "/proc"  # Linux's process folder, where members reads a group's processes and their states
LEDGER_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK  # a FIFO opens at once, so it is refused, never waited on
LOADERS = 2 * (os.cpu_count() or 1)  # busy loops a load run starts: twice the core count (a flake hunt)
# A busy loop, given its parent's process ID as its argument: spins only while that process is its parent (getppid
# changes when it is reparented), so a load run killed by SIGKILL leaves no loop running, even one that starts late.
BUSY = [sys.executable, "-I", "-c", "import os, sys\nparent = int(sys.argv[1])\nwhile os.getppid() == parent:\n"
                                    + "    pass\n"]
SECONDS = re.compile(r"[0-9]+")
RELATIVE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./-]*")  # a relative path: no leading / or -
TARGET = re.compile(RELATIVE.pattern + r"\.(?:sln|csproj)")


def relative_folder(path):
    """Whether `path` is a relative folder path: RELATIVE's characters, no leading / or -, no .. part."""
    return bool(RELATIVE.fullmatch(path)) and ".." not in path.split("/")


FILTER = re.compile(r"[A-Za-z0-9_.~=|!]+")  # --filter: names, ~ = != and | only
# The options after a target, in this order, each with the test its value must pass: a --filter expression, the TRX
# logger only, and a relative results folder.
DOTNET_OPTIONS = (("--filter", None), ("--logger", lambda value: value == "trx"),  # None: the target's own, FILTERS
                  ("--results-directory", relative_folder))
REFUSED = "%s: refused %%s: not an allowed heavy command; allowed: %%s" % PROG
# Bytes of a command line, as REFUSED would show it, above which it is refused with one bounded line: above the
# 200 KB command QA recorded, below macOS ARG_MAX (1,048,576).
COMMAND_LINE_LIMIT = 262144
# Prefer the owning Herdr terminal, then the individual harness session.
SESSION_VARIABLES = ("HC_TERMINAL_ID", "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID")
SLOT_FLAGS = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
FOLDER_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


class Failure(Exception):
    """LOCK_DIR or a slot file can't be used; the message names it."""


class Refused(Exception):
    """Every slot was still held when the wait ran out; the message names each holder."""


def whole(value, least):
    """Whether `value` is a whole number (not a boolean) of at least `least`."""
    return isinstance(value, int) and not isinstance(value, bool) and value >= least


def words(value):
    """Whether `value` is a non-empty list of non-empty strings."""
    return isinstance(value, list) and bool(value) and all(isinstance(word, str) and word for word in value)


def read_json(path):
    """The JSON object in the ordinary file `path`, read as UTF-8 (opened without blocking, so a FIFO is never read); a
    Failure naming it when it can't be read, isn't an ordinary file, isn't JSON or isn't an object."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        with os.fdopen(descriptor, encoding="utf-8") as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                raise Failure("%s isn't an ordinary file" % path)
            found = json.load(f)
    except OSError as error:
        raise Failure("%s can't be read: %s" % (path, error.strerror))
    except (ValueError, RecursionError):
        raise Failure("%s isn't JSON" % path)
    if not isinstance(found, dict):
        raise Failure("%s isn't a JSON object" % path)
    return found


def section(data, key):
    """The object at data[key], or None when it is absent; a Failure when it is there and isn't an object."""
    if key not in data:
        return None
    if not isinstance(data[key], dict):
        raise Failure("project.json %s must be an object" % key)
    return data[key]


def read_runs(runs):
    """(slots, wait, commands, opt-in table) of the heavyRuns object `runs`."""
    if not (type(runs.get("slots")) is int and runs["slots"] >= 2):
        raise Failure("project.json heavyRuns.slots must be a whole number at least 2 (total capacity)")
    if "waitSeconds" in runs and not whole(runs["waitSeconds"], 0):
        raise Failure("project.json heavyRuns.waitSeconds must be a whole number of seconds")
    rows = runs.get("commands")
    if not isinstance(rows, list) or not rows:
        raise Failure("project.json heavyRuns.commands must be a non-empty list of commands")
    for number, row in enumerate(rows):
        if not words(row) or PLACEHOLDER in row[:-1]:
            raise Failure("project.json heavyRuns.commands[%d] must be a list of words, %s only last" % (number,
                                                                                                          PLACEHOLDER))
    opt_in = runs.get("optInProperties", {})
    table = {}
    if not isinstance(opt_in, dict):
        raise Failure("project.json heavyRuns.optInProperties must be an object of target paths")
    for target, properties in opt_in.items():
        properties = [properties] if isinstance(properties, str) else properties
        if not words(properties):
            raise Failure("project.json heavyRuns.optInProperties must be an object of target paths, each with a "
                          "property or a list of them")
        table[target] = frozenset(properties)
    return (runs["slots"] - 1, runs.get("waitSeconds", DEFAULT_WAIT), [list(row) for row in rows], table,
            read_filters(runs))


def read_filters(runs):
    """{target path: the --filter test for it}: FILTER's characters and the extra ones heavyRuns.filterCharacters lists
    for it, each a plain character (no space, quote, ; $ ( ) < > ` or backslash); {} when the key is absent."""
    extra = runs.get("filterCharacters", {})
    if not isinstance(extra, dict) or not all(
            isinstance(target, str) and target and isinstance(chars, str) and chars and not UNSAFE_FILTER.search(chars)
            for target, chars in extra.items()):
        raise Failure("project.json heavyRuns.filterCharacters must be an object of target paths, each with plain extra "
                      "characters (no space, quote, ; $ ( ) < > ` or backslash)")
    return {target: re.compile(r"[A-Za-z0-9_.~=|!" + re.escape(chars) + "]+") for target, chars in extra.items()}


def read_pool(data):
    """(the pool variable, its value) from codex.environment, less the SQL pool variable of sqlPools.variable, when
    exactly one is left; else None."""
    sql = section(data, "sqlPools")
    codex = section(data, "codex")
    taken = None
    if sql is not None and "variable" in sql:
        if not isinstance(sql["variable"], str) or not sql["variable"]:
            raise Failure("project.json sqlPools.variable must be a variable name")
        taken = sql["variable"]
    environment = (codex or {}).get("environment", {})
    if not isinstance(environment, dict) or not all(
            isinstance(name, str) and SAFE_VARIABLE.fullmatch(name) and isinstance(value, str)
            and SAFE_NAME.fullmatch(value) for name, value in environment.items()):
        raise Failure("project.json codex.environment must be an object of variable names and plain values")
    left = [name for name in environment if name != taken]
    return (left[0], environment[left[0]]) if len(left) == 1 else None


def read_sandbox(data):
    """The entries of sandbox.writeProtected: what project.json adds to the protection required() derives. The
    settings file is fixed (SETTINGS), so sandbox.settings is never read; [] when there is no sandbox key."""
    sandbox = section(data, "sandbox")
    entries = (sandbox or {}).get("writeProtected", [])
    if not isinstance(entries, list) or not all(isinstance(entry, str) and entry for entry in entries):
        raise Failure("project.json sandbox.writeProtected must be a list of paths")
    return list(entries)


def read_repo_folder(data):
    """scripts.projectFolder of project.json, the repository folder of project-owned scripts (default "tools"): one plain
    folder name other than project; else a Failure."""
    found = data.get("scripts")
    name = found.get("projectFolder", "tools") if isinstance(found, dict) else "tools"
    if not isinstance(name, str) or not RELATIVE.fullmatch(name) or "/" in name or name in (PROJECT_FOLDER, ".process", ".", ".."):
        raise Failure("project.json scripts.projectFolder must be one plain folder name other than project")
    return name


def script_name(name):
    """`name`, heavyRuns.projectScript, when it is a relative path of plain parts under project/; else a Failure."""
    parts = name.split("/") if isinstance(name, str) else []
    if (len(parts) < 2 or parts[0] not in (PROJECT_FOLDER, REPO_FOLDER) or not all(part and part not in (".", "..") for part in parts)
            or not RELATIVE.fullmatch(name)):
        raise Failure("project.json heavyRuns.projectScript must be a file name under project/ or %s/" % REPO_FOLDER)
    return name


def load_hooks(name):
    """The names of the project script `name` (script_name's form), a file in KIT/project, run once; {} when `name` is
    None. A Failure when the file isn't an ordinary file with no link in its path or fails to load."""
    if name is None:
        return {}
    parts = name.split("/")
    base = os.path.dirname(KIT) if parts[0] == REPO_FOLDER else KIT
    path = os.path.join(base, *parts)
    try:
        if os.path.realpath(path) != os.path.join(os.path.realpath(base), *parts) or not stat.S_ISREG(
                os.lstat(path).st_mode):
            raise Failure("not an ordinary file with no link in its path")
        module = types.ModuleType("project_script")
        module.Failure = Failure  # for a script that refuses with one
        with open(path, "rb") as f:
            exec(compile(f.read(), path, "exec"), vars(module))
    except Failure as error:
        raise Failure("project.json heavyRuns.projectScript %s can't be used: %s" % (name, error))
    except (Exception, SystemExit) as error:  # a project script that raises anything, or exits, can't be used
        raise Failure("project.json heavyRuns.projectScript %s can't be used: %s" % (
            name, getattr(error, "strerror", None) or type(error).__name__))
    return vars(module)


def pool_lock_name(value):
    """The lock folder's name for the pool value `value` (None: the shared pool; an unlisted value: the shared name)."""
    return "%s-%ss-%s%d" % (NAME, PROG, POOLS.get(value, ""), os.getuid())  # <project>-<script name>s-[<pool>-]<uid>


def configure(path=None):
    """Reads project.json (the one beside KIT's scripts, or `path`) into this module's state and returns ERROR: None
    when it is used, else why it isn't (nothing is changed then but ERROR)."""
    global FILTERS, ERROR, SKIPPED, SLOTS, WAIT, COMMANDS, OPT_IN, WRITE_PROTECTED, SCRIPT, HOOKS, POOL_VARIABLE, POOL, POOLS, REPO_FOLDER
    global POOL_REFUSED, LOCK_NAME, NAME, SUITE, SUITE_USE, REVIEWER_ENV
    previous_folder = REPO_FOLDER
    try:
        suite = (), ""
        data = read_json(path or os.path.join(KIT, "project.json"))
        runs, sandbox = data.get("heavyRuns"), data.get("sandbox")
        installed = os.path.isfile(os.path.join(SCRIPT_FOLDER, "..", "config.json"))
        if ((installed and isinstance(runs, dict) and "commands" in runs)
                or isinstance(runs, dict) and "additionalStreamCommands" in runs
                or isinstance(sandbox, dict) and "additionalWriteProtected" in sandbox):
            settings = os.path.join(SCRIPT_FOLDER, "..", "runtime", "settings.py")
            try:
                data = runpy.run_path(settings)["project_settings"](data)
            except (OSError, ValueError) as error:
                raise Failure("invalid project stream configuration: %s" % error) from error
        repository = data.get("repository")
        slug = repository.get("slug") if isinstance(repository, dict) else None
        name = data.get("name", slug.rsplit("/", 1)[-1] if isinstance(slug, str) else None)
        if not isinstance(name, str) or not SAFE_NAME.fullmatch(name):
            raise Failure("project.json name must be a plain name of letters, digits, - and _")
        REPO_FOLDER = read_repo_folder(data)
        runs = section(data, "heavyRuns")
        skipped, script = [], FORCED_SCRIPT
        if runs is None:
            skipped.append("heavyRuns")
            slots, wait, commands, table, filters = SLOTS, DEFAULT_WAIT, (), {}, {}
        else:
            slots, wait, commands, table, filters = read_runs(runs)
            suite = read_suite(runs)
            skipped += ["heavyRuns." + key for key in ("waitSeconds", "optInProperties", "projectScript")
                        if key not in runs]
            script = script or (script_name(runs["projectScript"]) if "projectScript" in runs else None)
        pool = read_pool(data)
        if pool is None:
            skipped.append("codex.environment")
        protected = read_sandbox(data)
    except Failure as error:
        REPO_FOLDER = previous_folder
        ERROR = str(error)
        return ERROR
    NAME, ERROR, SKIPPED, SLOTS, WAIT, COMMANDS, OPT_IN, WRITE_PROTECTED = name, None, skipped, slots, wait, commands, \
        table, protected
    FILTERS = filters
    SUITE, SUITE_USE = suite
    SCRIPT, HOOKS = script, None  # the script is loaded by hooks(), after the settings are checked
    globals().pop("LOCK_DIR", None)  # a caller sets it; else lock_path() derives it
    POOL_VARIABLE = pool[0] if pool else None
    REVIEWER_ENV = dict(section(data, "codex").get("environment", {})) if pool else {}  # read_pool checked it
    POOLS = {None: "", pool[1]: pool[1] + "-"} if pool else {None: ""}
    POOL = os.environ.get(POOL_VARIABLE) if pool else None
    POOL_REFUSED = "%s must be unset or %s; pass --pool %s" % (pool[0], pool[1], pool[1]) if pool else None
    LOCK_NAME = pool_lock_name(POOL)
    return None


def lock_dir():
    """An open descriptor of LOCK_DIR, made when missing, checked by its name and then on the descriptor, so a folder
    swapped in under the name later is never used; the caller keeps it for its whole wait, opens each slot in it and
    closes it. A Failure when POOL isn't one of POOLS, before anything is made, or when LOCK_DIR can't be made or
    used; each such Failure that comes from another user's folder names the folder and its owner."""
    if POOL not in POOLS:
        raise Failure(POOL_REFUSED)
    LOCK_DIR = lock_path()  # the project script is loaded here, once the settings are checked
    make_folder()
    try:
        found = os.lstat(LOCK_DIR)
    except OSError as error:
        raise Failure("%s can't be read: %s%s" % (LOCK_DIR, error.strerror, belongs_to(LOCK_DIR)))
    check_folder(found)
    try:
        folder = os.open(LOCK_DIR, FOLDER_FLAGS)
    except OSError as error:
        raise Failure("%s can't be read: %s%s" % (LOCK_DIR, error.strerror, belongs_to(LOCK_DIR)))
    try:
        check_folder(os.fstat(folder))
        check_parent()
    except BaseException:
        os.close(folder)
        raise
    return folder


def owner(found):
    """The owner of `found`, a status, as "<account name> (uid <n>)", or "uid <n>" when no account has that uid."""
    try:
        return "%s (uid %d)" % (pwd.getpwuid(found.st_uid).pw_name, found.st_uid)
    except KeyError:
        return "uid %d" % found.st_uid


def nearest(path):
    """(path, status) of `path` if it exists, else of the closest of its parents that does; a parent this user can't
    search hides what is below it, so the walk goes up past it to the folder whose status can be read. The status
    follows links, so a link is described by the folder it reaches, the one that blocks this user; the checks that
    refuse links use lstat elsewhere. None when none can be read."""
    while True:
        try:
            return path, os.stat(path)
        except (FileNotFoundError, PermissionError):
            above = os.path.dirname(path)
            if above == path:
                return None
            path = above
        except OSError:
            return None


def belongs_to(path):
    """"; <folder> belongs to <owner> (mode <mode>)", naming the closest folder that exists on the way to `path`
    (`path` itself when it exists); "" when that can't be read. It ends the refusals that name a folder this user
    can't use, so whoever hits one sees whose folder to ask about."""
    near = nearest(path)
    if near is None:
        return ""
    return "; %s belongs to %s (mode %04o)" % (near[0], owner(near[1]), stat.S_IMODE(near[1].st_mode))


def check_parent():
    """A Failure when LOCK_DIR's parent is a link, isn't this user's (or root's with the sticky bit), or is open to
    other users without the sticky bit: anyone else who could rename entries in it could swap the lock folder; one
    that isn't this user's names its owner."""
    parent = os.path.dirname(lock_path())
    try:
        found = os.lstat(parent)
    except OSError as error:
        raise Failure("%s can't be read: %s" % (parent, error.strerror))
    if stat.S_ISLNK(found.st_mode):
        raise Failure("%s is a link" % parent)
    sticky = found.st_mode & stat.S_ISVTX
    if found.st_uid != os.getuid() and not (found.st_uid == 0 and sticky):
        raise Failure("%s isn't this user's or root's with the sticky bit; it belongs to %s" % (parent, owner(found)))
    if found.st_mode & 0o022 and not sticky:
        raise Failure("%s is open to other users without the sticky bit (mode %04o)" % (parent,
                                                                                         stat.S_IMODE(found.st_mode)))


def make_folder():
    """Makes LOCK_DIR (mode 0700) and its parent when missing; a Failure naming the one that can't be made, and who
    owns the closest folder that exists on the way to it, the one it can't be made in (another user's folder, say)."""
    LOCK_DIR = lock_path()
    parent = os.path.dirname(LOCK_DIR)
    try:
        os.makedirs(parent, exist_ok=True)
    except OSError as error:
        near = nearest(parent)
        if near is None or near[0] == parent:  # nothing to name, or the parent exists and is itself the trouble
            raise Failure("%s can't be made: %s" % (parent, error.strerror))
        raise Failure("%s can't be made in %s, which belongs to %s (mode %04o): %s" % (
            parent, near[0], owner(near[1]), stat.S_IMODE(near[1].st_mode), error.strerror))
    try:
        os.mkdir(LOCK_DIR, 0o700)
    except FileExistsError:
        pass  # another holder made it first, or an earlier run did; check_folder checks its owner, type and mode
    except OSError as error:
        near = nearest(parent)
        whose = "" if near is None else ", which belongs to %s (mode %04o)" % (owner(near[1]),
                                                                              stat.S_IMODE(near[1].st_mode))
        raise Failure("%s can't be made in %s%s: %s" % (LOCK_DIR, parent, whose, error.strerror))


def check_folder(found):
    """A Failure when `found`, LOCK_DIR's status, is a link's, isn't a folder's, isn't this user's (it names the
    owner) or is open to others."""
    check_private(found, lock_path())


def check_private(found, path):
    """A Failure when `found`, the status of the folder `path`, is a link's, isn't a folder's, isn't this user's (it
    names the owner) or is open to others."""
    if stat.S_ISLNK(found.st_mode):
        raise Failure("%s is a link" % path)
    if not stat.S_ISDIR(found.st_mode):
        raise Failure("%s is not a folder" % path)
    if found.st_uid != os.getuid():
        raise Failure("%s isn't this user's; it belongs to %s" % (path, owner(found)))
    if found.st_mode & 0o077:
        raise Failure("%s is open to other users (mode %04o)" % (path, stat.S_IMODE(found.st_mode)))


def session():
    """NAME=value of the first SESSION_VARIABLES variable set, else "no session variable"."""
    for name in SESSION_VARIABLES:
        if os.environ.get(name):
            return "%s=%s" % (name, os.environ[name])
    return "no session variable"


def describe(slot, text):
    """One holder, for the wait and refusal lines: "<slot> <session> pid <pid> running <command>", then ", process
    group <group>" once its command runs (the group to stop it by), the part after the slot in %r form when it holds
    a character that isn't printable (a line break), so the line stays one line."""
    try:
        record = json.loads(text)
        holder = "%s pid %d running %s" % (record["session"], record["pid"], shlex.join(record["command"]))
        if "group" in record:
            holder += ", process group %d" % record["group"]
    except (ValueError, KeyError, TypeError):
        return "%s an unreadable holder record" % slot
    return "%s %s" % (slot, holder if holder.isprintable() else repr(holder))


def check_slot(found, path):
    """A Failure when `found`, the status of the slot file `path` as opened, isn't an ordinary file's, isn't this
    user's or has a second link, any of which would send the holder record to some other file."""
    if not stat.S_ISREG(found.st_mode):
        raise Failure("%s is not an ordinary file" % path)
    if found.st_uid != os.getuid():
        raise Failure("%s isn't this user's" % path)
    if found.st_nlink != 1:
        raise Failure("%s has %d links; a slot file must have one" % (path, found.st_nlink))


def try_slot(folder, number):
    """(slot `number`'s open file, now held, None) when this process gets its flock, else (None, its holder); the slot
    is opened in `folder`, lock_dir's open descriptor, never by LOCK_DIR's name."""
    slot = "slot-%d" % number
    path = os.path.join(lock_path(), slot)
    try:
        descriptor = os.open(slot, SLOT_FLAGS, 0o600, dir_fd=folder)
    except OSError as error:
        raise Failure("%s can't be opened: %s" % (path, error.strerror))
    try:
        check_slot(os.fstat(descriptor), path)
    except BaseException:
        os.close(descriptor)
        raise
    f = os.fdopen(descriptor, "r+")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        with f:
            return None, describe(slot, f.read())
    except BaseException:  # any other flock failure: close the slot file before the error reaches the caller
        f.close()
        raise
    return f, None


def try_slots(folder):
    """(the open slot file now held, []) for the first slot whose flock this process gets, else (None, a description
    of each holder in slot order)."""
    holders = []
    for number in range(1, SLOTS + 1):
        held, holder = try_slot(folder, number)
        if held:
            return held, []
        holders.append(holder)
    return None, holders


def record(held, command, pid=None, group=None, kept=None):
    """Writes the record of the holder `pid` (default this process), running `command`, to the held slot file `held`,
    with its command's process `group` once there is one and the `ports` it keeps (`kept`, a list) when given."""
    found = {"session": session(), "pid": os.getpid() if pid is None else pid, "command": list(command)}
    if group is not None:
        found["group"] = group
    if kept is not None:
        found["ports"] = kept
    held.seek(0)  # the command rewrites the record on the same open file, whose offset is past the first one
    held.truncate(0)
    held.write(json.dumps(found))
    held.flush()


def acquire(command, wait, announce, time=time):
    """The open slot file this process now holds, its record written for `command`; waits up to `wait` seconds by
    time.monotonic(), sleeping with time.sleep (`time` as rows.locked's), calling announce(line) once when it starts
    to wait, and raises Refused at the first reading at or past the start plus `wait`."""
    folder = lock_dir()
    try:
        end = time.monotonic() + wait
        held, holders = try_slots(folder)
        if not held and wait:
            announce("%s: all %d slots are held; waiting up to %d s: %s" % (PROG, SLOTS, wait, "; ".join(holders)))
        while not held and time.monotonic() < end:
            time.sleep(RETRY)
            held, holders = try_slots(folder)
    finally:
        os.close(folder)
    if not held:
        raise Refused("%s: all %d slots are still held after %d s: %s" % (PROG, SLOTS, wait, "; ".join(holders)))
    record(held, command)
    return held


def acquire_all(command, wait, announce, time=time):
    """Every slot file, each held and recorded for `command` as it is taken, in slot order, so two load runs can't each hold
    some while waiting for the other's; waits for each in turn as acquire does, within the one `wait`, and when it
    runs out frees the slots taken and raises Refused naming the holder still in the way."""
    folder = lock_dir()
    try:
        end = time.monotonic() + wait
        taken, announced = [], False
        for number in range(1, SLOTS + 1):
            held, holder = try_slot(folder, number)
            if not held and wait and not announced:
                announce("%s: a load run needs all %d slots; waiting up to %d s: %s" % (PROG, SLOTS, wait, holder))
                announced = True
            while not held and time.monotonic() < end:
                time.sleep(RETRY)
                held, holder = try_slot(folder, number)
            if not held:
                for f in taken:
                    f.close()
                raise Refused("%s: a load run needs all %d slots; still held after %d s: %s" % (PROG, SLOTS, wait,
                                                                                                holder))
            record(held, command)  # at once, so a slot held while waiting for the next names this run
            taken.append(held)
        return taken
    finally:
        os.close(folder)


@contextlib.contextmanager
def hold(command, wait=None, announce=None, load=False):
    """Hold a slot, or every slot when `load`, recorded as running `command`, for the body; Failure or Refused when
    they can't be held. `wait` defaults to WAIT as it is when called."""
    wait = WAIT if wait is None else wait
    announce = announce or (lambda line: print(line, file=sys.stderr, flush=True))
    taken = acquire_all(command, wait, announce) if load else [acquire(command, wait, announce)]
    with contextlib.ExitStack() as stack:
        for held in taken:
            stack.enter_context(held)
        yield taken


def consume(entry, command):
    """(what is left of the argument list `command` after the words of `entry`, the flags it took) for `entry`'s words
    that come before the target: every word that doesn't start with - must be next, one that does may be left out;
    (None, set()) when one isn't."""
    rest, used = list(command), set()
    for word in entry:
        if rest[:1] == [word]:
            rest = rest[1:]
            used.add(word)
        elif not word.startswith("-"):
            return None, set()
    return rest, used


def matches(entry, command):
    """Whether `command` is the listed `entry`: its words, or, when it ends in PLACEHOLDER, its other words, then a
    target and the options its tail allows (see the module docstring)."""
    if entry[-1] != PLACEHOLDER:
        return consume(entry, command)[0] == []
    rest, taken = consume(entry[:-1], command)
    if not rest or not TARGET.fullmatch(rest[0]) or ".." in rest[0].split("/"):
        return False
    target = rest[0]
    # a switch the target may add is used up once named, a flag before the target included (-m:1), so a repeat is left
    # over and refused
    unused, rest = set(OPT_IN.get(target, ())) - taken, rest[1:]
    while rest and rest[0] in unused:
        unused.remove(rest[0])
        rest = rest[1:]
    for name, valid in DOTNET_OPTIONS:
        if len(rest) >= 2 and rest[0] == name and (valid or FILTERS.get(target, FILTER).fullmatch)(rest[1]):
            rest = rest[2:]
    return not rest


def heavy(command):
    """Whether `command`, an argument list run as given and never through a shell, is one of the COMMANDS rows, or one
    the project script's own `heavy` admits (this project's: the controlled BFF runner). The script is asked
    only in a checkout whose settings pass protection_refusal, so an unprotected one never loads it and refuses the
    command as before; a script that fails to load admits nothing more."""
    if any(matches(entry, list(command)) for entry in COMMANDS):
        return True
    if protection_refusal():
        return False
    try:
        return bool(hook("heavy") and hook("heavy")(list(command)))
    except Failure:
        return False


def read_suite(runs):
    """(the rows, the use text) of heavyRuns.suite in `runs`: the commands a Claude agent may not run and what it runs
    instead; ((), "") when the project leaves it out."""
    if "suite" not in runs:
        return (), ""
    suite = runs["suite"]
    if (not isinstance(suite, dict) or not isinstance(suite.get("commands"), list) or not suite["commands"]
            or not all(words(row) for row in suite["commands"]) or not isinstance(suite.get("use"), str)
            or not suite["use"].strip()):
        raise Failure("project.json heavyRuns.suite must be an object with a non-empty list of commands and a use text")
    return tuple(list(row) for row in suite["commands"]), suite["use"].strip()


def suite_refusal(command, env):
    """Why a Claude agent may not run `command`, or None. Only a caller in a Claude session (CLAUDE_CODE_SESSION_ID
    set) and not in a Codex one (CODEX_THREAD_ID) or in CI (CI) is refused, and only an exact heavyRuns.suite command: the
    whole suite and e2e stay with Codex, CI and train QA, and an agent runs the unit tests of its task's streams."""
    if not SUITE or not env.get("CLAUDE_CODE_SESSION_ID") or env.get("CODEX_THREAD_ID") or env.get("CI"):
        return None
    if list(command) not in SUITE:
        return None
    return ("%s: refused %s: a Claude agent runs only the unit tests of its task's streams, never the whole suite or "
            "e2e (Codex runs those); run: %s" % (PROG, shlex.join(command), SUITE_USE))


def allowed():
    """COMMANDS as the refusal lists them: each row's words, a flag in brackets, a placeholder with its tail."""
    def shown(entry):
        return " ".join("[%s]" % word if word.startswith("-") else word for word in entry)

    rows = []
    for entry in COMMANDS:
        if entry[-1] == PLACEHOLDER:
            rows.append("%s %s.sln|.csproj [--filter <expression>] [--logger trx] [--results-directory %s]" % (
                shown(entry[:-1]), PLACEHOLDER, PLACEHOLDER))
        else:
            rows.append(shown(entry))
    return ", ".join(rows) or "nothing (project.json has no heavyRuns)"


def hooks():
    """The names of the project script (SCRIPT), loaded on first use: only once protection_refusal() finds the settings
    complete, so a script an agent could edit is never run; a Failure naming the refusal otherwise. {} when none is
    named. A value a caller set in this module under the same upper-case name (a wrapper's or a test's DOTNET, say)
    replaces the script's."""
    global HOOKS
    if HOOKS is None:
        refusal = protection_refusal()
        if refusal:
            raise Failure(refusal)
        HOOKS = load_hooks(SCRIPT)
    for name in HOOKS:
        if name.isupper() and name in globals():
            HOOKS[name] = globals()[name]
    return HOOKS


def hook(name):
    """The project script's `name`, or None when none is named or it has none."""
    return hooks().get(name) if SCRIPT else None


def lock_path():
    """LOCK_DIR as set by a caller, else the lock folder under the project script's LOCK_ROOT (the real path of /tmp
    when there is none)."""
    if globals().get("LOCK_DIR"):
        return globals()["LOCK_DIR"]
    return os.path.join(hook("LOCK_ROOT") or os.path.realpath("/tmp"), LOCK_NAME)


def __getattr__(name):
    """What a wrapper's callers read from this module that is the project script's (DOTNET, pinned, environment,
    check_dotnet) or the lock folder (LOCK_DIR), loaded on first use; AttributeError for anything else."""
    if name.startswith("__"):
        raise AttributeError(name)
    if name == "LOCK_DIR":
        return lock_path()
    if SCRIPT and name in hooks():
        return hooks()[name]
    raise AttributeError("module has no attribute %r" % name)


def pin_command(command):
    """`command` as it is run: the project script's pinned(command) when it has one, else as it is."""
    return hook("pinned")(command) if hook("pinned") else command


def command_environment(command):
    """The environment `command` runs with: this process's, or the project script's environment(command)."""
    return hook("environment")(command) if hook("environment") else dict(os.environ)


def check_tools():
    """The project script's check_dotnet(), which raises Failure for a tool it can't use; nothing when it has none."""
    if hook("check_dotnet"):
        hook("check_dotnet")()


def run_group(command, taken, recorded, outer=False, **options):
    """The exit status of `command`, run with command_environment(command), the descriptors of the held slot files
    `taken`, its own process group (os.setpgrp, so Python 3.9 can too) and any other Popen `options` (a check runner's
    folder and log). Before it runs, the command rewrites each slot's record, running `recorded`, with its process
    group, its own ID, so a holder's group is named before anything it starts can run. When this process is interrupted
    or terminated while it starts or waits (SIGINT's KeyboardInterrupt, SIGTERM's or SIGHUP's SystemExit), it kills
    the whole group and reaps the command before going on. A protected project's graceful_cancellation hook may
    select a fixed two-second TERM interval first, allowing an owned producer to reap its preparation group. Each
    record also names the ports the run keeps (ports, at run_offset). The command then writes its group to the run
    ledger (write_entry), outer or not, so `stop` can end it, also before anything it starts can run; a ledger that
    can't be written is one line on stderr and the command runs on."""
    holder = os.getpid()

    def start():  # in the command's process, between fork and exec
        os.setpgrp()
        if not outer:
            for held in taken:
                record(held, recorded, holder, os.getpid(), kept)
        if taken:  # a run that holds no slot (a direct caller's) has no slot to record
            try:
                write_entry(os.getpid(), holder, taken, recorded, kept, outer)
            except Exception as error:  # any failure: the ledger is never a reason not to run the command
                os.write(2, ("%s: the run ledger can't be written: %s\n" % (
                    PROG, getattr(error, "strerror", None) or error)).encode())
        signal.pthread_sigmask(signal.SIG_SETMASK, mask)

    check_tools()  # a Failure before anything runs
    kept = ports(run_offset())
    lock_module()  # loaded here, once, so the command's process only reads its own start time with it
    select = hook("graceful_cancellation")
    graceful = bool(select and select(command))  # select before launch, never from mutable state during cancellation
    mask = signal.pthread_sigmask(signal.SIG_BLOCK, (signal.SIGINT, signal.SIGTERM, signal.SIGHUP))
    try:
        process = subprocess.Popen(pin_command(command), env=command_environment(command),
                                   pass_fds=[held.fileno() for held in taken], preexec_fn=start, **options)
    except BaseException:
        signal.pthread_sigmask(signal.SIG_SETMASK, mask)
        raise
    try:
        signal.pthread_sigmask(signal.SIG_SETMASK, mask)
        return process.wait()
    except BaseException:
        cancel_group(process, graceful)
        raise


def loader(number):
    """The command of busy loop `number` of a load run: BUSY with this process's ID, its parent's (tests replace it)."""
    return BUSY + [str(os.getpid())]


def terminated(number, frame):
    raise SystemExit(128 + number)


def run(command, wait, load=False, outer=False):
    """The exit code of `command`, run while holding a slot; when `load`, while holding every slot, recorded as
    --load <command>, with LOADERS busy loops running beside it, each killed once it ends."""
    recorded = ["--load"] + command if load else command
    with (inherited_slots(load=load) if outer else hold(recorded, wait, load=load)) as taken:
        loaders = []
        try:
            for number in range(LOADERS if load else 0):
                loaders.append(subprocess.Popen(loader(number), stdin=subprocess.DEVNULL))
            # The command inherits the slot descriptors, so its slots stay held until it and every process it
            # started have exited, even when this script is SIGKILLed first.
            code = run_group(command, taken, recorded, outer=True) if outer else run_group(command, taken, recorded)
        except OSError as error:
            print("%s: %s can't be run: %s" % (PROG, command[0], error.strerror), file=sys.stderr)
            return 127
        finally:
            for process in loaders:
                process.kill()
                process.wait()
    return 128 - code if code < 0 else code


def read_settings(path):
    """The parsed settings file at `path`, an empty dict when it can't be read (missing, a folder, a FIFO, bytes that
    aren't UTF-8, not JSON, not an object)."""
    try:
        return read_json(path)
    except Failure:
        return {}


def listed(settings, *keys):
    """The list at settings[keys...], or an empty one when a key is missing or the value isn't a list."""
    for key in keys:
        settings = settings.get(key, {}) if isinstance(settings, dict) else {}
    return settings if isinstance(settings, list) else []


def required():
    """[(denyWrite entry, Edit rule or None)] this script needs in the settings, derived from where it is: its scripts
    folder, project.json and project folder under KIT, then what a wrapper (EXTRA_PROTECTED) and project.json's
    sandbox.writeProtected add (a ./<folder> entry needs the rule Edit(/<folder>/**); any other entry has none). Each
    entry once. project.json can add to this; nothing in it removes any."""
    kit = os.path.basename(KIT)
    pairs = [("./%s/scripts" % kit, "Edit(/%s/scripts/**)" % kit), ("./%s/project.json" % kit, "Edit(/%s/project.json)" % kit),
             ("./%s/project" % kit, "Edit(/%s/project/**)" % kit)]
    if SCRIPT and SCRIPT.startswith(REPO_FOLDER + "/"):
        installed = os.path.dirname(SCRIPT_FOLDER)
        pairs = [("./%s/project.json" % kit, "Edit(/%s/project.json)" % kit),
                 (installed, "Edit(/%s/**)" % installed)]
    pairs += [(entry, "Edit(/%s)" % entry[2:] if entry.startswith("./") and
               os.path.isfile(os.path.join(os.path.dirname(KIT), entry[2:])) else
               "Edit(/%s/**)" % entry[2:] if entry.startswith("./") else None)
              for entry in list(EXTRA_PROTECTED) + list(WRITE_PROTECTED)]
    found = {}
    for entry, rule in pairs:
        found.setdefault(entry, rule)  # the first rule an entry gets stays: the derived one, not a project.json repeat
    return list(found.items())


def command_paths():
    """Each path a listed command names, once: a word with a / in it or a script's suffix, never a flag, the
    placeholder or an absolute path (outside the checkout), without a leading ./."""
    found = []
    for entry in COMMANDS:
        for word in entry:
            if word.startswith(("-", "/")) or word == PLACEHOLDER or not (
                    "/" in word or SCRIPT_SUFFIX.fullmatch(word)):
                continue
            path = word[2:] if word.startswith("./") else word
            if path not in found:
                found.append(path)
    return found


def protection_refusal():
    """None when the settings file of the checkout holding KIT (SETTINGS, fixed: project.json never names it) lists
    every required() entry in sandbox.filesystem.denyWrite and its Edit rule in permissions.deny, has a write-protected
    folder (its ./<folder> entry and Edit(/<folder>/**) rule) above every command_paths() path, and has
    sandbox.enabled and sandbox.failIfUnavailable true; else the text of the refusal, naming each missing one. Never
    skipped, whatever project.json holds. An entry counts only as that exact string, an element of that list."""
    if readonly_worker_files():
        return None
    settings = read_settings(os.path.join(os.path.dirname(KIT), SETTINGS))
    sandbox = settings.get("sandbox")
    denied, rules = listed(settings, "sandbox", "filesystem", "denyWrite"), listed(settings, "permissions", "deny")
    local_file = ".claude/settings.local.json"
    if "./" + local_file in denied and "Edit(/" + local_file + ")" in rules:
        path = os.path.join(os.path.dirname(KIT), local_file)
        if os.path.lexists(path):
            if os.path.realpath(path) != path or not os.path.isfile(path):
                return "refused: invalid " + local_file
            local = read_settings(path)
            local_sandbox = local.get("sandbox", {})
            if not isinstance(local_sandbox, dict) or any(local_sandbox.get(key, True) is not True
                    for key in ("enabled", "failIfUnavailable")):
                return "refused: sandbox disabled in " + local_file
            denied = denied + listed(local, "sandbox", "filesystem", "denyWrite")
            rules = rules + listed(local, "permissions", "deny")
    pairs = required()
    if SCRIPT and SCRIPT.startswith(REPO_FOLDER + "/"):
        pairs.append(("./" + SCRIPT, "Edit(/" + SCRIPT + ")"))
    missing = ["%s in sandbox.filesystem.denyWrite" % entry for entry, rule in pairs if entry not in denied]
    missing += ["%s in permissions.deny" % rule for entry, rule in pairs if rule and rule not in rules]
    for path in command_paths():
        folders = ["/".join(path.split("/")[:count]) for count in range(1, len(path.split("/")))]
        if not ("./" + path in denied and "Edit(/%s)" % path in rules) and not any(
                "./" + folder in denied and "Edit(/%s/**)" % folder in rules for folder in folders):
            missing.append("%s under no folder in sandbox.filesystem.denyWrite and permissions.deny" % path)
    missing += ["true in sandbox." + key for key in ("enabled", "failIfUnavailable")
                if not (isinstance(sandbox, dict) and sandbox.get(key) is True)]
    if not missing:
        return None
    return "refused: %s lacks the write protection for the scripts that run outside the sandbox; missing: %s" % (
        SETTINGS, "; ".join(missing))


def readonly_worker_files():
    """Verify kernel-enforced permissions for the registered worker's executable inputs."""
    if SCRIPT_FOLDER != "/run/process-kit/scripts" or KIT != "/workspace/.process":
        return False
    project = "/workspace"
    names = {KIT + "/project.json", "/run/process-kit", SCRIPT_FOLDER}
    if SCRIPT:
        names.add(os.path.join(project if SCRIPT.startswith(REPO_FOLDER + "/") else KIT, script_name(SCRIPT)))
    names.update(os.path.join(project, name) for name in command_paths())
    for entry in list(EXTRA_PROTECTED) + list(WRITE_PROTECTED):
        if entry.startswith("./"):
            name = os.path.join(project, entry[2:])
            if name == project + "/.claude/settings.local.json" and not os.path.lexists(name):
                continue
            names.add(name)
    try:
        return all(os.path.realpath(name) == name and os.statvfs(name).f_flag & os.ST_RDONLY for name in names)
    except OSError:
        return False


def through_lock(command, wait, load):
    """Runs, in place of this process, the machine-wide heavy-lock (HEAVY_LOCK, in this script's kit folder) with
    --wait `wait`, then this script's own arguments: --wait `wait`, --load when `load`, and `command`. heavy-lock runs
    heavyRuns.wrapper, which runs this script again inside the lock with HOLDER_VARIABLE set and the held slot open (holds_lock)."""
    lock = os.path.join(SCRIPT_FOLDER, LOCK_SCRIPT)
    os.execve(lock, [lock, "--wait", str(wait), "--wait", str(wait)] + (["--load"] if load else []) + list(command),
              lock_environment())


def user_home():
    """The account's home folder from the account database, never $HOME or ~, which the caller controls."""
    return pwd.getpwuid(os.getuid()).pw_dir


def lock_environment():
    """The environment heavy-lock is given: this process's, without HOLDER_VARIABLE (only heavy-lock sets it, for the
    run inside it) and with SETTINGS_VARIABLE set to the account's own <home>/.config/director. This script runs outside
    the sandbox, so a settings folder the caller chose (the variable, or HOME for the default) could name any lock
    folder and the capacity; the sandbox can't write the real home's .config."""
    found = {name: value for name, value in os.environ.items() if name != HOLDER_VARIABLE}
    found[SETTINGS_VARIABLE] = os.path.join(user_home(), ".config", "director")
    return found


def lock_folder():
    """heavy-lock's lock folder, worked out as heavy-lock works it out (heavy-lock.py's own functions, run from the
    kit's scripts folder, never imported, so no bytecode is read) from the kit's project.json and the machine settings
    in the account's own <home>/.config/director, never the caller's folder; None when they can't be used."""
    lock = lock_module()
    if lock is None:
        return None
    settings = dict(os.environ, **{SETTINGS_VARIABLE: os.path.join(user_home(), ".config", "director")})
    try:
        return lock.lock_path(lock.load_project(), lock.load_settings(settings))
    except lock.Failure:
        return None


@functools.lru_cache(maxsize=1)
def lock_module():
    """Load protected admission code once per wrapper process, preserving its interpreter discovery cache.
    Slot records, settings and native process proofs are still read afresh for each validation.
    """
    path = os.path.join(SCRIPT_FOLDER, LOCK_SCRIPT + ".py")
    lock = types.ModuleType("heavy_lock")
    lock.__file__ = path
    try:
        with open(path, encoding="utf-8") as f:
            exec(compile(f.read(), path, "exec"), lock.__dict__)
    except (OSError, SyntaxError):
        return None
    return lock


def is_ancestor(pid):
    """Whether process `pid` (never 1) is a parent, grandparent and so on of this process, read from the system's
    native process records, one parent at a time. Unavailable or malformed inspection and a walk beyond MAX_STEPS
    end in False. Never execute ps, which a macOS sandbox cannot run, or trust a caller-selected identity source."""
    found = os.getppid()
    lock = lock_module()
    for _ in range(MAX_STEPS):
        if not isinstance(found, int) or found <= 1:
            return False
        if found == pid:
            return True
        if lock is None:
            return False
        try:
            found = lock.native_process_info(found)[0]
        except (OSError, ValueError, IndexError, TypeError, OverflowError, lock.Failure):
            return False
    return False


def holds_lock():
    """Whether this process runs inside the lock heavy-lock holds. HOLDER_VARIABLE is "<descriptor>:<pid>:<slot file>"
    and all of these hold: the slot file is a slot of heavy-lock's lock folder (lock_folder); this process's descriptor
    is that same file; its own flock succeeds only when it is the open file description that holds the slot (another
    open of the file, which this tries first, takes a free slot, or finds it held by that description, and a flock from
    any other description then fails); the slot's record names the pid; and the pid is an ancestor of this process
    (is_ancestor). The issuer's native broker must have launched the exact isolated admission entry, and the kernel
    must identify this slot as open in that direct admission child (proves_launch). Admission pins the account's
    policy before acquiring the slot. Caller-created records/descriptors or unrelated brokers do not establish this
    binding. A number of more than 10 digits (PROOF), a nonregular slot, or an undecodable record is no proof.
    Opening a claimed slot never waits for a FIFO writer. Authenticate the issuer before reading its record.
    The slot this opens is closed again."""
    return holds_proof(os.environ.get(HOLDER_VARIABLE, ""))


def holds_proof(value):
    """Apply the unchanged native holder proof to one claimed inherited slot."""
    match = PROOF.fullmatch(value)
    if not match:
        return False
    number, pid, path = int(match[1]), int(match[2]), match[3]
    if os.path.dirname(path) != lock_folder() or not SLOT_NAME.fullmatch(os.path.basename(path)):
        return False
    try:
        fresh = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return False
    try:
        opened = os.fstat(fresh)
        if not stat.S_ISREG(opened.st_mode):
            return False
        inherited = os.fstat(number)
        if (inherited.st_dev, inherited.st_ino) != (opened.st_dev, opened.st_ino):
            return False
        try:
            fcntl.flock(fresh, fcntl.LOCK_EX | fcntl.LOCK_NB)  # a free slot is taken here, so the next flock fails
        except BlockingIOError:
            pass  # held: only the holder's own open file description gets the next flock
        fcntl.flock(number, fcntl.LOCK_EX | fcntl.LOCK_NB)  # a BlockingIOError: it is another description
        if not is_ancestor(pid):
            return False
        issuer = lock_module()
        if issuer is None or not issuer.proves_launch(pid, number, inherited):
            return False
        record = json.loads(os.pread(number, inherited.st_size, 0))
        return record["pid"] == pid
    except (OSError, OverflowError, ValueError, KeyError, TypeError, RecursionError):
        return False
    finally:
        os.close(fresh)


@contextlib.contextmanager
def inherited_slots(load=False):
    """Retain every issuer-authenticated slot without taking a second pool or rewriting its record."""
    first = os.environ.get(HOLDER_VARIABLE, "")
    opened = []
    try:
        if not holds_proof(first):
            raise Failure("authenticated outer slot proof is unavailable")
        match = PROOF.fullmatch(first)
        number, pid = int(match[1]), int(match[2])
        found = os.fstat(number)
        record = json.loads(os.pread(number, found.st_size, 0))
        proofs = record.get("holders", [first])
        if not isinstance(proofs, list) or not proofs or proofs[0] != first:
            raise Failure("authenticated outer slot collection is invalid")
        seen, names = set(), set()
        for proof in proofs:
            if not isinstance(proof, str) or not holds_proof(proof):
                raise Failure("authenticated outer slot collection is invalid")
            part = PROOF.fullmatch(proof)
            descriptor = int(part[1])
            vnode = os.fstat(descriptor)
            identity = vnode.st_dev, vnode.st_ino
            if int(part[2]) != pid or identity in seen:
                raise Failure("authenticated outer slot collection is invalid")
            seen.add(identity)
            names.add(os.path.basename(part[3]))
            opened.append(os.fdopen(descriptor, "r+", closefd=False))
        issuer = lock_module()
        try:
            expected = issuer.expected_slots(pid, require_load=load) if issuer is not None else None
        except (OSError, ValueError, getattr(issuer, "Failure", Failure)):
            raise Failure("authenticated outer slot collection is not complete for the issuer policy or load grant")
        if issuer is None or (names != expected if expected is not None else len(proofs) != 1):
            raise Failure("authenticated outer slot collection is not complete for the issuer policy")
        yield opened
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as error:
        raise Failure("authenticated outer slot collection can't be read: %s" % type(error).__name__)
    finally:
        for held in opened:
            held.close()


def use_pool(name, prog=None):
    """None after giving this process, and so the command it runs and the heavy-lock it runs through, exactly the
    variables codex.environment holds, over the caller's and with the lock pool re-derived from them; else the one line,
    led by `prog` (default PROG, the caller's own name), that refuses `name`, which isn't the reviewer's pool."""
    global POOL, LOCK_NAME
    reviewer = [value for value in POOLS if value]
    if name not in reviewer:
        return "%s: --pool must name the reviewer's pool (%s)" % (prog or PROG, ", ".join(reviewer) or "none is configured")
    os.environ.update(REVIEWER_ENV)
    POOL = os.environ.get(POOL_VARIABLE)
    LOCK_NAME = pool_lock_name(POOL)
    return None


def use_port_offset(value, pool, prog=None):
    """None after giving this process, and so the command it runs, the project script's port-offset variable set to
    `value`; else the one line, led by `prog` (default PROG), that refuses it. `value` is a whole number from 0 to the
    project's largest, and with a --pool `pool`, from the reviewer's lowest."""
    try:
        setting = hooks().get("PORT_OFFSET")
    except Failure as error:
        return "%s: %s" % (prog or PROG, error)
    if not setting:
        return "%s: --port-offset is not configured (the project script names no PORT_OFFSET)" % (prog or PROG)
    variable, largest, reviewer_from = setting
    low = reviewer_from if pool is not None else 0
    if not (re.fullmatch("[0-9]{1,%d}" % len(str(largest)), value) and low <= int(value) <= largest):
        return "%s: --port-offset must be a whole number from %d to %d%s" % (
            prog or PROG, low, largest, " with --pool " + pool if pool is not None else "")
    os.environ[variable] = value
    for name, base in (hooks().get("PORT_BASES") or {}).items():  # the explicit ports the offset's own value must beat
        os.environ[name] = str(base + int(value))
    return None


def ports(offset):
    """The ports a run at port offset `offset` keeps, one per PORT_BASES variable of the project script, in its order:
    the variable's value in this process's environment when it is a whole number (what the command then uses), else
    its base plus `offset`; [] when the project script names none or can't be loaded."""
    try:
        bases = hook("PORT_BASES")
    except Failure:
        return []
    found = []
    for name, base in (bases or {}).items():
        value = os.environ.get(name, "")
        found.append(int(value) if SECONDS.fullmatch(value) else base + offset)
    return found


def run_offset():
    """The port offset the command runs with: the project script's PORT_OFFSET variable as this process has it (set by
    --port-offset, else the caller's), 0 when it is unset, not a whole number or not configured."""
    try:
        setting = hook("PORT_OFFSET")
    except Failure:
        return 0
    value = os.environ.get(setting[0], "") if setting else ""
    return int(value) if SECONDS.fullmatch(value) else 0


CLAUDE_VERSIONS = os.path.join(".local", "share", "claude", "versions")  # Claude Code's binaries, in the account home
CODEX_ROOT = None  # a caller's (or a test's) Codex install folder, a path or a list of them, replacing CODEX_ROOTS
CODEX_ROOTS = {"darwin": ("/opt/homebrew/Caskroom/codex", "/usr/local/Caskroom/codex")}  # by sys.platform: <version>/bin/<file>
WRAPPER_SCRIPT = os.path.basename(__file__)  # this file's name, which both shell scripts run as the wrapper
TEST_SLOT_SCRIPT = "test_slot.py"  # test-slot's Python file, which forks this wrapper on a heavy run
WRAPPER_FLAGS = ["-I", "-B", "-X"]  # the interpreter flags both run it with, before pycache_prefix=/nonexistent/...


def account_home():
    """This user's home folder from the account database, never an environment value."""
    return pwd.getpwuid(os.getuid()).pw_dir


def codex_roots():
    """The real paths of the folders Codex is installed under on this platform: CODEX_ROOT when a caller set it, else
    CODEX_ROOTS' entries for sys.platform. Never taken from the environment, which an agent could set."""
    chosen = globals()["CODEX_ROOT"]
    if chosen is None:
        chosen = CODEX_ROOTS.get(sys.platform, ())
    return {os.path.realpath(path) for path in ([chosen] if isinstance(chosen, str) else chosen)}


def system_protected(path):
    """Whether `path` and every folder above it belong to root and can't be written by group or others, so no process
    of this account can place or replace a file there."""
    path = os.path.realpath(path)
    while True:
        try:
            info = os.stat(path)
        except OSError:
            return False
        if info.st_uid != 0 or info.st_mode & 0o022:
            return False
        parent = os.path.dirname(path)
        if parent == path:
            return True
        path = parent


def discovered_codex_folders():
    """The real folders of the `codex` executables found along PATH that system_protected() holds: an install in any
    location the machine keeps out of the account's reach (a package manager's system folder, say) counts as Codex,
    while one an agent could have written (its own PATH entry, a user-owned folder) is never trusted."""
    found = set()
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        candidate = os.path.join(entry or ".", "codex")
        if os.path.isabs(candidate) and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            folder = os.path.dirname(os.path.realpath(candidate))
            if system_protected(folder):
                found.add(folder)
    return found


def session_binary(executable, home):
    """Whether the kernel executable `executable` is a session binary: a file directly in `home`'s CLAUDE_VERSIONS
    (Claude Code), in a <version>/bin folder of one of codex_roots(), or in a folder discovered_codex_folders() names
    (Codex), none of them writable from the agent sandbox."""
    folder = os.path.dirname(os.path.realpath(executable))
    if folder == os.path.realpath(os.path.join(home, CLAUDE_VERSIONS)):
        return True
    if os.path.basename(folder) == "bin" and os.path.dirname(os.path.dirname(folder)) in codex_roots():
        return True
    return os.path.basename(executable) == "codex" and folder in discovered_codex_folders()


def runs_script(lock, process, name):
    """Whether heavy-lock's native_process record `process` is a trusted interpreter running -I -B -X
    pycache_prefix=/nonexistent/<cache> <folder>/`name`, as the kit's shell scripts start this wrapper (WRAPPER_SCRIPT)
    and test-slot (TEST_SLOT_SCRIPT)."""
    executable, argv = process[0], process[1]
    return (len(argv) > 5 and argv[1:4] == WRAPPER_FLAGS and argv[4].startswith("pycache_prefix=/nonexistent/")
            and os.path.basename(argv[5]) == name and os.path.isabs(argv[5])
            and os.path.realpath(argv[5]) in trusted_scripts() and executable in lock.trusted_interpreters(executable))


def trusted_scripts():
    """The real paths of the write-protected files a run's wrapper and test-slot steps may run: this file (at the
    path it was loaded from, an old-path wrapper's included), the kit's copy of it and the kit's test-slot file. A
    same-named file elsewhere, which a caller's PATH could make an admission's python3 run, is none of them."""
    scripts = SCRIPT_FOLDER
    return {os.path.realpath(path) for path in (__file__, os.path.join(scripts, WRAPPER_SCRIPT),
                                                 os.path.join(scripts, TEST_SLOT_SCRIPT))}


def session_of(pid, home, lock):
    """(pid, kernel start time, kernel executable) of the nearest kernel ancestor of `pid` whose executable is a
    session binary; None when the walk reaches pid 1 first. Inspection errors propagate."""
    current = lock.native_process_info(pid)[0]
    while current > 1:
        process = lock.native_process(current)
        if session_binary(process[0], home):
            lifetime = process[3]
            return current, list(lifetime) if isinstance(lifetime, tuple) else [lifetime], process[0]
        current = process[2]
    return None


def admission(lock, pid):
    """Whether `pid` is a heavy-lock admission: heavy-lock's native_launch proves its broker and exact invocation."""
    return bool(lock.native_launch(pid, os.path.realpath(lock.__file__), lock.ADMISSION, "heavy-lock"))


def launcher_admission(lock, launcher, child):
    if admission(lock, launcher):
        return launcher
    if not sys.platform.startswith("linux"):
        return None
    keeper = lock.native_process(launcher)
    parent = keeper[2]
    if not admission(lock, parent):
        return None
    issuer = lock.native_process(parent)
    if (keeper[:2] != issuer[:2] or os.getsid(launcher) != launcher
            or os.getsid(child) != launcher or os.getpgid(child) != child):
        return None
    # An arbitrary reparented descendant has the keeper as its parent too.
    # Only the native handle of the original child can authorize this link.
    descriptors = "/proc/%d/fd" % launcher
    for descriptor in os.listdir(descriptors):
        try:
            if os.readlink(os.path.join(descriptors, descriptor)) != "anon_inode:[pidfd]":
                continue
            with open("/proc/%d/fdinfo/%s" % (launcher, descriptor)) as source:
                if any(line.split() == ["Pid:", str(child)] for line in source):
                    if lock.native_process_info(launcher)[:2] == (parent, keeper[3]):
                        return parent
        except FileNotFoundError:
            continue
    return None


def kernel_owner(pid, home=None):
    """The session `pid` runs in (session_of), None when it can't be read."""
    lock = lock_module()
    if lock is None:
        return None
    try:
        return session_of(pid, home or account_home(), lock)
    except (OSError, ValueError, IndexError, TypeError, OverflowError, KeyError, lock.Failure):
        return None


def run_owner(group, home=None):
    """The owning session of the heavy-lock run whose process group is `group`, from the kernel process table only
. The run must have a supported shape, each link a kernel parent: a heavy-lock admission (admission) ->
    this wrapper (runs_script WRAPPER_SCRIPT) -> `group`'s leader, which leads its own group; or the same with
    test-slot (runs_script TEST_SLOT_SCRIPT) between the admission and the wrapper. The admission runs the shell
    script that execs test-slot, which forks the wrapper, or execs it in place inside a slot the outer run already
    holds. The owner is then the nearest session binary above the admission (session_of). A wrapper a run's payload
    starts or execs into has a parent that is neither an admission nor test-slot under one. None when any of that
    doesn't hold or can't be read; no environment value or ledger entry takes part."""
    lock = lock_module()
    if lock is None:
        return None
    try:
        if os.getpgid(group) != group:
            return None
        wrapper_pid = lock.native_process_info(group)[0]
        wrapper = lock.native_process(wrapper_pid)
        if not runs_script(lock, wrapper, WRAPPER_SCRIPT):
            return None
        launcher = launcher_admission(lock, wrapper[2], wrapper_pid)
        if launcher is None:
            slot = lock.native_process(wrapper[2])
            if not runs_script(lock, slot, TEST_SLOT_SCRIPT):
                return None
            launcher = launcher_admission(lock, slot[2], wrapper[2])
            if launcher is None:
                return None
        return session_of(launcher, home or account_home(), lock)
    except (OSError, ValueError, IndexError, TypeError, OverflowError, KeyError, lock.Failure):
        return None


def start_time(pid):
    """Process `pid`'s kernel start time as [seconds, microseconds] ([ticks] on Linux), read natively by heavy-lock's
    native_process_info (ps can't run in a macOS sandbox); None when it is gone, a zombie or can't be read."""
    lock = lock_module()
    if lock is None:
        return None
    try:
        _, lifetime, zombie = lock.native_process_info(pid)
    except (OSError, ValueError, IndexError, TypeError, OverflowError, lock.Failure):
        return None
    if zombie:
        return None
    return list(lifetime) if isinstance(lifetime, tuple) else [lifetime]


def held_slot(folder, held, holder, outer):
    """(name, path, the pid its record names) of the held slot file `held` (slot-<k>, or heavy-lock's reviewer-1):
    with `outer`, the slot file of the proof heavy-lock gave (HOLDER_VARIABLE), in heavy-lock's own folder, whose
    record names heavy-lock's process (the proof's pid) and is never rewritten; else the slot file in `folder`,
    LOCK_DIR's open descriptor, that is the same file, whose record names `holder`. A Failure when none is."""
    found = os.fstat(held.fileno())
    if outer:
        proof = PROOF.fullmatch(os.environ.get(HOLDER_VARIABLE, ""))
        if not proof or not SLOT_NAME.fullmatch(os.path.basename(proof[3])):
            raise Failure("the outer slot proof names no slot file")
        try:
            other = os.stat(proof[3], follow_symlinks=False)
        except OSError as error:
            raise Failure("the outer slot %s can't be read: %s" % (proof[3], error.strerror))
        if (other.st_dev, other.st_ino) != (found.st_dev, found.st_ino):
            raise Failure("the outer slot %s isn't the slot file this run holds" % proof[3])
        return os.path.basename(proof[3]), proof[3], int(proof[2])
    for number in range(1, SLOTS + 1):
        try:
            other = os.stat("slot-%d" % number, dir_fd=folder, follow_symlinks=False)
        except OSError:
            continue
        if (other.st_dev, other.st_ino) == (found.st_dev, found.st_ino):
            return "slot-%d" % number, os.path.join(lock_path(), "slot-%d" % number), holder
    raise Failure("the held slot file isn't a slot of %s" % lock_path())


def write_entry(group, holder, taken, command, kept, outer=False):
    """Writes the run ledger's entry for the command's process `group` (its leader's ID) to RUNS/<group>.json in
    LOCK_DIR, replacing an earlier run's entry for the same number: this session, the leader, the holder (the pid the
    slot's record names: `holder`, this process, or with `outer` heavy-lock's), the group, the first held slot of
    `taken` (its name, path, identity [st_dev, st_ino] and the descriptor the run holds it on), whether it is `outer`,
    the ports `kept`, the recorded `command` and the leader's start time. RUNS is made mode 0700 and checked as
    LOCK_DIR is; the entry is opened with O_NOFOLLOW in it and checked as a slot file is. A Failure (or OSError) when
    it can't be written."""
    folder = lock_dir()
    try:
        slot, slot_path, holder = held_slot(folder, taken[0], holder, outer)
        identity = os.fstat(taken[0].fileno())
        try:
            os.mkdir(RUNS, 0o700, dir_fd=folder)
        except FileExistsError:
            pass  # an earlier run made it; check_private below checks its type, owner and mode
        runs = os.open(RUNS, FOLDER_FLAGS, dir_fd=folder)
        try:
            check_private(os.fstat(runs), os.path.join(lock_path(), RUNS))
            path = os.path.join(lock_path(), RUNS, "%d.json" % group)
            descriptor = os.open("%d.json" % group, LEDGER_FLAGS, 0o600, dir_fd=runs)
            try:
                check_slot(os.fstat(descriptor), path)
            except BaseException:
                os.close(descriptor)
                raise
            with os.fdopen(descriptor, "w") as f:
                f.truncate(0)
                f.write(json.dumps({"session": session(), "pid": group, "holder": holder, "group": group,
                                    "slot": slot, "path": slot_path, "file": [identity.st_dev, identity.st_ino],
                                    "descriptor": taken[0].fileno(), "outer": bool(outer), "ports": kept,
                                    "command": list(command), "started": start_time(group)}))
        finally:
            os.close(runs)
    finally:
        os.close(folder)


def valid_entry(entry, group):
    """Whether `entry` is a ledger entry for `group` as write_entry writes one."""
    if not isinstance(entry, dict) or not isinstance(entry.get("session"), str) or entry.get("group") != group:
        return False
    started, kept, identity = entry.get("started"), entry.get("ports"), entry.get("file")
    return (whole(entry.get("pid"), 1) and whole(entry.get("holder"), 1) and whole(entry["group"], 2)
            and isinstance(entry.get("slot"), str) and bool(SLOT_NAME.fullmatch(entry["slot"]))
            and isinstance(entry.get("path"), str) and os.path.isabs(entry["path"])
            and isinstance(identity, list) and len(identity) == 2 and all(whole(part, 0) for part in identity)
            and whole(entry.get("descriptor"), 0) and isinstance(entry.get("outer"), bool)
            and isinstance(kept, list) and all(whole(port, 0) for port in kept)
            and (started is None or isinstance(started, list) and all(whole(part, 0) for part in started)))


def read_entry(folder, group):
    """(the entry's modification time, the entry) for `group` in the run ledger of the lock folder `folder`,
    else None: when the folder or its RUNS isn't a private folder of this user's, the entry isn't this user's only
    ordinary file of that name, or isn't a valid entry."""
    try:
        check_private(os.lstat(folder), folder)
        runs = os.open(os.path.join(folder, RUNS), FOLDER_FLAGS)
        try:
            check_private(os.fstat(runs), os.path.join(folder, RUNS))
            descriptor = os.open("%d.json" % group, READ_FLAGS, dir_fd=runs)
        finally:
            os.close(runs)
        with os.fdopen(descriptor, "rb") as f:
            found = os.fstat(f.fileno())
            check_slot(found, os.path.join(folder, RUNS, "%d.json" % group))
            entry = json.loads(f.read())
    except (OSError, Failure, ValueError, RecursionError):
        return None
    return (found.st_mtime, entry) if valid_entry(entry, group) else None


def find_entry(group):
    """The newest run-ledger entry for `group` in LOCK_DIR and the pool lock folders beside it, else None. Entries are
    never expired; one is replaced only when a later run records the same group."""
    here = lock_path()
    folders = [here] + [os.path.join(os.path.dirname(here), pool_lock_name(value)) for value in POOLS]
    found = [entry for entry in (read_entry(folder, group) for folder in dict.fromkeys(folders)) if entry]
    return max(found, key=lambda entry: entry[0])[1] if found else None


def holds_slot(entry):
    """Whether the run of `entry` still holds its slot: the slot file at entry["path"] is still the file the run held
    (entry["file"]), it is flocked, and its record names the run's holder and the run's group; or, for heavy-lock's
    own slot (entry["outer"]), whose record names no group and which heavy-lock's release() empties once the workload
    leader has exited though a member of G may keep the flock, the record names the run's holder or is empty. Another
    run that took the slot file since (its record names another holder) doesn't count. This alone never authorizes a
    signal: owns() also needs a live member of G holding this file on the run's descriptor."""
    try:
        descriptor = os.open(entry["path"], READ_FLAGS)
    except OSError:
        return False
    try:
        found = os.fstat(descriptor)
        if not stat.S_ISREG(found.st_mode) or [found.st_dev, found.st_ino] != entry["file"]:
            return False
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return False  # free: no one holds it (closing the descriptor drops this flock at once)
        except BlockingIOError:
            pass  # held by someone: the record below tells whether that holder is this run
        text = os.pread(descriptor, found.st_size, 0)
        if entry["outer"] and not text:
            return True  # heavy-lock's release() emptied it, and a process of the run still holds the flock
        record = json.loads(text)
        return isinstance(record, dict) and record.get("pid") == entry["holder"] and (
            entry["outer"] or record.get("group") == entry["group"])
    except (OSError, ValueError, RecursionError):
        return False
    finally:
        os.close(descriptor)


def members(group):
    """[(pid, live)] for each process in process group `group`, live False for a zombie (or one gone since it was
    listed), True for one whose state can't be read; None when the group can't be listed. Read from PROC where it is a
    folder (Linux's stat files: the state, then the parent, then the group), else Darwin's libproc, as heavy-lock's
    native inspection reads it."""
    if os.path.isdir(PROC):
        found = []
        try:
            names = os.listdir(PROC)
        except OSError:
            return None
        for name in names:
            if not name.isdigit():
                continue
            try:
                with open(os.path.join(PROC, name, "stat"), "rb") as f:
                    fields = f.read().rpartition(b") ")[2].split()  # comm may hold spaces and parentheses
                if int(fields[2]) == group:
                    found.append((int(name), fields[0] != b"Z"))
            except (OSError, ValueError, IndexError):
                continue  # gone since it was listed, or not a process's stat
        return found
    lock = lock_module()
    if sys.platform != "darwin" or lock is None:
        return None
    import ctypes
    try:
        lib = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
        size = lib.proc_listpids(2, group, None, 0)  # PROC_PGRP_ONLY, as heavy-lock's ended_group lists a group
        if size < 0:
            return None
        data = (ctypes.c_int * (size // ctypes.sizeof(ctypes.c_int) + 16))()
        count = lib.proc_listpids(2, group, data, ctypes.sizeof(data))
        if count < 0:
            return None
    except OSError:
        return None
    found = []
    for pid in data[:count // ctypes.sizeof(ctypes.c_int)]:
        if pid <= 0:
            continue
        try:
            found.append((pid, not lock.native_process_info(pid)[2]))
        except ProcessLookupError:
            found.append((pid, False))  # Darwin answers ESRCH for a zombie as for a process reaped since
        except (OSError, ValueError, IndexError, TypeError, OverflowError, lock.Failure):
            found.append((pid, True))  # can't be read: counted live, so nothing is taken as ended unproven
    return found


def group_alive(group):
    """Whether a live process is in process group `group`: the kernel's probe (os.killpg 0) finds the group, or denies
    it, and the group holds a member that isn't a zombie (members); a group only zombies are left in has ended, on
    Linux, whose probe finds it, as on Darwin, whose probe is denied. A group whose members can't be listed counts as
    alive when the probe found it."""
    try:
        os.killpg(group, 0)
        denied = False
    except ProcessLookupError:
        return False
    except PermissionError:
        denied = True
    found = members(group)
    if found is None:
        return True
    if not found:
        return not denied
    return any(live for _, live in found)


def leader_in_group(entry):
    """Whether the run's leader entry["pid"] is a live process (not a zombie) in its group."""
    try:
        if os.getpgid(entry["pid"]) != entry["group"]:
            return False
    except OSError:
        return False
    return start_time(entry["pid"]) is not None


def leads(entry):
    """Whether the run's leader entry["pid"] is alive, in its group and started when the ledger says it did."""
    return entry["started"] is not None and leader_in_group(entry) and start_time(entry["pid"]) == entry["started"]


def member_holds(entry):
    """Whether a live member of the run's group holds the run's slot file open on the descriptor the run held it on
    (entry["descriptor"], entry["file"]), read by heavy-lock's native_process: the evidence that ties a slot hold to
    the group, not to a process that left it while the group number was reused."""
    lock = lock_module()
    if lock is None:
        return False
    for pid, live in members(entry["group"]) or []:
        if not live:
            continue
        try:
            vnode = lock.native_process(pid, entry["descriptor"])[4]
        except (OSError, ValueError, IndexError, TypeError, OverflowError, lock.Failure):
            continue
        if vnode is not None and list(vnode) == entry["file"]:
            return True
    return False


def owns(entry):
    """Whether the live group of `entry` is the run's: in every case the run holds its slot (holds_slot) and a live
    member of the group holds that slot file on the run's descriptor (member_holds), since the ledger is writable from
    the sandbox and a leader's real pid and start time alone could be forged into it; and a live leader in the group
    must also have the entry's start time (a live leader with another start time never is)."""
    if leader_in_group(entry) and not leads(entry):
        return False
    return holds_slot(entry) and member_holds(entry)


def stopped(entry):
    """Whether the run of `entry` has ended: no live process is in its group and it doesn't hold its slot."""
    return not group_alive(entry["group"]) and not holds_slot(entry)


def stop_wait(entry):
    """Whether the run of `entry` has ended within STOP_WAIT seconds, checked every STOP_POLL seconds."""
    end = time.monotonic() + STOP_WAIT
    while not stopped(entry):
        if time.monotonic() >= end:
            return False
        time.sleep(STOP_POLL)
    return True


def signal_run(entry, number):
    """(sent, refusal) for signal `number` to the run's process group, checked immediately before the os.killpg: a
    group the liveness check finds gone (group_alive) is never signaled, so a number reused after that check gets
    nothing: (False, None); a live group whose ownership can't be verified at that moment (owns) gets nothing and is
    refused: (False, the line); else it is signaled, (True, None), or, when this process may not signal it (a
    sandbox lets a command signal only the processes it started), (False, the line naming the error). A group gone by
    the signal itself (or left only to zombies) is (True, None)."""
    group = entry["group"]
    if not group_alive(group):
        return False, None
    if not owns(entry):
        return False, "%s: refused: group %d can't be verified as this session's %s run" % (PROG, group, PROG)
    try:
        os.killpg(group, number)
    except ProcessLookupError:
        pass  # gone already: nothing is left to signal
    except PermissionError as error:
        if group_alive(group):
            return False, "%s: refused: can't signal group %d (%s); run stop outside the sandbox" % (PROG, group,
                                                                                                   error.strerror)
    return True, None


def still(entry, killed):
    """The line that reports a run still there after the wait (after SIGKILL when `killed`): the slot it holds, or
    that only its group is left, and the ports it keeps."""
    kept = ", ".join(str(port) for port in entry["ports"]) or "none recorded"
    state = ("still holds %s" if holds_slot(entry) else "still running, %s released") % entry["slot"]
    when = "%d s after SIGKILL" % STOP_WAIT if killed else "after %d s" % STOP_WAIT
    return "%s: group %d %s %s; ports kept: %s" % (PROG, entry["group"], state, when, kept)


def stop(args):
    """The exit code of `stop [--kill] <G>`, which never takes a slot, runs no command and never goes through
    heavy-lock. The run is the newest run-ledger entry for G (find_entry). Exit 2, signaling nothing, with one line
    on stderr: bad arguments (STOP_USAGE), no entry, a live run whose kernel owner (run_owner) isn't the caller's
    (kernel_owner) or can't be read, checked after the ended check (the ledger's session decides nothing),
    or a live group that isn't the run's
    (owns: the run's slot hold, held by a live member of G on the run's descriptor, and no live leader in G with
    another start time). A run that has ended (stopped) is `already stopped <G>`, exit 0. Else it gets SIGTERM; once it has
    ended within STOP_WAIT, `stopped <G> (freed <slot>)`, exit 0; else the still line, exit 1, or with --kill, once
    owns holds again, SIGKILL and a second STOP_WAIT: `stopped <G> (freed <slot>, killed)`, exit 0, or the still line
    after SIGKILL, exit 1. Liveness and ownership are checked immediately before each signal (signal_run): a group
    found gone is never signaled, and one whose ownership can't be verified then is refused, exit 2. A signal this
    process may not send (a sandbox's denial) is refused, exit 2, with one line naming the error, and no further
    signal is sent."""
    kill = args[:1] == ["--kill"]
    rest = args[1:] if kill else args
    if len(rest) != 1 or not GROUP_NUMBER.fullmatch(rest[0]) or int(rest[0]) < 2:
        print(STOP_USAGE, file=sys.stderr)
        return 2
    group = int(rest[0])
    if ERROR:
        print("%s: %s" % (PROG, ERROR), file=sys.stderr)
        return 2
    try:
        found = find_entry(group)
    except Failure as error:
        print("%s: %s" % (PROG, error), file=sys.stderr)
        return 2
    if found is None:
        print("%s: refused: no %s run of this user records group %d" % (PROG, PROG, group), file=sys.stderr)
        return 2
    entry = found
    if stopped(entry):
        print("already stopped %d" % group)
        return 0
    owner, caller = run_owner(group), kernel_owner(os.getpid())  # the kernel's; the ledger decides nothing
    if owner is None or caller is None:
        print("%s: refused: group %d can't be verified as this session's %s run" % (PROG, group, PROG),
              file=sys.stderr)
        return 2
    if owner != caller:
        print("%s: refused: group %d is another session's run, not this session's" % (PROG, group), file=sys.stderr)
        return 2
    killed = False
    for number in (signal.SIGTERM, signal.SIGKILL) if kill else (signal.SIGTERM,):
        sent, refusal = signal_run(entry, number)  # liveness and ownership checked again before each signal
        if refusal:
            print(refusal, file=sys.stderr)
            return 2
        killed = killed or sent and number == signal.SIGKILL
        if stop_wait(entry):
            print("stopped %d (freed %s%s)" % (group, entry["slot"], ", killed" if killed else ""))
            return 0
    print(still(entry, killed), file=sys.stderr)
    return 1


def too_long_line(args, environ):
    """The one stderr line refusing the too-long command line `args`: its byte size N and the limit, then at most
    its first 80 characters (cut at the first one that isn't printable) and `...`. The preview is dropped, leaving only
    the size, the limit and `...`, unless every occurrence of every non-empty value of `environ` in the line lies wholly
    inside the size-and-limit text, and no tail of the line before its `...` that reaches past that text starts a value."""
    shown = shlex.join(args)
    required = "command line too long: %d bytes, limit %d bytes" % (len(os.fsencode(shown)), COMMAND_LINE_LIMIT)
    preview = shown[:80]
    for index, character in enumerate(preview):
        if not character.isprintable():
            preview = preview[:index]
            break
    body = required + ": " + preview
    candidate = body + "...\n"
    for value in environ.values():
        if not value:
            continue
        inside = all(index + len(value) <= len(required)
                     for index in range(len(candidate)) if candidate.startswith(value, index))
        if not inside or any(value.startswith(body[index:]) for index in range(len(body))):
            return required + "...\n"
    return candidate


def main(args, lock=False, project_entry=False):
    """The script on `args`; with `lock` (the shell script's), a command that passes every check runs through
    through_lock unless holds_lock, which only the run heavy-lock starts passes."""
    if args[:1] == ["stop"]:
        return stop(args[1:])
    wait = WAIT
    if args[:1] == ["--wait"]:
        if len(args) < 2 or not SECONDS.fullmatch(args[1]):
            args = []
        else:
            wait, args = int(args[1]), args[2:]
    load = args[:1] == ["--load"]
    args = args[1:] if load else args
    pool = None
    if args[:1] == ["--pool"]:
        pool, args = (args[1], args[2:]) if len(args) > 1 else (None, [])
    offset = None
    if args[:1] == ["--port-offset"]:
        offset, args = (args[1], args[2:]) if len(args) > 1 else (None, [])
    while args[:2] == ["dotnet", "test"] and len(args) > 4 and (  # settings.json routes `dotnet test *`: these may end it
            args[-2] == "--pool" and pool is None or args[-2] == "--port-offset" and offset is None):
        if args[-2] == "--pool":
            pool = args[-1]
        else:
            offset = args[-1]
        args = args[:-2]
    if not args or args[0].startswith("-"):
        print(USAGE, file=sys.stderr)
        return 2
    if ERROR:
        print("%s: %s" % (PROG, ERROR), file=sys.stderr)
        return 2
    #: before --pool or --port-offset writes the environment, any settings read, folder or slot.
    if len(os.fsencode(shlex.join(args))) > COMMAND_LINE_LIMIT:
        sys.stderr.write(too_long_line(args, os.environ))
        return 2
    if pool is not None:
        refusal = use_pool(pool)
        if refusal:
            print(refusal, file=sys.stderr)
            return 2
    if offset is not None:
        refusal = use_port_offset(offset, pool)
        if refusal:
            print(refusal, file=sys.stderr)
            return 2
    if SKIPPED:
        print("%s: skipped (not in project.json): %s" % (PROG, ", ".join(SKIPPED)), file=sys.stderr)
    if not heavy(args):
        shown = shlex.join(args)
        print(REFUSED % (shown if shown.isprintable() else repr(shown), allowed()), file=sys.stderr)
        return 2
    refusal = suite_refusal(args, os.environ)  #: before any settings read or slot, as for a command not listed
    if refusal:
        print(refusal, file=sys.stderr)
        return 2
    missing = protection_refusal()
    if missing:
        print("%s: %s" % (PROG, missing), file=sys.stderr)
        return 2
    try:
        check_tools()  # before any slot is touched, as run_group checks again just before it runs the command
    except Failure as error:
        print("%s: %s" % (PROG, error), file=sys.stderr)
        return 2
    outer = lock and holds_lock()
    if lock and not outer:
        if project_entry:
            supervise = hook("supervise_entry")
            if supervise is not None:
                code = supervise(list(args))
                if code is not None:
                    return code
        through_lock(args, wait, load)
    for number in (signal.SIGTERM, signal.SIGHUP):  # run_group kills the command's whole group on the way out
        signal.signal(number, terminated)
    try:
        return run(args, wait, load, outer=True) if outer else run(args, wait, load)
    except (Failure, Refused) as error:
        print(error if isinstance(error, Refused) else "%s: %s" % (PROG, error), file=sys.stderr)
        return 3 if isinstance(error, Refused) else 2
    except KeyboardInterrupt:
        return 128 + signal.SIGINT


def cancel_group(process, graceful):
    """Optionally allow two seconds for project cleanup; always kill and reap the owned group afterward."""
    previous = None
    try:
        if graceful:
            previous = signal.pthread_sigmask(signal.SIG_BLOCK, (signal.SIGINT, signal.SIGTERM, signal.SIGHUP))
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGTERM)
            with contextlib.suppress(subprocess.TimeoutExpired):
                process.wait(timeout=2)
    finally:
        try:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            process.wait()
        finally:
            if previous is not None:
                signal.pthread_sigmask(signal.SIG_SETMASK, previous)


configure()  # the project.json beside KIT's scripts

if __name__ == "__main__":
    args = sys.argv[1:]
    entry = args[:1] == ["--project-entry"]
    sys.exit(main(args[1:] if entry else args, lock=True, project_entry=entry))
