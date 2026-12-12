"""The kit's test entry point: run a test command while holding one of the machine's test-suite slots. Run through
test-slot: test-slot <command> [<argument>...]

At most `slots` test suites run on the machine at once (testSuites.slots of project.json, default 3), and none starts
while the one-minute load average is above testSuites.loadCeiling (default 30). A caller that can't start says so once
per reason on stderr, `test-slot: waiting: <slots> of <slots> test suites running` or `test-slot: waiting: load <x> above
<ceiling>`, and tries again every RETRY seconds without a time limit; once it starts after waiting it says
`test-slot: started after waiting <s> s`. Each caller, including the kit runner (run_checks.py:76–82) and configured wrapper (project.json:145, wrapper lines 3–14),
starts it through this script, so one set of slots counts every suite on the machine.

The lock folder is test-slot-<uid> in the system temporary folder (tempfile.gettempdir(), TMPDIR when set; the same
default folder heavy-lock and sql-lease use), or the folder TEST_SLOT_DIR names; its mode is 0700, made when missing; a link, another user's folder
or one open to others is refused (exit 2). Each slot is the file slot-<k> in it. A slot is taken by an exclusive
non-blocking flock, which the kernel grants to one process only, so however many callers start at once, at most `slots`
hold one; and it is free only when its runner file slot-<k>.runner also names no live runner.

This process stays running as the runner's supervisor and never execs the command itself. It starts the runner with
its own fork and exec so the order in the child is explicit: the child holds a copy of the locked descriptor (a fork
shares the open file description, so the flock stays held even if this process dies at that moment), calls setsid, writes
`{"pid": <its PID>, "start": <its start time>}` to slot-<k>.runner.<pid>.tmp, fsyncs it, moves it over slot-<k>.runner
with os.replace and fsyncs the folder, and only then execs; the descriptor is close-on-exec, so the exec closes the
child's copy after the record is published. The start time is the kernel's own (heavy-lock's native_process_info, never
ps, which the agents' sandbox refuses). At every instant from the fork on the slot is held by a flock, by a published
record naming the live runner, or both, so killing this process never frees a slot while its runner runs. A leftover
temporary file is removed by the next holder of the slot; a runner file that can't be parsed is removed by the next
holder of the slot's flock; a record naming a process that is gone, a zombie or one with another start time is free.

When the runner ends, normally or killed (SIGKILL included), this process sends SIGTERM to the runner's process group,
then SIGKILL after GROUP_GRACE seconds to any member left, removes the runner file and closes the descriptor, which frees
the slot at once; a child that escaped the group doesn't hold it. SIGINT, SIGTERM and SIGHUP are forwarded to the
runner's group and handled the same way; while waiting for a slot they end the wait with 128 + the signal's number.
The exit code is the runner's (128 + N when signal N ended it).

With --same-group before the command, the runner is not given a session of its own: it stays in the caller's process
group, so a caller that kills its whole group (run_checks.py's stop) ends the runner too, and the supervisor sends the
forwarded signals to the runner alone and doesn't sweep a group when it ends. Everything else is as above.

Nesting: the command runs with TEST_SLOT_HELD=<slot name>, a hint that grants nothing by itself. A nested test-slot that
finds it reads that slot's runner file and starts its command at once, taking no second slot, only when the record's
runner (PID and start time) is the nested process itself or one of its ancestors; otherwise the variable is ignored and
admission happens normally. No slot descriptor is passed to the command. A caller's own TEST_SLOT_HELD and
TEST_SLOT_PAUSE, which admission removes or replaces, reach the command as TEST_SLOT_CALLER_HELD and
TEST_SLOT_CALLER_PAUSE (each only when the caller set it), or, when the caller set that name too, as the first of
<name>_1, <name>_2, ... it didn't set, so no caller variable is overwritten and a command that filters its environment
still sees them all (#1910).

Test-only variables, set in a subprocess's environment: TEST_SLOT_DIR (the lock folder), TEST_SLOT_LOAD (the load
average) and TEST_SLOT_PAUSE (child-before-record, child-before-replace, child-before-exec or parent-after-exec: the
named process stops itself with SIGSTOP at that point).

Exit codes: the command's own; 2 bad arguments, a project.json that can't be used or a lock folder that can't be used,
running nothing; 127 when the command can't be started.
"""
import importlib.util
import json
import fcntl
import os
import re
import signal
import stat
import sys
import tempfile
import time
# G5: L8 -> L260-L275,L417-L432 run_checks.py:L76-L82 ../project.json:L145
PROGRAM = "test-slot"
SLOTS = 3
LOAD_CEILING = 30
RETRY = 5  # seconds between tries while waiting
GROUP_GRACE = 5  # seconds the runner's group has to end after SIGTERM before SIGKILL
LOCK_DIR = os.path.join(tempfile.gettempdir(), "test-slot-<uid>")  # unless TEST_SLOT_DIR names a folder
HELD = "TEST_SLOT_HELD"
PAUSE = "TEST_SLOT_PAUSE"
CALLER = {HELD: "TEST_SLOT_CALLER_HELD", PAUSE: "TEST_SLOT_CALLER_PAUSE"}  # where the command finds the caller's values
STOPPING = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
SLOT_NAME = re.compile(r"slot-([1-9][0-9]*)")
HERE = os.path.dirname(os.path.realpath(__file__))
PROJECT = os.path.join(os.path.dirname(HERE), "project.json")
FOLDER_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
SLOT_FLAGS = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC
SAME_GROUP_FLAG = "--same-group"
IGNORED = set()  # the stopping signals the caller ignored when test-slot started
SAME_GROUP = False  # with the flag the runner stays in the caller's process group, so the caller's group kill ends it
RUNNER = None  # the runner's process ID once it is started: the signals are forwarded to its group


