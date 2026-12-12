"""Remove every temporary resource a run registered and prove each one is gone. Run through run-cleanup. This docstring is
the script's only definition.

usage: run-cleanup start | register <kind> <name> --by <who> | finish [--json]

start makes a run: a new run id (UTC YYYYMMDDTHHMMSSZ, `-`, 8 random hexadecimal characters), the folder
$TMPDIR/process/runs/<run id>/ (mode 0700) holding run.json (the run id and its start, as UTC seconds and nanoseconds
from the clock, and as RFC 3339 text) and an empty resources.jsonl. It prints one line, `PROCESS_RUN_ID=<run id>`, for
the loop to export.

register records a resource a loop or shell made itself: the same as run_resources.register(kind, name, by), which
scripts call directly. It needs PROCESS_RUN_ID to name a started run. It prints nothing. The kind must be one of
cleanup.kinds. The name and --by are refused (exit 1, nothing written) when empty, over 512 characters, or holding any
character below U+0020, U+007F, U+2028 or U+2029.

finish removes what the run registered and prints one line per resource. It reads resources.jsonl, keeps the last of
identical (kind, name) pairs and walks them in reverse registration order. A line that isn't a JSON object with the
string fields kind, name, created_by and at is `FAILED unreadable registry line <n>`. For each resource:
  1. A name in cleanup.protected (for a scratch-folder, also its real path) runs no command: `protected <kind> <name>`.
  2. A kind not in cleanup.kinds: `FAILED <kind> <name>: unknown kind`.
  3. The kind's check. Confirmed absent: `already gone <kind> <name>`. Failed: `FAILED <kind> <name>: check failed:
     <why> (log <path>)`, and nothing is removed.
  4. Present: the kind's remove, whatever its outcome (exit 0, another exit, a timeout, a command that can't start),
     always followed by the same check, which decides the line:
       absent after a remove that exited 0: `removed <kind> <name>`;
       absent after a remove that did not exit 0: `removed <kind> <name> (remove failed: <outcome>, log <path>)`, the
         resource is gone but the failed command still counts as a failed call;
       present: `FAILED <kind> <name>: still present after remove: <outcome> (log <path>)`;
       failed: `FAILED <kind> <name>: verification failed after remove: <why> (log <path>)`.
After the resources, discovery (cleanup.discover) lists the names a kind's list command prints; each name that fully
matches one of the kind's patterns (re.fullmatch) and is not registered in this run gets its creation time from the
kind's created command, which prints one RFC 3339 line: YYYY-MM-DDTHH:MM:SS, an optional fraction of 1 to 9 digits, then
Z or a numeric offset (+ or -, hours 00 to 23, minutes 00 to 59). A time without a fraction is an exact second. No precision is dropped: each time becomes an exact
pair (UTC epoch seconds, nanoseconds) and the name counts when its pair is strictly greater than the run's start
(equal is not after). Such a name prints `unregistered <kind> <name>`; it is never checked or removed. A list or
created command that can't start, exits non-zero, times out, prints the wrong shape or (a list) prints more than 1 MiB prints `FAILED discover <kind>:
<reason> (log <path>)`.

Inputs. ../project.json, beside this file's real path, is the only source of project values; no repository, branch,
tracker, status or field value is read. PROCESS_RUN_ID (finish and register) and TMPDIR (else the system's temporary
folder). cleanup.kinds: per kind either {"builtin": "scratch-folder"} or {"remove": [argv], "check": [argv],
"absent": {"exit": <int>, "stderr": "<regex>"}, "poolEnvironment": <bool>}. An argv element of the form `@process/scripts/<file>` names that script of the installed shared kit. Each argv element that is exactly `{name}`
becomes the name as one argument; a `{name}` inside a longer element is refused at load. Commands run with
shell=False, in the repository root, with stdin closed, each as the leader of its own process group; their stdout and
stderr, whole, go to a log file. A timeout or an interrupt kills the command's whole process group (SIGKILL) and waits
until it is gone, so no descendant outlives the run's wait for it. cleanup.protected: a
list of exact names. cleanup.discover: kind to {"list": [argv], "created": [argv with {name}], "patterns": [regex]}.
cleanup.timeoutSeconds (optional, default 60): the limit of each command. poolEnvironment true adds
<sqlPools.variable>=<sqlPools.reviewerPool> to the command's environment (both read from project.json). cleanup.sql
is read by the kit's SQL adapter, sql_cleanup.py (run it as @process/scripts/sql_cleanup.py), not by this script. A project.json without a cleanup key is the opt-out below.

The check contract. A kind's check decides presence and never reads an inspection failure as absence: exit 0 is
present; the kind's absent.exit with a stderr matching absent.stderr is confirmed absent; anything else (another exit,
the absent exit without the matching text, a timeout, a command that can't start) is a failed check. The built-in
scratch-folder removes only a folder whose real path is strictly under the real path of $TMPDIR (not equal to it, and not
through a symlink pointing outside); otherwise `FAILED <kind> <name>: not under $TMPDIR` and nothing is removed. Its check
is whether the path exists (os.lstat): not found is absent, any other error (a parent that can't be searched, say) is a
failed check.

Output, on stdout, at most 40 lines: at most 38 item lines in order (resources in reverse registration order, then
discovery), then `... <n> more in <finish.json path>` when there are more, then the summary
`run-cleanup: <a> removed, <b> already gone, <c> protected, <d> unregistered, <e> failed; detail in <finish.json path>`.
Every name is shown with each character below U+0020, U+007F, U+2028 and U+2029 escaped (\\n, \\x1b, ...), so an item is one
physical line. `finish --json` prints the finish.json document instead. Every command's stdout and stderr, whole, go to
a log file under $TMPDIR/process/run-cleanup/<run id>/ and never to stdout; finish.json (rewritten after each resource)
there lists each item with its state, line and log paths. With no cleanup key, every subcommand prints
`run-cleanup: project.json has no cleanup key; run cleanup is off` on stdout, exits 0 and makes nothing.

GitHub. This script makes at most 0 gh calls per run: nothing in it starts gh, so no rate-limit signal can reach it and
exit 75 cannot arise. The registry and finish.json are local state, so a rerun after a partial finish resumes: what was
removed prints `already gone`.

Exit codes of finish, in this precedence: 2 when any resource is confirmed still present or any `unregistered` line
appears; otherwise 3 when any remove, check or discover call failed (could not start, timed out, exited with a code the
kind doesn't define, or printed output of the wrong shape), including a remove that failed on a resource then confirmed
gone, an unknown kind and an unreadable registry line; otherwise 0. 1: bad arguments, an unknown or missing run, a refused
name, a malformed cleanup configuration (one line naming the key). 130: interrupted by SIGINT, SIGTERM or SIGHUP, on one
line on stderr with no traceback, a running command's whole process group killed and waited for first, and this run's partial finish.json.tmp removed; the
registry is kept. 75 is not reachable.
"""
import os
import shutil
import signal
import sys

PARTIAL = []  # temporary files this run is writing; an interrupt removes them, never the registry


def interrupt(number, frame):
    """The handler of SIGINT, SIGTERM and SIGHUP: remove the partial files, one line, exit 130 (a SystemExit, so the command
    run_in_group waits for has its whole process group killed and waited for first)."""
    for path in PARTIAL:
        try:
            os.remove(path)
        except OSError:
            pass
    print("run-cleanup: interrupted by %s" % signal.Signals(number).name, file=sys.stderr)
    raise SystemExit(130)


def install_interrupt():
    """Install interrupt first, before the other imports, so a signal in their time ends cleanly."""
    for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, interrupt)


install_interrupt()

import calendar  # noqa: E402
import datetime  # noqa: E402
import json  # noqa: E402
import re  # noqa: E402
import secrets  # noqa: E402
import subprocess  # noqa: E402
import tempfile  # noqa: E402
import time  # noqa: E402

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, HERE)  # python3 -I leaves this folder off sys.path
import run_resources  # noqa: E402
from train_project import shared_argument  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(run_resources.PROJECT_FILE))
USAGE = "usage: run-cleanup start | register <kind> <name> --by <who> | finish [--json]"
OFF = "run-cleanup: project.json has no cleanup key; run cleanup is off"
LINE_LIMIT, ITEM_LIMIT = 40, 38
TIMEOUT_DEFAULT = 60
OUTPUT_LIMIT = 1 << 20
CREATED_TIME = re.compile(r"(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d):(\d\d)(?:\.(\d{1,9}))?(Z|[+-]\d\d:\d\d)")
LISTED_NAME = re.compile(r"[^\s\x00-\x1f\x7f]+")