class Failure(Exception):
    """Nothing can be run: bad arguments, settings or lock folder. Exit 2."""


class Ending(BaseException):
    """A stopping signal arrived while no runner was started; `code` is 128 + its number."""

    def __init__(self, code):
        BaseException.__init__(self, code)
        self.code = code


def say(line):
    sys.stderr.write("%s: %s\n" % (PROGRAM, line))
    sys.stderr.flush()


def native_info():
    """heavy-lock's native_process_info, loaded from beside this script: (parent, lifetime, zombie) of a process."""
    spec = importlib.util.spec_from_file_location("heavy_lock_native", os.path.join(HERE, "heavy-lock.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.native_process_info


def lifetime(info):
    """The process's start time as JSON holds it (a list on macOS, a number on Linux)."""
    return json.loads(json.dumps(info[1]))


def whole(value, least):
    return type(value) is int and value >= least


def load_settings():
    """(slots, load ceiling) from project.json's testSuites; the defaults for what it leaves out; Failure when it
    can't be read or holds a bad value."""
    try:
        project=PROJECT
        if os.path.basename(os.path.dirname(HERE))!=".process" or os.path.isfile(os.path.join(HERE, "..", "release-manifest.json")):
            spec=importlib.util.spec_from_file_location("train_project",os.path.join(HERE,"train_project.py"))
            module=importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            project=module.project_file(HERE)
        with open(project, encoding="utf-8") as f:
            suites = json.load(f).get("testSuites", {})
    except FileNotFoundError:
        suites = {}
    except (OSError, ValueError, AttributeError) as error:
        raise Failure("project.json %s can't be used: %s" % (PROJECT, getattr(error, "strerror", None) or error))
    if not isinstance(suites, dict):
        raise Failure("project.json %s: testSuites must be an object" % PROJECT)
    slots, ceiling = suites.get("slots", SLOTS), suites.get("loadCeiling", LOAD_CEILING)
    if not whole(slots, 1):
        raise Failure("project.json %s: testSuites.slots must be a whole number of at least 1" % PROJECT)
    if type(ceiling) not in (int, float) or ceiling < 0:
        raise Failure("project.json %s: testSuites.loadCeiling must be a number of at least 0" % PROJECT)
    return slots, ceiling


def open_folder(path):
    """An open descriptor of the lock folder `path`, made (mode 0700) when missing; Failure when it can't be made or
    opened, is a link, isn't a folder, isn't this user's or is open to other users."""
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        os.mkdir(path, 0o700)
    except FileExistsError:
        pass
    except OSError as error:
        raise Failure("%s can't be made: %s" % (path, error.strerror))
    try:
        folder = os.open(path, FOLDER_FLAGS)
    except OSError as error:
        raise Failure("%s can't be opened as a folder: %s" % (path, error.strerror))
    found = os.fstat(folder)
    reason = None
    if found.st_uid != os.getuid():
        reason = "isn't this user's"
    elif found.st_mode & 0o077:
        reason = "is open to other users (mode %04o)" % stat.S_IMODE(found.st_mode)
    if reason:
        os.close(folder)
        raise Failure("%s %s" % (path, reason))
    return folder


def current_load(environ):
    given = environ.get("TEST_SLOT_LOAD")
    if given is not None:
        try:
            return float(given)
        except ValueError:
            raise Failure("TEST_SLOT_LOAD %r isn't a number" % given)
    return os.getloadavg()[0]


def pause(point, environ=os.environ):
    """Stops this process with SIGSTOP at the named test point."""
    if environ.get(PAUSE) == point:
        os.kill(os.getpid(), signal.SIGSTOP)


def record_of(folder, number):
    """The parsed runner file of the slot: None when missing, False when it can't be parsed."""
    try:
        descriptor = os.open("slot-%d.runner" % number, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    except OSError:
        return None
    try:
        with os.fdopen(descriptor, encoding="utf-8") as f:
            found = json.load(f)
    except (OSError, ValueError):
        return False
    return found if isinstance(found, dict) else False


def runs(record, info):
    """Whether the runner `record` names is still running: its process exists, isn't a zombie and has the recorded
    start time. A process that can't be inspected for another reason is kept as running."""
    pid = record.get("pid")
    if type(pid) is not int or pid < 1:
        return False
    try:
        found = info(pid)
    except (ProcessLookupError, FileNotFoundError):  # macOS: no such process; Linux: its /proc/<pid>/stat is gone
        return False
    except OSError:
        return True
    return not found[2] and lifetime(found) == record.get("start")


def clear(folder, number, keep_record):
    """Removes slot `number`'s leftover temporary files, and its runner file unless `keep_record`."""
    for name in os.listdir(folder):
        if name.startswith("slot-%d.runner." % number) or (name == "slot-%d.runner" % number and not keep_record):
            try:
                os.unlink(name, dir_fd=folder)
            except OSError:
                pass


def open_slot(folder, number):
    """An open descriptor of slot-`number`'s lock file, made when missing. macOS fails an open that creates a file
    another process is creating at the same moment with ENOENT, so a missing file is made by one process at a time,
    holding a lock on the lock folder itself; opening one that exists needs no lock."""
    name = "slot-%d" % number
    try:
        return os.open(name, SLOT_FLAGS & ~os.O_CREAT, dir_fd=folder)
    except FileNotFoundError:
        pass
    fcntl.flock(folder, fcntl.LOCK_EX)
    try:
        return os.open(name, SLOT_FLAGS, 0o600, dir_fd=folder)
    finally:
        fcntl.flock(folder, fcntl.LOCK_UN)


def attempt(folder, slots, ceiling, environ, info):
    """((descriptor, slot number), None) when a slot is taken, else (None, why not)."""
    load = current_load(environ)
    if load > ceiling:
        return None, "load %g above %g" % (load, ceiling)
    for number in range(1, slots + 1):
        try:
            descriptor = open_slot(folder, number)
        except OSError as error:
            raise Failure("slot-%d can't be opened: %s" % (number, error.strerror))
        try:
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                raise Failure("slot-%d is not an ordinary file" % number)
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(descriptor)
            continue
        except BaseException:
            os.close(descriptor)
            raise
        record = record_of(folder, number)
        if isinstance(record, dict) and runs(record, info):
            os.close(descriptor)
            continue
        clear(folder, number, False)
        return (descriptor, number), None
    return None, "%d of %d test suites running" % (slots, slots)


def admit(folder, slots, ceiling, environ, info):
    """(descriptor, slot number) of a slot taken, waiting for one as long as it takes."""
    waited = None
    said = None
    while True:
        found, why = attempt(folder, slots, ceiling, environ, info)
        if found:
            if waited is not None:
                say("started after waiting %.0f s" % (time.monotonic() - waited))
            return found
        if waited is None:
            waited = time.monotonic()
        if why != said:
            say("waiting: %s" % why)
            said = why
        time.sleep(RETRY)


def inside_a_held_slot(folder, environ, info):
    """Whether TEST_SLOT_HELD names a slot whose runner is this process or one of its ancestors."""
    named = SLOT_NAME.fullmatch(environ.get(HELD, ""))
    record = record_of(folder, int(named.group(1))) if named else None
    if not isinstance(record, dict) or type(record.get("pid")) is not int:
        return False
    pid, steps = os.getpid(), 0
    while pid > 1 and steps < 64:
        try:
            found = info(pid)
        except OSError:
            return False
        if pid == record["pid"]:
            return not found[2] and lifetime(found) == record.get("start")
        pid, steps = found[0], steps + 1
    return False


def publish(folder, number, info):
    """In the runner's child: writes the complete runner record once, atomically, and fsyncs it."""
    pid = os.getpid()
    temporary = "slot-%d.runner.%d.tmp" % (number, pid)
    body = json.dumps({"pid": pid, "start": lifetime(info(pid))}).encode("utf-8")
    pause("child-before-record")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=folder)
    try:
        os.write(descriptor, body)
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    pause("child-before-replace")
    os.replace(temporary, "slot-%d.runner" % number, src_dir_fd=folder, dst_dir_fd=folder)
    os.fsync(folder)
    pause("child-before-exec")


def forward(number, frame):
    """The handler for STOPPING: sends the signal to the runner's group; with no runner yet, ends the wait."""
    if RUNNER is None:
        raise Ending(128 + number)
    try:
        (os.kill if SAME_GROUP else os.killpg)(RUNNER, number)
    except OSError:
        pass


def start_runner(folder, number, command, env, info):
    """Forks and execs the runner in its own session; the child's pid, once it has exec'd (or failed to)."""
    global RUNNER
    reading, writing = os.pipe()
    blocked = signal.pthread_sigmask(signal.SIG_BLOCK, STOPPING)
    pid = os.fork()
    if pid == 0:
        try:
            for number_ in STOPPING:  # the runner keeps a signal its caller ignored, as it would without test-slot
                signal.signal(number_, signal.SIG_IGN if number_ in IGNORED else signal.SIG_DFL)
            signal.pthread_sigmask(signal.SIG_SETMASK, blocked)
            if not SAME_GROUP:
                os.setsid()
            publish(folder, number, info)
            os.execvpe(command[0], command, env)
        except BaseException as error:
            try:
                os.unlink("slot-%d.runner" % number, dir_fd=folder)
            except OSError:
                pass
            os.write(writing, ("%s: can't be started: %s\n" % (command[0], getattr(error, "strerror", None) or error)).encode())
        finally:
            os._exit(127)
    os.close(writing)
    RUNNER = pid
    signal.pthread_sigmask(signal.SIG_SETMASK, blocked)
    message = b""
    while True:
        chunk = os.read(reading, 4096)
        if not chunk:
            break
        message += chunk
    os.close(reading)
    if message:
        sys.stderr.write(message.decode("utf-8", "replace"))
        sys.stderr.flush()
    return pid


def group_alive(group):
    try:
        os.killpg(group, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def end_group(group):
    """Ends what is left of the runner's process group: SIGTERM, then SIGKILL after GROUP_GRACE seconds."""
    for number, grace in ((signal.SIGTERM, GROUP_GRACE), (signal.SIGKILL, 0)):
        if not group_alive(group):
            return
        try:
            os.killpg(group, number)
        except OSError:
            return
        end = time.monotonic() + grace
        while group_alive(group) and time.monotonic() < end:
            time.sleep(0.05)


def run(folder, number, command, env, info):
    """Runs the command in the held slot and returns its exit code, freeing the slot when it ends."""
    global RUNNER
    pid = start_runner(folder, number, command, env, info)
    pause("parent-after-exec")
    while True:
        try:
            _, status = os.waitpid(pid, 0)
            break
        except ChildProcessError:
            status = 127 << 8
            break
    code = os.waitstatus_to_exitcode(status)
    if not SAME_GROUP:
        end_group(pid)
    clear(folder, number, False)
    RUNNER = None
    return 128 - code if code < 0 else code


def unused(env, name):
    """`name`, or the first of `name`_1, `name`_2, ... that isn't in `env`: a caller's own variable is never
    overwritten (#1910)."""
    candidate, number = name, 0
    while candidate in env:
        number += 1
        candidate = "%s_%d" % (name, number)
    return candidate


def main(argv, environ):
    global SAME_GROUP
    if argv[:1] == [SAME_GROUP_FLAG]:
        SAME_GROUP, argv = True, argv[1:]
    if not argv or argv[0].startswith("-"):
        say("usage: test-slot [%s] <command> [<argument>...]" % SAME_GROUP_FLAG)
        return 2
    try:
        slots, ceiling = load_settings()
        path = environ.get("TEST_SLOT_DIR") or LOCK_DIR.replace("<uid>", str(os.getuid()))
        folder = open_folder(path)
        info = native_info()
        env = dict(environ)
        if inside_a_held_slot(folder, environ, info):
            os.execvpe(argv[0], argv, env)
        for name, kept in CALLER.items():
            if name in env:
                env[unused(env, kept)] = env.pop(name)
        for number_ in STOPPING:
            if signal.getsignal(number_) == signal.SIG_IGN:
                IGNORED.add(number_)  # ignored by the caller: stays ignored here and in the runner
            else:
                signal.signal(number_, forward)
        descriptor, number = admit(folder, slots, ceiling, environ, info)
        env[HELD] = "slot-%d" % number
        code = run(folder, number, argv, env, info)
        os.close(descriptor)
        return code
    except Failure as error:
        say(str(error))
        return 2
    except Ending as error:
        return error.code
    except OSError as error:
        say("%s can't be started: %s" % (argv[0], error.strerror))
        return 127


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ))