class Stop(Exception):
    """The run ends with `code` and one line `message` on stderr."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


def named(value, kind, key, what):
    """`value` when it is a `kind`; else Stop(1) naming `key`."""
    if not isinstance(value, kind) or (kind is bool) != isinstance(value, bool):
        raise Stop(1, "run-cleanup: %s must be %s" % (key, what))
    return value


def strings(value, key, empty_ok=False):
    """The list of non-empty strings at `key`."""
    items = named(value, list, key, "a list of non-empty strings")
    if (not items and not empty_ok) or any(not isinstance(item, str) or not item for item in items):
        raise Stop(1, "run-cleanup: %s must be a %slist of non-empty strings" % (key, "" if empty_ok else "non-empty "))
    return items


def argv_of(value, key):
    """A command's argument list; a `{name}` is only ever a whole element."""
    items = strings(value, key)
    for item in items:
        if "{name}" in item and item != "{name}":
            raise Stop(1, "run-cleanup: %s refuses a {name} inside a longer element (%s)" % (key, item))
    return items


def pattern_of(value, key):
    """A regular expression string at `key` that compiles."""
    named(value, str, key, "a regular expression")
    try:
        re.compile(value)
    except re.error as error:
        raise Stop(1, "run-cleanup: %s is not a regular expression: %s" % (key, error))
    return value


def read_kind(entry, key):
    """One kind: the builtin, or {remove, check, absent, poolEnvironment}."""
    named(entry, dict, key, "an object")
    if "builtin" in entry:
        if entry["builtin"] != "scratch-folder":
            raise Stop(1, "run-cleanup: %s.builtin must be scratch-folder" % key)
        return {"builtin": "scratch-folder"}
    absent = named(entry.get("absent"), dict, key + ".absent", "an object with exit and stderr")
    named(absent.get("exit"), int, key + ".absent.exit", "an integer")
    return {"remove": argv_of(entry.get("remove"), key + ".remove"), "check": argv_of(entry.get("check"), key + ".check"),
            "absent": {"exit": absent["exit"], "stderr": pattern_of(absent.get("stderr"), key + ".absent.stderr")},
            "pool": named(entry.get("poolEnvironment", False), bool, key + ".poolEnvironment", "true or false")}


def read_discover(entry, key):
    """One kind's discovery: {list, created, patterns}."""
    named(entry, dict, key, "an object")
    patterns = named(entry.get("patterns"), list, key + ".patterns", "a non-empty list of regular expressions")
    if not patterns:
        raise Stop(1, "run-cleanup: %s.patterns must be a non-empty list of regular expressions" % key)
    return {"list": argv_of(entry.get("list"), key + ".list"), "created": argv_of(entry.get("created"), key + ".created"),
            "patterns": [pattern_of(p, "%s.patterns[%d]" % (key, n)) for n, p in enumerate(patterns)]}


def read_cleanup():
    """The cleanup configuration of project.json, or None when it has no cleanup key."""
    try:
        with open(run_resources.PROJECT_FILE, encoding="utf-8") as f:
            project = json.load(f)
    except (OSError, ValueError) as error:
        raise Stop(1, "run-cleanup: %s can't be read as JSON: %s" % (run_resources.PROJECT_FILE, error))
    named(project, dict, run_resources.PROJECT_FILE, "a JSON object")
    if "cleanup" not in project:
        return None
    settings = os.path.join(HERE, "..", "runtime", "settings.py")
    if isinstance(project["cleanup"], dict) and os.path.isfile(settings):
        import runpy
        resolver = runpy.run_path(settings)
        try:
            project["cleanup"] = resolver["cleanup_settings"](project, resolver["shared_settings"]().get("cleanupKinds", {}))
        except (KeyError, TypeError, ValueError) as error:
            raise Stop(1, "run-cleanup: invalid cleanup configuration: %s" % error) from error
    cleanup = named(project["cleanup"], dict, "cleanup", "an object")
    kinds = named(cleanup.get("kinds"), dict, "cleanup.kinds", "an object")
    config = {"kinds": {k: read_kind(v, "cleanup.kinds." + k) for k, v in kinds.items()},
              "protected": strings(cleanup.get("protected", []), "cleanup.protected", True),
              "discover": {k: read_discover(v, "cleanup.discover." + k) for k, v in
                           named(cleanup.get("discover", {}), dict, "cleanup.discover", "an object").items()},
              "timeout": cleanup.get("timeoutSeconds", TIMEOUT_DEFAULT), "pool": None}
    if isinstance(config["timeout"], bool) or not isinstance(config["timeout"], (int, float)) or config["timeout"] <= 0:
        raise Stop(1, "run-cleanup: cleanup.timeoutSeconds must be a positive number")
    if any(kind.get("pool") for kind in config["kinds"].values()):
        pools = named(project.get("sqlPools"), dict, "sqlPools", "an object")
        config["pool"] = (named(pools.get("variable"), str, "sqlPools.variable", "a non-empty string"),
                          named(pools.get("reviewerPool"), str, "sqlPools.reviewerPool", "a non-empty string"))
    return config


def parse_args(argv):
    """("start",), ("register", kind, name, by) or ("finish", as_json); anything else is Stop(1)."""
    if argv[:1] == ["start"] and len(argv) == 1:
        return ("start",)
    if argv[:1] == ["finish"] and argv[1:] in ([], ["--json"]):
        return ("finish", len(argv) == 2)
    if argv[:1] == ["register"] and len(argv) == 5 and argv[3] == "--by":
        return ("register", argv[1], argv[2], argv[4])
    raise Stop(1, USAGE)


def escaped(text):
    """`text` with every character that could end a line shown as an escape, so one item is one physical line."""
    names = {"\n": "\\n", "\r": "\\r", "\t": "\\t"}
    return "".join(names.get(c) or ("\\x%02x" % ord(c) if ord(c) < 0x20 or ord(c) == 0x7f else
                                    "\\u%04x" % ord(c) if c in "\u2028\u2029" else c) for c in text)


def start_run():
    """Make a run and print its id."""
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run_id = stamp + "-" + secrets.token_hex(4)
    folder = run_resources.runs_folder(run_id)
    os.makedirs(folder, mode=0o700)
    os.chmod(folder, 0o700)
    seconds, nanoseconds = divmod(time.time_ns(), 10 ** 9)
    started = datetime.datetime.fromtimestamp(seconds, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S") + ".%06dZ" % (
        nanoseconds // 1000)
    with open(os.path.join(folder, "run.json"), "w", encoding="utf-8") as f:
        json.dump({"runId": run_id, "startedAt": started, "start": {"seconds": seconds, "nanoseconds": nanoseconds}}, f)
    os.close(os.open(os.path.join(folder, "resources.jsonl"), os.O_WRONLY | os.O_CREAT, 0o600))
    print("PROCESS_RUN_ID=" + run_id)
    return 0


def register_resource(kind, name, by):
    """The register subcommand: the module's register, refused as exit 1."""
    if not os.environ.get("PROCESS_RUN_ID"):
        raise Stop(1, "run-cleanup: PROCESS_RUN_ID is not set; run `run-cleanup start` and export its output")
    try:
        run_resources.register(kind, name, by)
    except ValueError as error:
        raise Stop(1, "run-cleanup: %s" % error)
    return 0


def load_run():
    """(run id, run folder, start pair) of the run PROCESS_RUN_ID names."""
    run_id = os.environ.get("PROCESS_RUN_ID")
    if not run_id:
        raise Stop(1, "run-cleanup: PROCESS_RUN_ID is not set; run `run-cleanup start` and export its output")
    if not run_resources.RUN_ID.fullmatch(run_id):
        raise Stop(1, "run-cleanup: PROCESS_RUN_ID is not a run id")
    folder = run_resources.runs_folder(run_id)
    try:
        with open(os.path.join(folder, "run.json"), encoding="utf-8") as f:
            start = json.load(f)["start"]
        pair = (start["seconds"], start["nanoseconds"])
        if not all(isinstance(n, int) and not isinstance(n, bool) for n in pair):
            raise ValueError("start is not a pair of integers")
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise Stop(1, "run-cleanup: PROCESS_RUN_ID names no started run (%s)" % error)
    return run_id, folder, pair


def read_registry(folder):
    """The registry entries in order: (kind, name) pairs, or an int (the line number of an unreadable line)."""
    entries = []
    try:
        with open(os.path.join(folder, "resources.jsonl"), encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    except OSError as error:
        raise Stop(1, "run-cleanup: the registry can't be read: %s" % error)
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
            fields = [record[key] for key in ("kind", "name", "created_by", "at")]
            if not isinstance(record, dict) or not all(isinstance(field, str) for field in fields):
                raise ValueError("fields")
            entries.append((record["kind"], record["name"]))
        except (ValueError, KeyError, TypeError):
            entries.append(number)
    return entries


def parse_time(text):
    """The exact (UTC epoch seconds, nanoseconds) of an RFC 3339 time; None when it isn't one."""
    match = CREATED_TIME.fullmatch(text)
    if not match:
        return None
    year, month, day, hour, minute, second = (int(part) for part in match.groups()[:6])
    try:
        datetime.datetime(year, month, day, hour, minute, second)
    except ValueError:
        return None
    seconds = calendar.timegm((year, month, day, hour, minute, second, 0, 0, 0))
    zone = match.group(8)
    if zone != "Z" and (int(zone[1:3]) > 23 or int(zone[4:6]) > 59):
        return None
    if zone != "Z":
        seconds -= (-1 if zone[0] == "-" else 1) * (int(zone[1:3]) * 3600 + int(zone[4:6]) * 60)
    return seconds, int((match.group(7) or "0").ljust(9, "0"))


def group_alive(pgid):
    """True while a member of the process group still runs. A zombie is gone: where nothing reaps orphans (a PID namespace's
    init) it keeps the group visible to killpg for good. The group is ours, so a PermissionError can only be macOS answering
    for a group of zombies awaiting their reaper. Linux's /proc tells the zombies from the living; elsewhere killpg decides."""
    try:
        os.killpg(pgid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    try:
        names = [name for name in os.listdir("/proc") if name.isdigit()]
    except OSError:
        return True
    for name in names:
        try:
            with open("/proc/%s/stat" % name, encoding="utf-8", errors="replace") as stat:
                fields = stat.read().rpartition(")")[2].split()
        except OSError:
            continue  # it ended while we looked
        if len(fields) > 2 and fields[2] == str(pgid) and fields[0] != "Z":
            return True
    return False


def stop_group(proc):
    """Kill the command's whole process group and wait until the command and its descendants are gone (a zombie is gone)."""
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    proc.wait()
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if not group_alive(proc.pid):
            return
        time.sleep(0.01)


def run_in_group(command, stdout, stderr, environment, timeout):
    """The exit code of `command`, run as the leader of its own process group. On a timeout, or when an interrupt ends this
    run, the whole group is killed and waited for before this returns or the exception moves on."""
    proc = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr, env=environment, cwd=ROOT,
                            start_new_session=True)
    try:
        return proc.wait(timeout=timeout)
    except BaseException:
        stop_group(proc)
        raise


class Ran:
    """One command's result: how it ended, its exit code, its stdout and stderr text (the first 1 MiB of each), its log file,
    and whether its stdout was longer than that (cut)."""

    def __init__(self, how, code, out, err, log, cut=False):
        self.how, self.code, self.out, self.err, self.log, self.cut = how, code, out, err, log, cut

    @property
    def clean(self):
        return self.how == "exit" and self.code == 0

    def outcome(self):
        return "exit %d" % self.code if self.how == "exit" else self.err if self.how == "cannot start" else self.how


class Finish:
    """The state of one finish run: the configuration, the outputs and the tally."""

    def __init__(self, config, run_id, start):
        self.config, self.run_id, self.start = config, run_id, start
        self.out = os.path.join(run_resources.temp_base(), "process", "run-cleanup", run_id)
        self.detail = os.path.join(self.out, "finish.json")
        self.items, self.sequence, self.present, self.failed = [], 0, False, False

    def log_path(self, tag):
        self.sequence += 1
        return os.path.join(self.out, "%04d-%s.log" % (self.sequence, tag))

    def run(self, argv, name, tag, pool=False):
        """Run `argv` ({name} replaced by `name`) with its output in a new log file."""
        log = self.log_path(tag)
        command = [name if part == "{name}" else part for part in argv]
        environment = dict(os.environ)
        if pool and self.config["pool"]:
            environment[self.config["pool"][0]] = self.config["pool"][1]
        timeout = self.config["timeout"]
        how, code, err = "exit", None, ""
        with tempfile.TemporaryFile() as errors:
            with open(log, "wb") as f:
                try:
                    code = run_in_group([shared_argument(part) for part in command], f, errors, environment, timeout)
                except subprocess.TimeoutExpired:
                    how = "timeout after %s s" % timeout
                except (OSError, ValueError) as error:
                    how, err = "cannot start", "cannot start: %s" % error
            errors.seek(0)
            err_text = errors.read(OUTPUT_LIMIT).decode("utf-8", "replace")
            cut = os.path.getsize(log) > OUTPUT_LIMIT
            with open(log, "rb") as f:
                out = f.read(OUTPUT_LIMIT).decode("utf-8", "replace")
            with open(log, "ab") as f:
                f.write(b"\n--- stderr ---\n")
                if err_text:
                    errors.seek(0)
                    shutil.copyfileobj(errors, f)
                else:
                    f.write(err.encode("utf-8", "replace"))
        return Ran(how, code, out, err_text or err, log, cut)

    def inside_tmpdir(self, name):
        real, base = os.path.realpath(name), os.path.realpath(run_resources.temp_base())
        return real != base and real.startswith(base + os.sep)

    def check(self, kind, spec, name):
        """("present"|"absent"|"failed", why, logs)."""
        if "builtin" in spec:
            try:
                os.lstat(name)
            except (FileNotFoundError, NotADirectoryError):
                return "absent", "", []
            except OSError as error:
                return "failed", "%s: %s" % (type(error).__name__, error.strerror or error), []
            return "present", "", []
        ran = self.run(spec["check"], name, "check", spec["pool"])
        if ran.how == "exit" and ran.code == 0:
            return "present", "", [ran.log]
        if ran.how == "exit" and ran.code == spec["absent"]["exit"] and re.search(spec["absent"]["stderr"], ran.err, re.M):
            return "absent", "", [ran.log]
        return "failed", "%s (log %s)" % (ran.outcome(), ran.log), [ran.log]

    def remove(self, spec, name):
        """(clean, outcome, log or None, refused): the remove command, or the built-in's removal."""
        if "builtin" in spec:
            if not self.inside_tmpdir(name):
                return False, "not under $TMPDIR", None, True
            try:
                if os.path.islink(name):
                    os.unlink(name)
                else:
                    shutil.rmtree(name)
            except OSError as error:
                return False, "cannot remove: %s" % error, None, False
            return True, "exit 0", None, False
        ran = self.run(spec["remove"], name, "remove", spec["pool"])
        return ran.clean, ran.outcome(), ran.log, False

    def item(self, kind, name, state, line, logs):
        record = {"kind": kind, "name": name, "state": state, "line": escaped(line), "logs": [log for log in logs if log]}
        self.items.append(record)
        if state == "FAILED":
            self.failed = True
        self.write()
        return record

    def resource(self, kind, name):
        """Process one registered resource."""
        spec = self.config["kinds"].get(kind)
        label = "%s %s" % (kind, name)
        guarded = {name} | ({os.path.realpath(name)} if spec and "builtin" in spec else set())
        if guarded & set(self.config["protected"]):
            return self.item(kind, name, "protected", "protected " + label, [])
        if spec is None:
            return self.item(kind, name, "FAILED", "FAILED %s: unknown kind" % label, [])
        state, why, logs = self.check(kind, spec, name)
        if state == "absent":
            return self.item(kind, name, "already gone", "already gone " + label, logs)
        if state == "failed":
            return self.item(kind, name, "FAILED", "FAILED %s: check failed: %s" % (label, why), logs)
        clean, outcome, log, refused = self.remove(spec, name)
        if refused:
            return self.item(kind, name, "FAILED", "FAILED %s: %s" % (label, outcome), logs)
        logs = logs + [log]
        after, why, more = self.check(kind, spec, name)
        logs += more
        where = ", log %s" % log if log else ""
        if after == "absent":
            if clean:
                return self.item(kind, name, "removed", "removed " + label, logs)
            self.failed = True
            return self.item(kind, name, "removed", "removed %s (remove failed: %s%s)" % (label, outcome, where), logs)
        if after == "present":
            self.present = True
            return self.item(kind, name, "FAILED", "FAILED %s: still present after remove: %s%s" % (
                label, outcome, " (log %s)" % log if log else ""), logs)
        return self.item(kind, name, "FAILED", "FAILED %s: verification failed after remove: %s" % (label, why), logs)

    def discover(self, kind, entry, registered):
        """Print-ready items for the names of `kind` that match, are not registered and were created after the start."""
        problem = None
        listed = self.run(entry["list"], "", "list")
        if not listed.clean:
            problem = "list command: %s (log %s)" % (listed.outcome(), listed.log)
        names = [line for line in listed.out.splitlines() if line.strip()] if listed.clean else []
        if problem is None and listed.cut:
            problem = "list output is longer than 1 MiB, so it is not read as the whole listing (log %s)" % listed.log
        elif problem is None and not all(LISTED_NAME.fullmatch(name) for name in names):
            problem = "list output has a line that is not a name (log %s)" % listed.log
        for name in names if problem is None else []:
            if not any(re.fullmatch(pattern, name) for pattern in entry["patterns"]) or (kind, name) in registered:
                continue
            created = self.run(entry["created"], name, "created")
            lines = created.out.splitlines()
            moment = parse_time(lines[0]) if created.clean and len(lines) == 1 else None
            if moment is None:
                problem = "created command for %s: %s (log %s)" % (name, "not one RFC 3339 time" if created.clean else
                                                                      created.outcome(), created.log)
                break
            if moment > self.start:
                self.item(kind, name, "unregistered", "unregistered %s %s" % (kind, name), [created.log])
        if problem:
            self.item(kind, "", "FAILED", "FAILED discover %s: %s" % (kind, problem), [listed.log])

    def counts(self):
        states = [item["state"] for item in self.items]
        return {"removed": states.count("removed"), "already gone": states.count("already gone"),
                "protected": states.count("protected"), "unregistered": states.count("unregistered"),
                "failed": states.count("FAILED")}

    def exit_code(self):
        """2 for something still present or unregistered, else 3 for a failed call, else 0."""
        if self.present or any(item["state"] == "unregistered" for item in self.items):
            return 2
        return 3 if self.failed else 0

    def document(self, done):
        return {"runId": self.run_id, "complete": done, "exit": self.exit_code(), "counts": self.counts(), "items": self.items,
                "detail": self.detail}

    def write(self, done=False):
        """finish.json, through finish.json.tmp (which an interrupt removes)."""
        partial = self.detail + ".tmp"
        with open(partial, "w", encoding="utf-8") as f:
            json.dump(self.document(done), f, indent=1)
        os.replace(partial, self.detail)

    def lines(self):
        shown = [item["line"] for item in self.items[:ITEM_LIMIT]]
        if len(self.items) > ITEM_LIMIT:
            shown.append("... %d more in %s" % (len(self.items) - ITEM_LIMIT, self.detail))
        counts = self.counts()
        return shown + ["run-cleanup: %d removed, %d already gone, %d protected, %d unregistered, %d failed; detail in %s" % (
            counts["removed"], counts["already gone"], counts["protected"], counts["unregistered"], counts["failed"],
            self.detail)]


def finish_run(config, as_json):
    """The finish subcommand's exit code."""
    run_id, folder, start = load_run()
    entries = read_registry(folder)
    last = {entry: n for n, entry in enumerate(entries)}
    walk = [entry for n, entry in enumerate(entries) if isinstance(entry, int) or last[entry] == n][::-1]
    state = Finish(config, run_id, start)
    os.makedirs(state.out, exist_ok=True)
    PARTIAL.append(state.detail + ".tmp")
    for entry in walk:
        if isinstance(entry, int):
            state.item("registry", str(entry), "FAILED", "FAILED unreadable registry line %d" % entry, [])
        else:
            state.resource(*entry)
    registered = {entry for entry in entries if not isinstance(entry, int)}
    for kind, spec in config["discover"].items():
        state.discover(kind, spec, registered)
    state.write(True)
    print(json.dumps(state.document(True), separators=(",", ":")) if as_json else "\n".join(state.lines()))
    return state.exit_code()


def main(argv):
    """The exit code of one run."""
    try:
        command = parse_args(argv)
        config = read_cleanup()
        if config is None:
            print(OFF)
            return 0
        if command[0] == "start":
            return start_run()
        if command[0] == "register":
            return register_resource(*command[1:])
        return finish_run(config, command[1])
    except Stop as stop:
        print(stop.message, file=sys.stderr)
        return stop.code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
