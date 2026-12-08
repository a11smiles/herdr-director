"""Tests for ../heavy-lock and ../heavy-lock.py. The process tests copy heavy-lock.py (and the wrapper) into
.process/scripts/ of a fresh temporary folder beside a synthetic .process/project.json, and run it there with
DIRECTOR_SETTINGS_DIR naming a settings folder there whose heavy-lock.json sets a lockDir in that folder, so no test
takes or reads the machine's real lock or settings. The commands held are HOLD processes, each of which writes its process ID to its ready file
and then runs until its release file appears (or LIMIT seconds pass); every test ends by releasing each HOLD it
started and waiting for every process it started, so none is left running. The in-process tests load the module
and replace only its clock, the load average or the time of day.

Usage: python3 -I -B run_heavy_lock.py
"""
import contextlib
import ctypes
import datetime
import errno
import fcntl
import functools
import grp
import importlib.util
import json
import os
import pwd
import shutil
import signal
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
import uuid

here = os.path.dirname(os.path.abspath(__file__))
sys.dont_write_bytecode = True
SCRIPT = os.path.join(here, "..", "heavy-lock.py")
WRAPPER = os.path.join(here, "..", "heavy-lock")
USAGE = "usage: heavy-lock [--wait <seconds>] <argument>..."
VARIABLE = "HEAVY_LOCK_REFUSAL_FILE"  # names the file heavy-lock writes its own refusal line to
LIMIT = 20  # seconds any process a test starts may run
EXIT = 5  # seconds a signaled holder has to end
MINIMAL = {"name": "synthetic", "owners": {}, "labels": {}, "matrix": []}
# Writes its process ID to argv[1], then waits until the file argv[2] exists, or LIMIT seconds pass.
HOLD = ("import os, sys, time\n"
        "with open(sys.argv[1] + '.tmp', 'w') as f:\n"
        "    f.write(str(os.getpid()))\n"
        "os.rename(sys.argv[1] + '.tmp', sys.argv[1])\n"
        "end = time.monotonic() + %d\n"
        "while not os.path.exists(sys.argv[2]) and time.monotonic() < end:\n"
        "    time.sleep(0.02)\n" % LIMIT)
# Points stdout and stderr at the null device, then becomes argv[1:] in the same process.
QUIET = ("import os, sys\n"
         "null = os.open(os.devnull, os.O_WRONLY)\n"
         "os.dup2(null, 1)\n"
         "os.dup2(null, 2)\n"
         "os.execv(sys.argv[1], sys.argv[1:])\n")
# Runs heavy-lock.py (argv[1])'s main on argv[4:], with a Popen that, once the command has started, writes its process
# ID to argv[3] and sends heavy-lock (this process, recorded at its start) signal argv[2]: a real signal arriving just as
# the command starts. It names heavy-lock's pid rather than os.getpid(), so the signal still reaches heavy-lock when the
# command is started by a process forked from it.
LAUNCH_DRIVER = ("import importlib.util, os, subprocess, sys, time\n"
                   "spec = importlib.util.spec_from_file_location('heavy_lock', sys.argv[1])\n"
                   "module = importlib.util.module_from_spec(spec)\n"
                   "spec.loader.exec_module(module)\n")
LAUNCH_HOOK = ("if sys.platform.startswith('linux'):\n"
               "    original = module.KeptCommand.launched\n"
               "    def launched(self):\n"
               "        original(self)\n"
               "        after_launch(self.pid)\n"
               "    module.KeptCommand.launched = launched\n"
               "else:\n"
               "    class Observed(subprocess.Popen):\n"
               "        def __init__(self, *args, **options):\n"
               "            super().__init__(*args, **options)\n"
               "            after_launch(self.pid)\n"
               "    module.subprocess.Popen = Observed\n")
SIGNAL_AT_SPAWN = (LAUNCH_DRIVER +
                   "heavy_lock = os.getpid()\n"
                   "def after_launch(pid):\n"
                   "    with open(sys.argv[3] + '.tmp', 'w') as f:\n"
                   "        f.write(str(pid))\n"
                   "    os.rename(sys.argv[3] + '.tmp', sys.argv[3])\n"
                   "    os.kill(heavy_lock, int(sys.argv[2]))\n" + LAUNCH_HOOK +
                   "sys.exit(module.main(sys.argv[4:]))\n")


# A command that starts a background grandchild in its own process group's company (stdout and stderr to the null
# device, close_fds off so it inherits the slot's descriptor), writes its process ID to argv[1], then waits until LIMIT
# seconds pass. With argv[2] "trap" the grandchild ignores SIGTERM.
GRANDCHILD = ("import os, subprocess, sys, time\n"
              "child = 'import signal, time\\n' + ('signal.signal(signal.SIGTERM, signal.SIG_IGN)\\n' if sys.argv[2] == "
              "'trap' else '') + 'time.sleep(%d)\\n'\n"
              "null = open(os.devnull, 'w')\n"
              "grand = subprocess.Popen([sys.executable, '-I', '-c', child], stdout=null, stderr=null, close_fds=False)\n"
              "open(sys.argv[1] + '.tmp', 'w').write(str(grand.pid))\n"
              "os.rename(sys.argv[1] + '.tmp', sys.argv[1])\n"
              "time.sleep(%d)\n" % (LIMIT, LIMIT))
# A command that catches SIGTERM (it creates argv[3] and goes on) and otherwise behaves as HOLD: it ends only when killed.
CATCH_TERM = ("import os, signal, sys, time\n"
              "def caught(number, frame):\n"
              "    open(sys.argv[3], 'w').close()\n"
              "signal.signal(signal.SIGTERM, caught)\n" + HOLD)
# A command that cleans up after SIGTERM: it catches it, creates argv[3] (it has seen SIGTERM), waits until argv[4]
# exists, creates argv[5] (its cleanup is done) and exits 0. Otherwise it behaves as HOLD. Only a command that is
# given the time to clean up creates argv[5].
CLEAN_UP = ("import os, signal, sys, time\n"
            "def caught(number, frame):\n"
            "    open(sys.argv[3], 'w').close()\n"
            "    end = time.monotonic() + %d\n"
            "    while not os.path.exists(sys.argv[4]) and time.monotonic() < end:\n"
            "        time.sleep(0.02)\n"
            "    open(sys.argv[5], 'w').close()\n"
            "    sys.exit(0)\n"
            "signal.signal(signal.SIGTERM, caught)\n" % LIMIT + HOLD)
# Runs heavy-lock.py (argv[1])'s main on argv[3:] with its GRACE, the seconds it lets a stopped command clean up, set to
# argv[2].
SHORT_GRACE = ("import importlib.util, sys\n"
               "spec = importlib.util.spec_from_file_location('heavy_lock', sys.argv[1])\n"
               "module = importlib.util.module_from_spec(spec)\n"
               "spec.loader.exec_module(module)\n"
               "module.GRACE = float(sys.argv[2])\n"
               "sys.exit(module.main(sys.argv[3:]))\n")
# A synthetic pnpm: writes its process ID to $SYNTHETIC_PID, then becomes a 15-second sleep, so the ID is the command's.
SYNTHETIC_PNPM = ("#!/bin/sh\n"
                  "echo $$ > \"$SYNTHETIC_PID.tmp\"\n"
                  "mv \"$SYNTHETIC_PID.tmp\" \"$SYNTHETIC_PID\"\n"
                  "exec sleep 15\n")
# Stands in for the Python entry beside the real configured wrapper: runs the real core ($SYNTHETIC_LANE)
# main with its LOCK_DIR, DOTNET and settings check replaced, following the wrapper runner's DRIVER fixture,
# so it takes and reads none of the machine's real slots.
LANE_DRIVER = ("import importlib.util, os, signal, subprocess, sys, time\n" +
               "spec = importlib.util.spec_from_file_location('configured_runner', os.environ['SYNTHETIC_LANE'])\n" +
               "module = importlib.util.module_from_spec(spec)\n" +
               "spec.loader.exec_module(module)\n" +
               "module.KIT = os.path.dirname(os.environ['SYNTHETIC_PROJECT'])\n" +
               "module.SCRIPT_FOLDER = os.path.join(module.KIT, 'scripts')\n" +
               "module.FORCED_SCRIPT = None\nmodule.configure(os.environ['SYNTHETIC_PROJECT'])\n" +
               "module.user_home = lambda: os.environ['SYNTHETIC_HOME']\n" +
               "module.LOCK_DIR = os.environ['SYNTHETIC_LANE_DIR']\n" +
               "module.DOTNET = os.environ['SYNTHETIC_DOTNET']\n" +
               "module.protection_refusal = lambda: None\n" +
               "if os.environ.get('SYNTHETIC_SPAWN_BOUNDARY'):\n" +
               "    class Paused(subprocess.Popen):\n" +
               "        def __init__(self, *args, **options):\n" +
               "            super().__init__(*args, **options)\n" +
               "            if not args or args[0][0] != 'pnpm':\n                return\n" +
               "            end = time.monotonic() + 5\n" +
               "            while not os.path.exists(os.environ['SYNTHETIC_PID']):\n" +
               "                if time.monotonic() >= end:\n" +
               "                    raise RuntimeError('command did not start')\n" +
               "                time.sleep(0.01)\n" +
               "            boundary = os.environ['SYNTHETIC_SPAWN_BOUNDARY']\n" +
               "            with open(boundary + '.tmp', 'w') as f:\n" +
               "                f.write(str(os.getpid()))\n" +
               "            os.rename(boundary + '.tmp', boundary)\n" +
               "            while not signal.sigpending().intersection({signal.SIGINT, signal.SIGTERM, signal.SIGHUP}):\n" +
               "                if time.monotonic() >= end:\n" +
               "                    raise RuntimeError('outer lock did not forward termination')\n" +
               "                time.sleep(0.01)\n" +
               "    subprocess.Popen = Paused\n" +
               "args = sys.argv[1:]\n"
               "entry = args[:1] == ['--project-entry']\n"
               "sys.exit(module.main(args[1:] if entry else args, lock=True, project_entry=entry))\n")
LANE = os.path.join(here, "..")
with open(os.path.join(here, "..", "..", "project.json"), encoding="utf-8") as project_source:
    CONFIGURED_WRAPPER = os.path.basename(json.load(project_source)["heavyRuns"]["wrapper"])
CONFIGURED_SCRIPT = os.path.splitext(CONFIGURED_WRAPPER)[0].replace("-", "_") + ".py"
# Starts a child in its own group's company (the same group) that ignores SIGTERM and writes its process ID to argv[1],
# then waits as HOLD does: the child outlives the leader, which SIGTERM ends.
LEADER = ("import os, subprocess, sys, time\n"
          "child = ('import os, signal, sys, time\\n'\n"
          "         'signal.signal(signal.SIGTERM, signal.SIG_IGN)\\n'\n"
          "         'open(sys.argv[1] + \".tmp\", \"w\").write(str(os.getpid()))\\n'\n"
          "         'os.rename(sys.argv[1] + \".tmp\", sys.argv[1])\\n'\n"
          "         'time.sleep(%d)\\n')\n"
          "subprocess.Popen([sys.executable, '-I', '-c', child, sys.argv[1]])\n"
          "time.sleep(%d)\n" % (LIMIT, LIMIT))
# A heavy workload that keeps no slot descriptor (#1902): WORKLOAD <mode> <ready> <release> [<go>]. A worker mode points
# 0-2 at the null device, closes every inherited descriptor above 2 through the descriptor limit, exits 99 without its
# ready file if any is still open (listing /dev/fd or /proc/self/fd), then writes its process ID to <ready> and runs
# until <release> exists or LIMIT seconds pass. "worker" stays where it starts; "setsid" first leaves the session;
# "nested-group" first moves to a new process group of its own and ignores SIGTERM. A leader mode writes its own process
# ID to <ready>.leader, starts its worker (a distinct process) and waits for that worker's ready file: "leader" starts
# "worker", "setsid-leader" starts "setsid", and "stubborn" ignores SIGTERM and starts "nested-group". Then the leader
# exits 0 at once when <go> is "-", waits for <go> to exist and exits 0 otherwise, or, with no <go>, runs as the worker
# does (until <release>).
WORKLOAD = ("import os, resource, signal, subprocess, sys, time\n"
            "mode, ready, release = sys.argv[1:4]\n"
            "def publish(path, value):\n"
            "    with open(path + '.tmp', 'w') as f:\n"
            "        f.write(str(value))\n"
            "    os.rename(path + '.tmp', path)\n"
            "def wait_for(path):\n"
            "    end = time.monotonic() + %d\n"
            "    while not os.path.exists(path) and time.monotonic() < end:\n"
            "        time.sleep(0.02)\n"
            "def is_open(descriptor):\n"
            "    try:\n"
            "        os.fstat(descriptor)\n"
            "    except OSError:\n"
            "        return False\n"
            "    return True\n"
            "def close_inherited():\n"
            "    null = os.open(os.devnull, os.O_RDWR)\n"
            "    for descriptor in (0, 1, 2):\n"
            "        os.dup2(null, descriptor)\n"
            "    soft = resource.getrlimit(resource.RLIMIT_NOFILE)[0]\n"
            "    os.closerange(3, os.sysconf('SC_OPEN_MAX') if soft == resource.RLIM_INFINITY else soft)\n"
            "    folder = '/proc/self/fd' if sys.platform.startswith('linux') else '/dev/fd'\n"
            "    if [name for name in os.listdir(folder) if int(name) > 2 and is_open(int(name))]:\n"
            "        sys.exit(99)\n"
            "if mode in ('worker', 'setsid', 'nested-group'):\n"
            "    if mode == 'setsid':\n"
            "        os.setsid()\n"
            "    if mode == 'nested-group':\n"
            "        os.setpgid(0, 0)\n"
            "        signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
            "    close_inherited()\n"
            "    publish(ready, os.getpid())\n"
            "    wait_for(release)\n"
            "    sys.exit(0)\n"
            "if mode == 'stubborn':\n"
            "    signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
            "publish(ready + '.leader', os.getpid())\n"
            "worker = {'leader': 'worker', 'setsid-leader': 'setsid', 'stubborn': 'nested-group'}[mode]\n"
            "subprocess.Popen([sys.executable, '-I', os.path.abspath(__file__), worker, ready, release],\n"
            "                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
            "wait_for(ready)\n"
            "if len(sys.argv) < 5:\n"
            "    wait_for(release)\n"
            "elif sys.argv[4] != '-':\n"
            "    wait_for(sys.argv[4])\n"
            "sys.exit(0)\n" % LIMIT)
# Runs heavy-lock.py (argv[1])'s main on argv[3:] with a Popen that, once the command is started, waits for the file
# argv[2] (the command's ready file) and then pauses until killed: heavy-lock stopped right after the launch.
LAUNCH_PAUSE = (LAUNCH_DRIVER +
                "def after_launch(pid):\n"
                "    with open(sys.argv[2] + '.paused.tmp', 'w') as f:\n"
                "        f.write(str(pid))\n"
                "    os.rename(sys.argv[2] + '.paused.tmp', sys.argv[2] + '.paused')\n"
                "    time.sleep(%d)\n" % LIMIT + LAUNCH_HOOK +
                "sys.exit(module.main(sys.argv[3:]))\n")
# Runs heavy-lock.py (argv[1])'s main on argv[3:] with its release replaced: it writes this process's ID to argv[2] and
# pauses until killed, so heavy-lock stops after run() and its hand-off, before main() releases anything.
RELEASE_PAUSE = ("import importlib.util, os, sys, time\n"
                 "spec = importlib.util.spec_from_file_location('heavy_lock', sys.argv[1])\n"
                 "module = importlib.util.module_from_spec(spec)\n"
                 "spec.loader.exec_module(module)\n"
                 "def paused(*args, **options):\n"
                 "    with open(sys.argv[2] + '.tmp', 'w') as f:\n"
                 "        f.write(str(os.getpid()))\n"
                 "    os.rename(sys.argv[2] + '.tmp', sys.argv[2])\n"
                 "    time.sleep(%d)\n"
                 "module.release = paused\n"
                 "sys.exit(module.main(sys.argv[3:]))\n" % LIMIT)
# Runs heavy-lock.py (argv[1])'s main on argv[4:] with GRACE 0.2 and stop() wrapped: once the real stop() returns, it
# writes argv[2] and pauses until killed, so heavy-lock is still alive after stop() killed the command group.
STOP_PAUSE = ("import importlib.util, sys, time\n"
              "spec = importlib.util.spec_from_file_location('heavy_lock', sys.argv[1])\n"
              "module = importlib.util.module_from_spec(spec)\n"
              "spec.loader.exec_module(module)\n"
              "module.GRACE = 0.2\n"
              "real = module.stop\n"
              "def paused(*args, **options):\n"
              "    real(*args, **options)\n"
              "    open(sys.argv[2], 'w').close()\n"
              "    time.sleep(%d)\n"
              "module.stop = paused\n"
              "sys.exit(module.main(sys.argv[3:]))\n" % LIMIT)
# Runs heavy-lock.py (argv[1])'s main on argv[3:] with the macOS kernel snapshot replaced by literal tables: within each
# scan, the first snapshot holds only a foreign process A (start 1000) and later ones also hold S, a successor whose
# start 900 is earlier than A's, in the session being scanned. Once the file argv[2] exists, every snapshot holds only
# A. inspect gives A a foreign session and S the scanned session.
SUCCESSOR = ("import importlib.util, os, sys\n"
             "spec = importlib.util.spec_from_file_location('heavy_lock', sys.argv[1])\n"
             "module = importlib.util.module_from_spec(spec)\n"
             "spec.loader.exec_module(module)\n"
             "A, S, scanned, taken = 4100, 4200, [], []\n"
             "real = module.session_empty\n"
             "def session_empty(pid, take_snapshot, inspect):\n"
             "    scanned.append(pid)\n"
             "    taken.clear()\n"
             "    return real(pid, take_snapshot, inspect)\n"
             "def snapshot():\n"
             "    taken.append(1)\n"
             "    if os.path.exists(sys.argv[2]) or len(taken) == 1:\n"
             "        return [(A, (1000, 0))]\n"
             "    return [(A, (1000, 0)), (S, (900, 0))]\n"
             "def inspect(pid):\n"
             "    return (1, (1000, 0)) if pid == A else (scanned[-1], (900, 0))\n"
             "module.session_empty = session_empty\n"
             "module.snapshot = snapshot\n"
             "module.inspect_process = inspect\n"
             "sys.exit(module.main(sys.argv[3:]))\n")
# The 648-byte macOS kinfo_proc record: kp_proc.p_starttime (seconds, microseconds) at 0, p_stat at 36, p_pid at 40.
RECORD_SIZE = 648


def kinfo(pid, start, stat=2):
    """One kinfo_proc record of process `pid` started at (seconds, microseconds) `start`, in state `stat` (2 runs, 5 is
    a zombie)."""
    found = bytearray(RECORD_SIZE)
    struct.pack_into("qi", found, 0, *start)
    struct.pack_into("b", found, 36, stat)
    struct.pack_into("i", found, 40, pid)
    return bytes(found)


# macOS extended ACLs (#1858). On Linux a POSIX access ACL's named entries are effective only through its mask, which
# stat reports as the group mode bits the existing mode tests cover, so these tests run on macOS only.
DARWIN = unittest.skipUnless(sys.platform == "darwin", "macOS extended ACLs only: on Linux a named ACL entry is "
                             "effective only through the ACL mask, the group mode bits the mode check refuses")
OWNER_PRINCIPAL = uuid.UUID("ABCDEFAB-CDEF-ABCD-EFAB-CDEF0000000A").bytes  # matches only the file's owner
GROUP_PRINCIPAL = uuid.UUID("ABCDEFAB-CDEF-ABCD-EFAB-CDEF00000010").bytes  # the file's owning group
EVERYONE = uuid.UUID("ABCDEFAB-CDEF-ABCD-EFAB-CDEF0000000C").bytes
NOBODY_PRINCIPAL = uuid.UUID("ABCDEFAB-CDEF-ABCD-EFAB-CDEFFFFFFFFE").bytes  # matches no requester
UNKNOWN_GUID = uuid.UUID("0F1E2D3C-4B5A-6978-8796-A5B4C3D2E1F0").bytes  # no user or group has it
ALLOW, DENY = 1, 2  # KAUTH_ACE_PERMIT, KAUTH_ACE_DENY
LIST, ADD_FILE, SEARCH, DELETE_CHILD = 1 << 1, 1 << 2, 1 << 3, 1 << 6
READ_ATTRIBUTES, READ_EXTATTRIBUTES, READ_SECURITY = 1 << 7, 1 << 9, 1 << 11
GENERIC_READ = 1 << 24  # KAUTH_ACE_GENERIC_READ
UNRECOGNIZED = 1 << 0  # outside every recognized right
OWNER_RIGHTS = LIST | ADD_FILE | SEARCH | DELETE_CHILD | READ_ATTRIBUTES | READ_EXTATTRIBUTES | READ_SECURITY
OWNER_TEXT = "list,add_file,search,delete_child,readattr,readextattr,readsecurity"
GRANTS = "is open to other users (ACL grants another identity access)"
UNDETERMINED = "can't be shown private (ACL access for another identity can't be determined)"
SENTINEL = "import sys\nopen(sys.argv[1], 'w').close()\n"  # a command that creates the file argv[1]


@functools.lru_cache(maxsize=None)
def system_library():
    """libSystem, for writing native ACLs and finding GUIDs in the tests."""
    lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
    lib.acl_copy_int_native.restype = ctypes.c_void_p
    lib.acl_copy_int_native.argtypes = [ctypes.c_void_p]
    lib.acl_set_fd_np.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_int]
    lib.acl_free.argtypes = [ctypes.c_void_p]
    lib.mbr_uid_to_uuid.argtypes = [ctypes.c_uint32, ctypes.c_char_p]
    lib.mbr_gid_to_uuid.argtypes = [ctypes.c_uint32, ctypes.c_char_p]
    return lib


def user_guid(uid):
    found = ctypes.create_string_buffer(16)
    if system_library().mbr_uid_to_uuid(uid, found):
        raise OSError("no GUID for uid %d" % uid)
    return found.raw


def group_guid(gid):
    found = ctypes.create_string_buffer(16)
    if system_library().mbr_gid_to_uuid(gid, found):
        raise OSError("no GUID for gid %d" % gid)
    return found.raw


def me():
    return user_guid(os.getuid())


def nobody():
    return user_guid(pwd.getpwnam("nobody").pw_uid)


def daemon():
    return user_guid(pwd.getpwnam("daemon").pw_uid)


def staff():
    return group_guid(grp.getgrnam("staff").gr_gid)


def membership(*members, complete=True):
    """A controlled membership source answering (`members`, `complete`) for every group."""
    return unittest.mock.Mock(return_value=(tuple(members), complete))


def failing(real, call, result, code=0):
    """`real`, except that its `call`-th call (1 for the first) sets errno `code` and returns `result`."""
    calls = []

    def fake(*args):
        calls.append(args)
        if len(calls) == call:
            ctypes.set_errno(code)
            return result
        return real(*args)
    return fake


def rewritten(real, offset, data, written=None):
    """`real` acl_copy_ext_native, then `data` written over the external form at `offset`; it returns
    written(the real result) when `written` is given."""
    def fake(buffer, acl, size):
        found = real(buffer, acl, size)
        ctypes.memmove(ctypes.addressof(buffer) + offset, data, len(data))
        return found if written is None else written(found)
    return fake


def resolving(real, guid, code=0, ident=0, kind=-1):
    """`real` mbr_uuid_to_id, except that for `guid` it answers `code` with the id `ident` of type `kind`."""
    def fake(found, ident_out, kind_out):
        if bytes(found) != guid:
            return real(found, ident_out, kind_out)
        ident_out._obj.value, kind_out._obj.value = ident, kind
        return code
    return fake


def load_module():
    spec = importlib.util.spec_from_file_location("heavy_lock", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def default_interrupt():
    signal.signal(signal.SIGINT, signal.SIG_DFL)


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def close_all(files, descriptors):
    """Closes each file object in `files`, then each descriptor in `descriptors` still open, and empties both lists, so
    a test leaves nothing open even when the code under test leaked it."""
    for found in files:
        found.close()
    for descriptor in descriptors:
        try:
            os.close(descriptor)
        except OSError:
            pass  # already closed, by the code under test or by closing its file object above
    files.clear()
    descriptors.clear()


def dead_pid():
    """The process ID of a process that has ended and been reaped."""
    done = subprocess.Popen([sys.executable, "-I", "-c", "pass"])
    done.wait()
    return done.pid


class TreeCase(unittest.TestCase):
    """A temporary checkout holding .process/scripts/heavy-lock.py, its wrapper when present, and `project`."""
    project = MINIMAL
    settings = {"slots": 2}  # one development slot plus the reserved QA slot

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        scripts = os.path.join(self.tmp, ".process", "scripts")
        os.makedirs(scripts)
        self.script = os.path.join(scripts, "heavy-lock.py")
        shutil.copy(SCRIPT, self.script)
        self.wrapper = os.path.join(scripts, "heavy-lock")
        if os.path.exists(WRAPPER):
            shutil.copy2(WRAPPER, self.wrapper)
        self.write_project(self.project)
        self.lock_dir = os.path.join(self.tmp, "lock")
        self.settings_folder = os.path.join(self.tmp, "director")
        os.mkdir(self.settings_folder)
        self.settings_path = os.path.join(self.settings_folder, "heavy-lock.json")
        self.write_settings(dict({"lockDir": self.lock_dir}, **self.settings))
        self.processes, self.releases, self.count = [], [], 0
        self.addCleanup(self.stop_all)

    def write_project(self, project):
        with open(os.path.join(self.tmp, ".process", "project.json"), "w") as f:
            f.write(project if isinstance(project, str) else json.dumps(project))

    def write_settings(self, settings):
        with open(self.settings_path, "w") as f:
            f.write(settings if isinstance(settings, str) else json.dumps(settings))

    def env(self, **extra):
        found = {key: value for key, value in os.environ.items()
                 if key not in ("HEAVY_LOCK_SETTINGS", "HEAVY_LOCK_HOLDER", "DIRECTOR_SETTINGS_DIR")}
        found["DIRECTOR_SETTINGS_DIR"] = self.settings_folder
        found.update(extra)
        return found

    def start(self, args, env=None, program=None):
        process = subprocess.Popen((program or [sys.executable, "-I", "-B", self.script]) + args, cwd=self.tmp,
                                   env=env or self.env(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                   preexec_fn=default_interrupt)
        self.processes.append(process)
        return process

    def run_lock(self, args, env=None, program=None):
        """(exit code, stdout, stderr lines) of heavy-lock on `args`."""
        process = self.start(args, env, program)
        out, err = process.communicate(timeout=LIMIT)
        return process.returncode, out, err.splitlines()

    def hold_command(self):
        """(the HOLD command, its ready file, its release file)."""
        self.count += 1
        ready = os.path.join(self.tmp, "ready-%d" % self.count)
        release = os.path.join(self.tmp, "release-%d" % self.count)
        self.releases.append(release)
        hold = os.path.join(self.tmp, "hold.py")
        if not os.path.exists(hold):
            with open(hold, "w") as f:
                f.write(HOLD)
        return [sys.executable, "-I", hold, ready, release], ready, release

    def wait_for(self, path):
        end = time.monotonic() + LIMIT
        while not os.path.exists(path):
            self.assertLess(time.monotonic(), end, "timed out waiting for %s" % path)
            time.sleep(0.02)
        with open(path) as f:
            return int(f.read())

    def wait_gone(self, pid):
        """Waits until process `pid` has ended and been reaped."""
        end = time.monotonic() + LIMIT
        while alive(pid):
            self.assertLess(time.monotonic(), end, "timed out waiting for process %d to end" % pid)
            time.sleep(0.02)

    def wait_free(self, slot):
        """Waits until no process holds the flock of the lock folder's file `slot`, taking and dropping it once."""
        end = time.monotonic() + LIMIT
        while True:
            with open(os.path.join(self.lock_dir, slot), "a+") as found:
                try:
                    fcntl.flock(found, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    return
                except BlockingIOError:
                    pass
            self.assertLess(time.monotonic(), end, "timed out waiting for %s to be released" % slot)
            time.sleep(0.02)

    def reclaimed(self, slot, pid, command):
        """The line a run prints when it takes `slot` from the stale holder `pid` running `command`."""
        return "heavy-lock: reclaimed %s from a stale holder whose process is gone" % self.holder(slot, pid, command)

    def hold(self, wait=0, env=None):
        """A heavy-lock process holding a HOLD: (the process, the HOLD's command, its pid, its release file)."""
        command, ready, release = self.hold_command()
        process = self.start(["--wait", str(wait)] + command, env)
        return process, command, self.wait_for(ready), release

    def main_in_process(self, args, load, env=None):
        """(exit code, stderr lines) of the module's main on `args` with this tree's project.json and `env`, while the
        1-minute load average reads `load`."""
        module, lines = load_module(), []
        with unittest.mock.patch.object(module, "PROJECT", os.path.join(self.tmp, ".process", "project.json")), \
                unittest.mock.patch.object(module.os, "getloadavg", return_value=(load, 0, 0)), \
                unittest.mock.patch.object(module, "say", lines.append), \
                unittest.mock.patch.object(module.signal, "signal"):
            code = module.main(args, env or self.env())
        return code, lines

    def finish(self, process):
        """(exit code, stdout, stderr lines) of a started process."""
        out, err = process.communicate(timeout=LIMIT)
        return process.returncode, out, err.splitlines()

    def stop_all(self):
        for release in self.releases:
            with open(release, "w"):
                pass
        for process in self.processes:
            try:
                process.communicate(timeout=LIMIT)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()

    def holder(self, slot, pid, command):
        return "%s pid %d running %s" % (slot, pid, " ".join(command))

    def slot_text(self, number):
        with open(os.path.join(self.lock_dir, "slot-%d" % number)) as f:
            return f.read()

    def not_ordinary_files(self):
        """{name: path} of files that aren't ordinary ones: a FIFO no one writes, /dev/zero, and a link to each."""
        fifo = os.path.join(self.tmp, "fifo.json")
        if not os.path.exists(fifo):
            os.mkfifo(fifo, 0o600)
            os.symlink(fifo, os.path.join(self.tmp, "fifo-link.json"))
            os.symlink("/dev/zero", os.path.join(self.tmp, "zero-link.json"))
        return {"a FIFO": fifo, "/dev/zero": "/dev/zero", "a link to a FIFO": os.path.join(self.tmp, "fifo-link.json"),
                "a link to /dev/zero": os.path.join(self.tmp, "zero-link.json")}


class RunTests(TreeCase):
    """main: runs the command while holding the lock, passing its exit code and output on."""

    def test_it_runs_the_command_with_its_exit_code_and_output(self):
        self.assertEqual((7, "ran\n", []),
                         self.run_lock([sys.executable, "-I", "-c", "print('ran'); raise SystemExit(7)"]))

    def test_the_command_holds_the_slot_while_it_runs_and_releases_it_on_exit(self):
        process, command, pid, release = self.hold()
        record = json.loads(self.slot_text(1))
        with open(release, "w"):
            pass
        code = self.finish(process)
        self.assertEqual(({"pid": process.pid, "command": command}, (0, "", []), ""),
                         (record, code, self.slot_text(1)))

    def test_a_failing_command_releases_the_slot(self):
        code = self.run_lock([sys.executable, "-I", "-c", "raise SystemExit(1)"])
        self.assertEqual(((1, "", []), ""), (code, self.slot_text(1)))
        self.assertEqual((0, "", []), self.run_lock(["--wait", "0", sys.executable, "-I", "-c", "pass"]))


class MinimalProjectTests(TreeCase):
    """main with a minimal project.json, no optional key: the arguments run as given, with no added output."""

    def test_a_minimal_project_json_runs_the_command_with_no_added_output(self):
        self.assertEqual((0, "hello\n", []), self.run_lock([sys.executable, "-I", "-c", "print('hello')"]))

    def test_no_settings_file_uses_the_defaults(self):
        module = load_module()
        found, empty = [], os.path.join(self.tmp, "empty")
        os.mkdir(empty)
        for folder in (empty, os.path.join(self.tmp, "missing")):
            try:
                found.append(module.load_settings({"DIRECTOR_SETTINGS_DIR": folder}))
            except module.Failure as error:
                found.append(str(error))
        self.assertEqual(([{}, {}], None), (found, module.ceiling({}, datetime.datetime(2026, 1, 1))))


# Prints, as JSON, HEAVY_LOCK_HOLDER and what its descriptor is in this process: [the variable, whether the descriptor
# is the same file as the path it names, whether this process's own flock on it still succeeds (it holds it), whether
# another open of the path can't flock it (it is held), the arguments].
PROOF_PROBE = ("import fcntl, json, os, sys\n"
               "value = os.environ['HEAVY_LOCK_HOLDER']\n"
               "number, pid, path = value.split(':', 2)\n"
               "same = os.fstat(int(number)).st_ino == os.stat(path).st_ino\n"
               "try:\n    fcntl.flock(int(number), fcntl.LOCK_EX | fcntl.LOCK_NB)\n    ours = True\n"
               "except BlockingIOError:\n    ours = False\n"
               "other = os.open(path, os.O_RDONLY)\n"
               "try:\n    fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)\n    blocked = False\n"
               "except BlockingIOError:\n    blocked = True\n"
               "print(json.dumps([value, same, ours, blocked, sys.argv[1:]]))\n")


class ProofTests(TreeCase):
    """#1869: the run heavy-lock starts inherits the held slot file's descriptor, and HEAVY_LOCK_HOLDER names it as
    "<descriptor>:<heavy-lock's pid>:<the slot file's path>", so the configured wrapper recognizes outer admission."""
    marker = {"SYNTHETIC_REVIEWER": "yes"}
    project = dict(MINIMAL, heavyRuns={"wrapper": "tools/wrap.py", "slots": 2, "reviewerEnv": marker})

    def setUp(self):
        super().setUp()
        tools = os.path.join(self.tmp, "tools")
        os.makedirs(tools)
        wrap = os.path.join(tools, "wrap.py")
        with open(wrap, "w") as f:
            f.write("#!%s\n%s" % (sys.executable, PROOF_PROBE))
        os.chmod(wrap, 0o755)

    def proof(self, slot, env=None):
        process = self.start(["--load", "a b"], env)
        code, out, err = self.finish(process)
        self.assertEqual((0, []), (code, err))
        value, same, ours, blocked, args = json.loads(out)
        number, pid, path = value.split(":", 2)
        self.assertEqual((process.pid, os.path.join(self.lock_dir, slot), True, True, True, ["--load", "a b"]),
                         (int(pid), path, number.isdigit() and int(number) > 2, same and ours, blocked, args))

    def test_the_wrapper_inherits_the_held_slot_and_its_variable_names_it(self):
        self.proof("slot-1")

    def test_a_caller_reviewer_marker_still_inherits_a_development_slot(self):
        self.proof("slot-1", self.env(SYNTHETIC_REVIEWER="yes"))

    def test_a_held_slot_file_that_is_gone_refuses_with_2_and_runs_nothing(self):
        module = load_module()
        module.PROJECT = os.path.join(self.tmp, ".process", "project.json")
        slot, lines, ran = os.path.join(self.lock_dir, "slot-1"), [], []
        real_record = module.record

        def vanish(held, command):
            real_record(held, command)
            os.unlink(slot)

        with unittest.mock.patch.object(module, "record", vanish), \
                unittest.mock.patch.object(module, "run", lambda *args: ran.append(args)), \
                unittest.mock.patch.object(module, "say", lines.append):
            code = module.main(["a"], self.env())
        self.assertEqual((2, [], ["heavy-lock: the held slot file is gone from %s" % self.lock_dir]),
                         (code, ran, lines))

    def test_a_link_in_the_lock_folder_that_leads_nowhere_doesnt_stop_the_proof(self):
        os.mkdir(self.lock_dir, 0o700)
        os.symlink(os.path.join(self.tmp, "nowhere"), os.path.join(self.lock_dir, "aaa"))
        self.proof("slot-1")

    def test_a_command_with_no_wrapper_inherits_it_too(self):
        self.write_project(MINIMAL)
        process = self.start([sys.executable, "-I", "-c", PROOF_PROBE])
        code, out, err = self.finish(process)
        value, same, ours, blocked, args = json.loads(out)
        self.assertEqual((0, [], process.pid, True, True, True), (code, err, int(value.split(":", 2)[1]), same, ours,
                                                                  blocked))
    def test_the_project_wrapper_runs_with_the_arguments_inside_the_lock(self):
        for wrapper in ("tools/wrap.py", " wrapper name ", "wrappér-猫", "wrapper-😀"):
            with self.subTest(wrapper=wrapper):
                if wrapper != "tools/wrap.py":
                    os.symlink("tools/wrap.py", os.path.join(self.tmp, wrapper))
                self.write_project(dict(MINIMAL, heavyRuns=dict(self.project["heavyRuns"], wrapper=wrapper)))
                self.proof("slot-1")  # Retain all four accepted names with the current inherited proof and argv assertions.


class CapacityTests(TreeCase):
    """attempt: capacity holders at once; one more waits, and on timeout exits 3 naming each holder."""

    def test_capacity_one_lets_one_run_and_refuses_a_second(self):
        process, command, pid, release = self.hold()
        code = self.run_lock(["--wait", "0", sys.executable, "-I", "-c", "print('second')"])
        self.assertEqual((3, "", ["heavy-lock: refused after waiting 0 s: all 1 slots are held: "
                                  + self.holder("slot-1", process.pid, command)]), code)

    def test_capacity_two_lets_two_run_and_refuses_a_third(self):
        self.write_settings({"lockDir": self.lock_dir, "slots": 3})
        first, command1, pid1, release1 = self.hold()
        second, command2, pid2, release2 = self.hold()
        code = self.run_lock(["--wait", "0", sys.executable, "-I", "-c", "print('third')"])
        self.assertEqual((3, "", ["heavy-lock: refused after waiting 0 s: all 2 slots are held: "
                                  + self.holder("slot-1", first.pid, command1) + "; "
                                  + self.holder("slot-2", second.pid, command2)]), code)


class ProjectTuningTests(TreeCase):
    """tuning: slots and the load-ceiling table come from project.json's heavyRuns; each key in the machine settings
    file overrides the project's, read again at every launch."""
    project = dict(MINIMAL, heavyRuns={"slots": 3})
    settings = {}
    ceilings = [{"from": "00:00", "to": "12:00", "ceiling": 25}, {"from": "12:00", "to": "00:00", "ceiling": 25}]

    def test_project_slots_let_that_many_development_runs_hold_the_lock(self):
        self.hold()
        self.assertEqual((0, "", []), self.run_lock(["--wait", "0", sys.executable, "-I", "-c", "pass"]))

    def test_the_project_load_ceiling_holds_a_development_run(self):
        self.write_project(dict(MINIMAL, heavyRuns={"slots": 2, "timeZone": "America/New_York",
                                                    "loadCeilings": self.ceilings}))
        self.assertEqual((3, ["heavy-lock: refused after waiting 0 s: the 1-minute load 40.00 is over the ceiling 25"]),
                         self.main_in_process(["--wait", "0", sys.executable, "-I", "-c", "pass"], 40))

    def test_a_settings_key_overrides_the_project_key_at_the_next_launch(self):
        self.write_project(dict(MINIMAL, heavyRuns={"slots": 2}))
        process, command, pid, release = self.hold()
        self.write_settings({"lockDir": self.lock_dir, "slots": 3})
        self.assertEqual((0, "", []), self.run_lock(["--wait", "0", sys.executable, "-I", "-c", "pass"]))
        self.write_project(dict(MINIMAL, heavyRuns={"slots": 3}))
        self.write_settings({"lockDir": self.lock_dir, "slots": 2})
        self.assertEqual((3, "", ["heavy-lock: refused after waiting 0 s: all 1 slots are held: "
                                  + self.holder("slot-1", process.pid, command)]),
                         self.run_lock(["--wait", "0", sys.executable, "-I", "-c", "pass"]))


class ReviewerLaneTests(TreeCase):
    """Legacy reviewer markers never grant reserved admission; actual issuer cases are in run_qa_slots.py."""
    marker = {"SYNTHETIC_REVIEWER": "yes"}
    project = dict(MINIMAL, heavyRuns={"slots": 2, "reviewerEnv": marker})
    ceilings = ProjectTuningTests.ceilings

    def reviewer(self, value="yes"):
        return self.env(SYNTHETIC_REVIEWER=value)

    def test_a_development_run_at_capacity_blocks_every_caller_reviewer_marker(self):
        process, command, pid, release = self.hold()
        refused = (3, "", ["heavy-lock: refused after waiting 0 s: all 1 slots are held: "
                           + self.holder("slot-1", process.pid, command)])
        for value, expected in (("yes", refused), ("Yes", refused), ("yes ", refused), ("", refused)):
            with self.subTest(value=value):
                self.assertEqual(expected, self.run_lock(["--wait", "0", sys.executable, "-I", "-c", "pass"],
                                                         env=self.reviewer(value)))

    def test_two_reviewer_variables_never_grant_admission_even_when_both_are_set(self):
        self.write_project(dict(MINIMAL, heavyRuns={"slots": 2, "reviewerEnv": dict(self.marker, SYNTHETIC_LANE="b")}))
        process, command, pid, release = self.hold()
        refused = (3, "", ["heavy-lock: refused after waiting 0 s: all 1 slots are held: "
                           + self.holder("slot-1", process.pid, command)])
        for extra, expected in (({"SYNTHETIC_REVIEWER": "yes"}, refused), ({"SYNTHETIC_LANE": "b"}, refused),
                                ({"SYNTHETIC_REVIEWER": "yes", "SYNTHETIC_LANE": "b"}, refused)):
            with self.subTest(extra=extra):
                self.assertEqual(expected, self.run_lock(["--wait", "0", sys.executable, "-I", "-c", "pass"],
                                                         env=self.env(**extra)))

    def test_a_caller_marker_uses_the_same_development_capacity(self):
        self.write_settings({"lockDir": self.lock_dir, "slots": 3})
        self.hold(env=self.reviewer())
        self.hold()
        self.assertEqual(3, self.run_lock(["--wait", "0", sys.executable, "-I", "-c", "pass"])[0])
        self.assertFalse(os.path.exists(os.path.join(self.lock_dir, "reviewer-1")))

    def test_a_second_caller_marker_waits_for_the_development_slot(self):
        process, command, pid, release = self.hold(env=self.reviewer())
        self.assertEqual((3, "", ["heavy-lock: refused after waiting 0 s: all 1 slots are held: "
                                  + self.holder("slot-1", process.pid, command)]),
                         self.run_lock(["--wait", "0", sys.executable, "-I", "-c", "pass"], env=self.reviewer()))

    def test_project_cannot_add_a_second_reserved_slot(self):
        self.write_project(dict(MINIMAL, heavyRuns={"slots": 3, "reviewerSlots": 2, "reviewerEnv": self.marker}))
        code, out, err = self.run_lock(["--wait", "0", sys.executable, "-I", "-c", "pass"], env=self.reviewer())
        self.assertEqual((2, "", False), (code, out, os.path.exists(self.lock_dir)))
        self.assertIn("reviewerSlots must be exactly 1", err[0])

    def test_the_load_ceiling_holds_a_caller_supplied_reviewer_marker(self):
        self.write_project(dict(MINIMAL, heavyRuns={"slots": 2, "loadCeilings": self.ceilings,
                                                    "reviewerEnv": self.marker}))
        self.assertEqual((3, ["heavy-lock: refused after waiting 0 s: the 1-minute load 40.00 is over the ceiling 25"]),
                         self.main_in_process(["--wait", "0", sys.executable, "-I", "-c", "pass"], 40,
                                                       env=self.reviewer()))


class WaitTests(TreeCase):
    """acquire: a caller over capacity says it waits, runs once a slot frees and reports the time as waiting time;
    on timeout it exits 3 naming the holders."""

    def test_a_waiting_caller_runs_once_the_slot_frees_and_reports_waiting_time(self):
        process, command, pid, release = self.hold()
        waiting = self.start(["--wait", "%d" % LIMIT, sys.executable, "-I", "-c", "print('second')"])
        first = waiting.stderr.readline().rstrip("\n")  # it has started to wait, however slowly it started
        time.sleep(0.5)
        with open(release, "w"):
            pass
        code, out, err = self.finish(waiting)
        err = [first] + err
        self.assertEqual((0, "second\n", 2), (code, out, len(err)))
        self.assertEqual("heavy-lock: waiting up to %d s: all 1 slots are held: %s"
                         % (LIMIT, self.holder("slot-1", process.pid, command)), err[0])
        self.assertRegex(err[1], r"^heavy-lock: waited [0-9]+\.[0-9] s for a slot \(waiting time, not working time\)$")
        self.assertGreaterEqual(float(err[1].split()[2]), 0.4)

    def test_the_wait_times_out_after_the_given_seconds_naming_the_holder(self):
        process, command, pid, release = self.hold()
        start = time.monotonic()
        code = self.run_lock(["--wait", "1", sys.executable, "-I", "-c", "print('second')"])
        elapsed = time.monotonic() - start
        holder = self.holder("slot-1", process.pid, command)
        self.assertEqual((3, "", ["heavy-lock: waiting up to 1 s: all 1 slots are held: " + holder,
                                  "heavy-lock: refused after waiting 1 s: all 1 slots are held: " + holder]), code)
        self.assertGreaterEqual(elapsed, 1)

    def test_project_wait_seconds_is_the_default_wait(self):
        process, command, pid, release = self.hold()
        self.write_project(dict(MINIMAL, heavyRuns={"wrapper": "none", "slots": 2, "waitSeconds": 0,
                                                    "commands": [["x"]]}))
        code = self.run_lock(["x"])
        self.assertEqual((3, "", ["heavy-lock: refused after waiting 0 s: all 1 slots are held: "
                                  + self.holder("slot-1", process.pid, command)]), code)


class RecordDiagnosticTests(TreeCase):
    """The same bounded record variants retain controlled held/stale outcomes and existing formatting semantics."""

    def outcomes(self, record, holder):
        os.makedirs(self.lock_dir, mode=0o700, exist_ok=True)
        path = os.path.join(self.lock_dir, "slot-1")
        for state in ("held", "stale"):
            with self.subTest(state=state):
                with open(path, "wb") as f:
                    f.write(record)
                held = open(path, "rb") if state == "held" else None
                try:
                    if held:
                        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    result = self.run_lock(["--wait", "0", sys.executable, "-I", "-c", "print('ran')"])
                    diagnostic = "slot-1 " + holder
                    expected = ((3, "", ["heavy-lock: refused after waiting 0 s: all 1 slots are held: " + diagnostic])
                                if held else (0, "ran\n", ["heavy-lock: reclaimed " + diagnostic +
                                                         " from a stale holder whose process is gone"]))
                    self.assertEqual(expected, result)
                    if not held:
                        self.assertEqual("", self.slot_text(1))
                finally:
                    if held:
                        held.close()
                with open(path, "rb") as released:
                    fcntl.flock(released, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_pid_variants_preserve_existing_diagnostics(self):
        for value, formatted in (("1", "1"), ("-2", "-2"), ("1.9", "1"), ("-1.9", "-1"),
                                 ("1e3", "1000"), ("0", "0"), ("true", "1"), ("false", "0"),
                                 ("1e400", None), ("-1e400", None), ("NaN", None), ("Infinity", None),
                                 ("-Infinity", None), ("null", None), ('"1"', None), ("[]", None), ("{}", None)):
            with self.subTest(pid=value):
                self.outcomes(('{"pid":' + value + ',"command":["old"]}').encode(),
                              "an unreadable holder record" if formatted is None else "pid %s running old" % formatted)

    def test_command_variants_preserve_existing_diagnostics(self):
        for value, formatted in ((None, None), (1, None), (True, None), ([1], None), ([["x"]], None),
                                 ([], ""), ("ab", "a b"), ({"old": 1}, "old"),
                                 ([None, 0, False, [], {}, ""], "'' '' '' '' '' ''"), (["old"], "old"),
                                 (["λ", "🙂"], "'λ' '🙂'"), (["x" * 9000], "x" * 9000),
                                 (["old"] * 20, " ".join(["old"] * 20)), (["a\nb"], "'a\nb'")):
            with self.subTest(command=value):
                holder = "an unreadable holder record" if formatted is None else "pid 1 running " + formatted
                if "\n" in holder:
                    holder = repr(holder)
                self.outcomes(json.dumps({"pid": 1, "command": value}).encode(), holder)

    def test_missing_fields_and_non_object_records_are_unreadable(self):
        for value in ({}, {"pid": 1}, {"command": []}, None, 1, "record", []):
            with self.subTest(record=value):
                self.outcomes(json.dumps(value).encode(), "an unreadable holder record")


class StaleTests(TreeCase):
    """try_slot: a slot whose holder's process is gone but whose record remains is reclaimed and reported."""

    def test_a_stale_record_with_decoder_failure_is_reclaimed_with_a_valid_diagnostic(self):
        os.makedirs(self.lock_dir, 0o700)
        records = (b'{"pid":1,"command":' + b'[' * 2000 + b'0' + b']' * 2000 + b'}', b'\xff')
        for record in records:
            with self.subTest(record="deep" if len(record) > 1 else "non-UTF8"):
                with open(os.path.join(self.lock_dir, "slot-1"), "wb") as f:
                    f.write(record)
                code = self.run_lock(["--wait", "0", sys.executable, "-I", "-c", "print('ran')"])
                self.assertEqual((0, "ran\n", ["heavy-lock: reclaimed slot-1 an unreadable holder record "
                                              "from a stale holder whose process is gone"]), code)
                self.assertEqual("", self.slot_text(1))

    def test_a_stale_holder_is_reclaimed_and_reported(self):
        os.makedirs(self.lock_dir, 0o700)
        pid = dead_pid()
        with open(os.path.join(self.lock_dir, "slot-1"), "w") as f:
            f.write(json.dumps({"pid": pid, "command": ["old", "run"]}))
        code = self.run_lock(["--wait", "0", sys.executable, "-I", "-c", "print('ran')"])
        self.assertEqual((0, "ran\n", ["heavy-lock: reclaimed slot-1 pid %d running old run from a stale holder "
                                       "whose process is gone" % pid]), code)
        self.assertEqual("", self.slot_text(1))


class InterruptTests(TreeCase):
    """main and run: an interrupt while the command runs kills its process group and releases the slot (exit 130);
    while waiting, it stops waiting and holds nothing."""

    def signal_holder(self, number):
        """(heavy-lock's exit code, stdout, stderr lines, whether it ended within EXIT seconds, whether its HOLD
        outlived it, the slot's record) after a holder gets signal `number`; the HOLD is released only after that is
        read, so stdout can close. A HOLD left running runs until LIMIT, far past EXIT."""
        process, command, pid, release = self.hold()
        process.send_signal(number)
        try:
            process.wait(timeout=EXIT)
            ended = True
        except subprocess.TimeoutExpired:
            ended = False
        end = time.monotonic() + 2
        while alive(pid) and time.monotonic() < end:
            time.sleep(0.02)
        outlived = alive(pid)
        with open(release, "w"):
            pass
        return self.finish(process) + (ended, outlived, self.slot_text(1))

    def test_an_interrupt_while_running_kills_the_command_and_releases_the_slot(self):
        self.assertEqual((130, "", [], True, False, ""), self.signal_holder(signal.SIGINT))
        self.assertEqual((0, "", []), self.run_lock(["--wait", "0", sys.executable, "-I", "-c", "pass"]))

    def grandchild_after(self, number, trap):
        """(heavy-lock's exit code, whether the command's background grandchild is still alive after EXIT seconds, the
        slot's record) after heavy-lock gets signal `number` while the command has started that grandchild, which
        inherits the slot's descriptor (close_fds off) and, when `trap`, ignores SIGTERM."""
        script = os.path.join(self.tmp, "grandchild.py")
        with open(script, "w") as f:
            f.write(GRANDCHILD)
        self.count += 1
        ready = os.path.join(self.tmp, "grandchild-%d" % self.count)
        process = self.start(["--wait", "0", sys.executable, "-I", script, ready, "trap" if trap else "plain"])
        pid = self.wait_for(ready)

        def kill_survivor():
            if alive(pid):
                os.kill(pid, signal.SIGKILL)  # by its process ID

        self.addCleanup(kill_survivor)
        process.send_signal(number)
        code = self.finish(process)[0]
        end = time.monotonic() + EXIT
        while alive(pid) and time.monotonic() < end:
            time.sleep(0.02)
        return code, alive(pid), self.slot_text(1)

    def test_an_interrupt_kills_the_commands_whole_group_so_a_grandchild_never_keeps_the_slot(self):
        for label, number, trap, code in (("SIGTERM", signal.SIGTERM, False, 143), ("SIGINT", signal.SIGINT, False, 130),
                                          ("SIGTERM, which the grandchild ignores", signal.SIGTERM, True, 143)):
            with self.subTest(label):
                self.assertEqual((code, False, ""), self.grandchild_after(number, trap))
                self.assertEqual((0, "", []), self.run_lock(["--wait", "0", sys.executable, "-I", "-c", "pass"]))

    def test_an_interrupt_while_waiting_stops_waiting_and_holds_nothing(self):
        first, command, pid, release = self.hold()
        waiting = self.start(["--wait", "%d" % LIMIT, sys.executable, "-I", "-c", "print('second')"],
                             program=[sys.executable, "-I", "-c",
                                      "import runpy,sys,time; time.sleep(1); " +
                                      "path=sys.argv.pop(1); runpy.run_path(path, run_name='__main__')", self.script])
        first_line = waiting.stderr.readline().rstrip("\n")
        self.assertIn("heavy-lock: waiting up to", first_line)
        waiting.send_signal(signal.SIGINT)
        code, out, err = self.finish(waiting)
        err = [first_line] + err
        with open(release, "w"):
            pass
        self.finish(first)
        self.assertEqual((130, "", 1, ""), (code, out, len(err), self.slot_text(1)))
        self.assertEqual((0, "", []), self.run_lock(["--wait", "0", sys.executable, "-I", "-c", "pass"]))

    def test_sigterm_while_running_kills_the_command_and_releases_the_slot(self):
        self.assertEqual((143, "", [], True, False, ""), self.signal_holder(signal.SIGTERM))

    def test_sighup_while_running_kills_the_command_and_releases_the_slot(self):
        self.assertEqual((129, "", [], True, False, ""), self.signal_holder(signal.SIGHUP))

    def signal_at_spawn(self, number):
        """(heavy-lock's exit code, stdout, stderr lines, whether its HOLD outlived it, the slot's record) when signal
        `number` reaches heavy-lock just after the HOLD starts, before heavy-lock waits on it (#1751, Codex). The HOLD
        writes to no pipe of heavy-lock's, so a HOLD left running can't hold its output open."""
        command, ready, release = self.hold_command()
        command = [sys.executable, "-I", "-c", QUIET] + command
        driver = os.path.join(self.tmp, "signal-at-spawn.py")
        with open(driver, "w") as f:
            f.write(SIGNAL_AT_SPAWN)
        spawned = os.path.join(self.tmp, "spawned-%d" % self.count)
        result = self.run_lock([self.script, str(int(number)), spawned, "--wait", "0"] + command,
                               program=[sys.executable, "-I", "-B", driver])
        return result + (alive(self.wait_for(spawned)), self.slot_text(1))

    def test_an_interrupt_as_the_command_starts_kills_it_and_frees_the_slot(self):
        for number, code in ((signal.SIGINT, 130), (signal.SIGTERM, 143), (signal.SIGHUP, 129)):
            with self.subTest(signal=number.name):
                self.assertEqual((code, "", [], False, ""), self.signal_at_spawn(number))
                self.assertEqual((0, "", []), self.run_lock(["--wait", "0", sys.executable, "-I", "-c", "pass"]))

    def test_the_command_starts_with_no_signal_blocked(self):
        self.assertEqual((0, "[]\n", []), self.run_lock([
            "--wait", "0", sys.executable, "-I", "-c",
            "import signal; print(sorted(int(n) for n in signal.pthread_sigmask(signal.SIG_BLOCK, [])))"]))


class StoppedCommandTests(TreeCase):
    """run: a stopping signal while the command runs sends its group SIGTERM first, so a command that cleans up after
    itself can; heavy-lock reaps it before it releases the slot, and kills the group only when it outlasts GRACE
    (#1751, Codex)."""

    def test_a_command_that_catches_sigterm_is_killed_once_the_grace_runs_out(self):
        command, ready, release = self.hold_command()
        termed = os.path.join(self.tmp, "termed")
        catching = os.path.join(self.tmp, "catch-term.py")
        with open(catching, "w") as f:
            f.write(CATCH_TERM)
        driver = os.path.join(self.tmp, "short-grace.py")
        with open(driver, "w") as f:
            f.write(SHORT_GRACE)
        process = self.start([self.script, "1", "--wait", "0", sys.executable, "-I", catching, ready, release, termed],
                             program=[sys.executable, "-I", "-B", driver])
        pid = self.wait_for(ready)
        process.send_signal(signal.SIGTERM)
        code, out, err = self.finish(process)
        self.assertEqual((143, "", [], False, True, ""), (code, out, err, alive(pid), os.path.exists(termed),
                                                          self.slot_text(1)))


    def wait_for_file(self, path, process=None):
        """Waits until `path` exists, or until `process`, when given, has ended."""
        end = time.monotonic() + LIMIT
        while not os.path.exists(path) and (process is None or process.poll() is None):
            self.assertLess(time.monotonic(), end, "timed out waiting for %s" % path)
            time.sleep(0.02)

    def test_a_command_gets_the_time_to_finish_its_cleanup_before_the_slot_is_released(self):
        """No sleep or elapsed time decides this: the command says it has seen SIGTERM (its termed file), the test then
        lets it finish (its go file), and heavy-lock, whose GRACE is far longer than that, must have waited for it: the
        command's done file exists and the command is gone when heavy-lock exits 143 with the slot released. A heavy-lock
        that sends SIGKILL instead of SIGTERM, or doesn't wait, ends the command before it can say so."""
        command, ready, release = self.hold_command()
        termed, go, done = release + ".termed", release + ".go", release + ".done"
        cleaning = os.path.join(self.tmp, "clean-up.py")
        with open(cleaning, "w") as f:
            f.write(CLEAN_UP)
        driver = os.path.join(self.tmp, "long-grace.py")
        with open(driver, "w") as f:
            f.write(SHORT_GRACE)
        process = self.start([self.script, str(LIMIT), "--wait", "0", sys.executable, "-I", cleaning, ready, release,
                              termed, go, done], program=[sys.executable, "-I", "-B", driver])
        pid = self.wait_for(ready)
        process.send_signal(signal.SIGTERM)
        self.wait_for_file(termed, process)
        with open(go, "w"):
            pass
        code = process.wait(timeout=EXIT)
        found = (code, os.path.exists(done), alive(pid), self.slot_text(1))
        if alive(pid):
            os.kill(pid, signal.SIGKILL)
        self.finish(process)
        self.assertEqual((143, True, False, ""), found)

    def test_a_second_signal_while_the_command_cleans_up_changes_nothing(self):
        """The command catches SIGTERM, so its group is still running while the grace is open (its termed file
        exists): a second stopping signal then must leave the first one's exit code and still end the command."""
        catching = os.path.join(self.tmp, "catch-term.py")
        with open(catching, "w") as f:
            f.write(CATCH_TERM)
        driver = os.path.join(self.tmp, "short-grace.py")
        with open(driver, "w") as f:
            f.write(SHORT_GRACE)
        for first, second, code in ((signal.SIGTERM, signal.SIGHUP, 143), (signal.SIGHUP, signal.SIGTERM, 129),
                                    (signal.SIGINT, signal.SIGTERM, 130), (signal.SIGTERM, signal.SIGINT, 143)):
            with self.subTest(first=first.name, second=second.name):
                command, ready, release = self.hold_command()
                termed = release + ".termed"
                process = self.start([self.script, "2", "--wait", "0", sys.executable, "-I", catching, ready, release,
                                      termed], program=[sys.executable, "-I", "-B", driver])
                pid = self.wait_for(ready)
                process.send_signal(first)
                self.wait_for_file(termed)
                process.send_signal(second)
                try:
                    found = process.wait(timeout=EXIT)
                except subprocess.TimeoutExpired:
                    found = None
                outlived = alive(pid)
                if outlived:
                    os.kill(pid, signal.SIGKILL)
                self.finish(process)
                self.assertEqual((code, False, ""), (found, outlived, self.slot_text(1)))


    def test_a_descendant_that_ignores_sigterm_dies_with_the_command_before_the_slot_is_released(self):
        """The command's group leader ends on SIGTERM at once, so heavy-lock's wait for it returns long before the
        grace is over; the leader's child, in the same group, ignores SIGTERM and must still be killed (#1751, QA)."""
        leader = os.path.join(self.tmp, "leader.py")
        with open(leader, "w") as f:
            f.write(LEADER)
        pidfile = os.path.join(self.tmp, "child-pid")
        process = self.start(["--wait", "0", sys.executable, "-I", leader, pidfile])
        pid = self.wait_for(pidfile)
        self.addCleanup(lambda: alive(pid) and os.kill(pid, signal.SIGKILL))
        process.send_signal(signal.SIGTERM)
        code = process.wait(timeout=EXIT)
        end = time.monotonic() + 2
        while alive(pid) and time.monotonic() < end:
            time.sleep(0.02)
        found = (code, alive(pid), self.slot_text(1))
        if alive(pid):
            os.kill(pid, signal.SIGKILL)
        self.finish(process)
        self.assertEqual((143, False, ""), found)

    def test_a_second_signal_sent_at_once_keeps_the_first_exit_code_and_prints_nothing(self):
        """The second signal follows the first with nothing awaited between them: SIGINT's Popen.wait delays its
        KeyboardInterrupt, and a second signal that arrives while another is pending can't be ignored with SIG_IGN (a
        traceback on stderr). Python handles signals that are pending together in ascending order of their numbers,
        so a pair sent so close that heavy-lock hasn't run its handler for the first is decided by the numbers; the
        pairs here are in ascending order, which the first signal then decides in either case."""
        for first, second, code in ((signal.SIGINT, signal.SIGTERM, 130), (signal.SIGHUP, signal.SIGINT, 129),
                                    (signal.SIGHUP, signal.SIGTERM, 129)):
            with self.subTest(first=first.name, second=second.name):
                process, command, pid, release = self.hold()
                process.send_signal(first)
                process.send_signal(second)
                found = self.finish(process)
                self.assertEqual((code, "", [], False, ""), found + (alive(pid), self.slot_text(1)))


class StopTests(unittest.TestCase):
    """stop and terminated, in this process, with os.killpg and signal.signal replaced: every stop sends the group
    SIGTERM, waits up to GRACE for its leader, then always sends the whole group SIGKILL, so no member that outlives
    the leader is left, and reaps the leader last; a group that has already gone is no error; terminated ignores the
    stopping signals before it raises."""

    class Leader:
        def __init__(self, events, hangs):
            self.pid, self.events, self.hangs = 4242, events, hangs

        def wait(self, timeout=None):
            self.events.append(("wait", timeout))
            if timeout is not None and self.hangs:
                raise subprocess.TimeoutExpired("leader", timeout)

    def stopped(self, hangs=False, gone=()):
        """The calls stop makes on a leader that outlasts its grace when `hangs`, with each signal in `gone` finding
        its group already gone."""
        module, events = load_module(), []

        def killpg(group, number):
            events.append(("killpg", group, number))
            if number in gone:
                raise ProcessLookupError(group)

        with unittest.mock.patch.object(module.os, "killpg", killpg), \
                unittest.mock.patch.object(module.signal, "signal"), \
                unittest.mock.patch.object(module.signal, "pthread_sigmask"):  # this process must stay unblocked
            module.stop(self.Leader(events, hangs))
        return events, module.GRACE

    def test_a_leader_that_exits_in_time_still_has_its_group_killed_and_is_reaped_last(self):
        events, grace = self.stopped()
        self.assertEqual([("killpg", 4242, signal.SIGTERM), ("wait", grace), ("killpg", 4242, signal.SIGKILL),
                          ("wait", None)], events)

    def test_a_leader_that_outlasts_its_grace_has_its_group_killed_and_is_reaped_last(self):
        events, grace = self.stopped(hangs=True)
        self.assertEqual([("killpg", 4242, signal.SIGTERM), ("wait", grace), ("killpg", 4242, signal.SIGKILL),
                          ("wait", None)], events)

    def test_a_group_that_has_already_gone_is_no_error_and_its_leader_is_still_reaped(self):
        events, grace = self.stopped(gone=(signal.SIGTERM, signal.SIGKILL))
        self.assertEqual([("killpg", 4242, signal.SIGTERM), ("killpg", 4242, signal.SIGKILL), ("wait", None)], events)

    def test_terminated_ignores_the_stopping_signals_and_then_raises_exit_128_plus_the_signal(self):
        module, installed = load_module(), []
        with unittest.mock.patch.object(module.signal, "signal", lambda number, handler: installed.append(
                (number, handler))), unittest.mock.patch.object(module.signal, "pthread_sigmask"), \
                self.assertRaises(SystemExit) as raised:
            module.terminated(signal.SIGHUP, None)
        self.assertEqual(129, raised.exception.code)
        self.assertEqual(sorted(module.STOPPING), sorted(number for number, handler in installed))
        for number, handler in installed:
            self.assertNotEqual(signal.SIG_DFL, handler, number)
            self.assertNotEqual(signal.SIG_IGN, handler, number)  # SIG_IGN refuses a signal that is already pending


    def test_a_second_handler_during_installation_preserves_the_first_exit_code(self):
        module = load_module()
        interrupted = False

        def install(number, handler):
            nonlocal interrupted
            if not interrupted:
                interrupted = True
                module.terminated(signal.SIGTERM, None)

        with unittest.mock.patch.object(module.signal, "signal", install), \
                unittest.mock.patch.object(module.signal, "pthread_sigmask"), \
                self.assertRaises(SystemExit) as raised:
            module.terminated(signal.SIGINT, None)
        self.assertEqual(130, raised.exception.code)

    @staticmethod
    def ended(call):
        """None when `call` returns, else the code of the SystemExit it raises."""
        try:
            call()
        except SystemExit as raised:
            return raised.code
        return None

    @staticmethod
    def intercepted(outcomes, call):
        """Runs a nested `call`, appends its outcome (None, else its SystemExit code) to `outcomes`, and re-raises."""
        try:
            call()
        except SystemExit as raised:
            outcomes.append(raised.code)
            raise
        outcomes.append(None)

    @staticmethod
    def recorded(module):
        """The first stopping signal's number in the module's record, or "no FIRST_STOP"."""
        return getattr(module, "FIRST_STOP", {}).get("signal", ["no FIRST_STOP"])[0]

    def reentered_from_cleanup(self, module, outcomes, calls):
        """An ignore_stopping that counts its calls in `calls` and, on its first call only, runs terminated(SIGTERM)
        re-entrantly, recording its outcome in `outcomes` and letting any exception propagate."""

        def ignore_stopping():
            calls.append(1)
            if len(calls) == 1:
                self.intercepted(outcomes, lambda: module.terminated(signal.SIGTERM, None))

        return unittest.mock.patch.object(module, "ignore_stopping", ignore_stopping)

    def test_a_stop_that_reenters_cleanup_installation_keeps_the_first_exit_code(self):
        module = load_module()
        with self.reentered_from_cleanup(module, [], []):
            code = self.ended(lambda: module.terminated(signal.SIGHUP, None))
        self.assertEqual(129, code)

    def test_a_stop_nested_in_cleanup_installation_returns_at_once_and_cleanup_runs_once(self):
        module, outcomes, calls = load_module(), [], []
        with self.reentered_from_cleanup(module, outcomes, calls):
            code = self.ended(lambda: module.terminated(signal.SIGHUP, None))
        self.assertEqual((None, 129, 1, signal.SIGHUP), (outcomes[0], code, len(calls), self.recorded(module)))

    def test_a_stop_right_after_the_first_is_recorded_returns_at_once_and_later_stops_change_nothing(self):
        for nested in (signal.SIGTERM, signal.SIGHUP):
            with self.subTest(nested=nested.name):
                module, seen, outcomes, calls = load_module(), [], [], []

                class Racing(dict):
                    """A record whose first setdefault, once stored, runs terminated(nested) before returning."""

                    def setdefault(self, key, value):
                        stored = dict.setdefault(self, key, value)
                        if not seen:
                            seen.append(self["signal"][0])
                            StopTests.intercepted(outcomes, lambda: module.terminated(nested, None))
                        return stored

                module.FIRST_STOP = Racing()
                with unittest.mock.patch.object(module, "ignore_stopping", lambda: calls.append(1)):
                    code = self.ended(lambda: module.terminated(signal.SIGHUP, None))
                    first = ((seen or ["not seen"])[0], (outcomes or ["no outcome"])[0], code, len(calls),
                             self.recorded(module))
                    self.assertEqual((signal.SIGHUP, None, 129, 1, signal.SIGHUP), first)
                    later = (self.ended(lambda: module.terminated(signal.SIGINT, None)),
                             self.ended(lambda: module.terminated(signal.SIGHUP, None)))
                self.assertEqual((None, None, 1, signal.SIGHUP), later + (len(calls), self.recorded(module)))

    def test_a_handler_run_inside_another_stops_handler_returns_and_the_handler_entered_first_records(self):
        """The window before a handler's first statement: a tracer runs SIGTERM's handler on the call of SIGHUP's,
        before its first statement, with that frame interrupted, as CPython does when SIGTERM fires there. The nested
        handler returns at once and records nothing; SIGHUP's, entered first, records SIGHUP and exits 129."""
        module, outcomes, sets = load_module(), [], []
        code_of_terminated = module.terminated.__code__

        def tracer(frame, event, argument):
            if event == "call" and frame.f_code is code_of_terminated and not outcomes:
                sys.settrace(None)
                self.intercepted(outcomes, lambda: module.terminated(signal.SIGTERM, frame))
            return None

        previous = sys.gettrace()
        with unittest.mock.patch.object(module.signal, "signal"), unittest.mock.patch.object(
                module.signal, "pthread_sigmask", lambda how, signals: sets.append(how)):
            sys.settrace(tracer)
            try:
                code = self.ended(lambda: module.terminated(signal.SIGHUP, None))
            finally:
                sys.settrace(previous)
        self.assertEqual((None, 129, 1, signal.SIGHUP), ((outcomes or ["no outcome"])[0], code, len(sets),
                                                         self.recorded(module)))

    def test_a_handler_called_with_no_frame_inside_another_stops_handler_returns_and_the_handler_entered_first_records(
            self):
        """The same window, with SIGTERM's handler called with no frame (None) while SIGHUP's is active and before it
        records: the nested handler returns at once, with nothing recorded and cleanup untouched; SIGHUP's records
        SIGHUP, runs cleanup once and exits 129."""
        module, outcomes, sets, at_return = load_module(), [], [], []
        code_of_terminated = module.terminated.__code__

        def tracer(frame, event, argument):
            if event == "call" and frame.f_code is code_of_terminated and not outcomes:
                sys.settrace(None)
                try:
                    self.intercepted(outcomes, lambda: module.terminated(signal.SIGTERM, None))
                finally:
                    at_return.append((module.FIRST_STOP.get("signal", [None])[0], len(sets)))
            return None

        previous = sys.gettrace()
        with unittest.mock.patch.object(module.signal, "signal"), unittest.mock.patch.object(
                module.signal, "pthread_sigmask", lambda how, signals: sets.append(how)):
            sys.settrace(tracer)
            try:
                code = self.ended(lambda: module.terminated(signal.SIGHUP, None))
            finally:
                sys.settrace(previous)
        self.assertEqual((None, None, 0, 129, 1, signal.SIGHUP),
                         ((outcomes or ["no outcome"])[0],) + (at_return or [("no return", "no return")])[0]
                         + (code, len(sets), self.recorded(module)))

    def test_a_handler_given_an_outer_frame_inside_another_stops_handler_returns_and_the_handler_entered_first_records(
            self):
        """The same window, with SIGTERM's handler given the frame that called SIGHUP's (hup_frame.f_back), whose chain
        skips SIGHUP's active handler frame (Codex v21): the nested handler checks its actual caller chain, returns at
        once, with nothing recorded and cleanup untouched; SIGHUP's records SIGHUP, runs cleanup once and exits 129."""
        module, outcomes, sets, relation, at_return = load_module(), [], [], [], []
        code_of_terminated = module.terminated.__code__

        def tracer(frame, event, argument):
            if event == "call" and frame.f_code is code_of_terminated and not outcomes:
                sys.settrace(None)
                given, chain = frame.f_back, []
                back = given
                while back is not None:
                    chain.append(back)
                    back = back.f_back
                relation.append((given is not frame, not any(found is frame for found in chain)))
                try:
                    self.intercepted(outcomes, lambda: module.terminated(signal.SIGTERM, given))
                finally:
                    at_return.append((module.FIRST_STOP.get("signal", [None])[0], len(sets)))
            return None

        previous = sys.gettrace()
        with unittest.mock.patch.object(module.signal, "signal"), unittest.mock.patch.object(
                module.signal, "pthread_sigmask", lambda how, signals: sets.append(how)):
            sys.settrace(tracer)
            try:
                code = self.ended(lambda: module.terminated(signal.SIGHUP, None))
            finally:
                sys.settrace(previous)
        self.assertEqual([(True, True)], relation)
        self.assertEqual((None, None, 0, 129, 1, signal.SIGHUP),
                         ((outcomes or ["no outcome"])[0],) + (at_return or [("no return", "no return")])[0]
                         + (code, len(sets), self.recorded(module)))

    def test_a_handler_run_inside_a_helper_of_another_stops_handler_returns_and_the_handler_entered_first_records(self):
        """The same window, with SIGTERM's handler interrupting a helper that SIGHUP's handler is running, before SIGHUP
        records: the frame passed in is the helper's, with SIGHUP's handler frame on its f_back chain (Codex v19). The
        nested handler returns at once, with nothing recorded and cleanup untouched; SIGHUP's records SIGHUP, runs
        cleanup once and exits 129."""
        module, outcomes, sets, relation, at_return = load_module(), [], [], [], []
        code_of_terminated = module.terminated.__code__

        def helper(handler_frame):
            here, chain = sys._getframe(), []
            back = here
            while back is not None:
                chain.append(back)
                back = back.f_back
            relation.append((here.f_code is not code_of_terminated, any(found is handler_frame for found in chain)))
            try:
                self.intercepted(outcomes, lambda: module.terminated(signal.SIGTERM, here))
            finally:
                at_return.append((module.FIRST_STOP.get("signal", [None])[0], len(sets)))

        def tracer(frame, event, argument):
            if event == "call" and frame.f_code is code_of_terminated and not outcomes:
                sys.settrace(None)
                helper(frame)
            return None

        previous = sys.gettrace()
        with unittest.mock.patch.object(module.signal, "signal"), unittest.mock.patch.object(
                module.signal, "pthread_sigmask", lambda how, signals: sets.append(how)):
            sys.settrace(tracer)
            try:
                code = self.ended(lambda: module.terminated(signal.SIGHUP, None))
            finally:
                sys.settrace(previous)
        self.assertEqual([(True, True)], relation)
        self.assertEqual((None, None, 0, 129, 1, signal.SIGHUP),
                         ((outcomes or ["no outcome"])[0],) + (at_return or [("no return", "no return")])[0]
                         + (code, len(sets), self.recorded(module)))

    def test_ignoring_the_stopping_signals_also_blocks_them(self):
        """Python resets a signal's function handler to the default as it shuts down, and a second signal that
        arrives in that window then kills heavy-lock (exit -15) after its cleanup: blocked, it stays pending and
        is dropped when the process ends."""
        module, blocked = load_module(), []
        with unittest.mock.patch.object(module.signal, "signal"), unittest.mock.patch.object(
                module.signal, "pthread_sigmask", lambda how, signals: blocked.append((how, sorted(signals)))):
            module.ignore_stopping()
        self.assertEqual([(signal.SIG_BLOCK, sorted(module.STOPPING))], blocked)


class WrapperInterruptTests(TreeCase):
    """main and run: a stopping signal while the real configured shell wrapper runs its command ends the
    command too, and only then releases the reviewer slot and leaves the wrapper's own slot free (#1751, Codex). The
    command is a synthetic 15-second pnpm test; the wrapper runs the real portable core with its lock folder in this
    test's folder, so no SQL, no Docker and none of the machine's slots are involved."""
    project = dict(MINIMAL, heavyRuns={"wrapper": "tools/runner.sh", "slots": 2, "commands": [["pnpm", "test"]],
                                       "reviewerEnv": {"SYNTHETIC_POOL": "qa"}})

    def setUp(self):
        super().setUp()
        home = os.path.join(self.tmp, "home")
        self.settings_folder = os.path.join(home, ".config", "director")
        os.makedirs(self.settings_folder)
        self.settings_path = os.path.join(self.settings_folder, "heavy-lock.json")
        self.write_settings({"lockDir": self.lock_dir})
        with open(SCRIPT, encoding="utf-8") as f:
            source = f.read()
        with open(self.script, "w", encoding="utf-8") as f:
            f.write("_fixture_entry = __name__\n__name__ = 'fixture_admission'\n" + source
                    + "\naccount_home = lambda: %r\n__name__ = _fixture_entry\n"
                    "if __name__ == '__main__':\n    sys.exit(main(sys.argv[1:]))\n" % home)
        scripts = os.path.join(self.tmp, "tools")
        os.makedirs(scripts)
        shutil.copy2(os.path.join(LANE, CONFIGURED_WRAPPER), os.path.join(scripts, "runner.sh"))
        for name in ("test-slot", "test_slot.py", "heavy-lock.py"):  # the wrapper starts through test-slot (#2601)
            shutil.copy2(os.path.join(LANE, name), os.path.join(scripts, name))
        with open(os.path.join(scripts, "runner.py"), "w") as f:
            f.write(LANE_DRIVER)
        self.bin = os.path.join(self.tmp, "bin")
        os.mkdir(self.bin)
        for name, text in (("pnpm", SYNTHETIC_PNPM), ("dotnet", "#!/bin/sh\n")):
            with open(os.path.join(self.bin, name), "w") as f:
                f.write(text)
            os.chmod(os.path.join(self.bin, name), 0o755)
        os.symlink(sys.executable, os.path.join(self.bin, "python3"))  # the wrapper runs this test's interpreter
        self.lane_dir = os.path.join(self.tmp, "lane")

    def kill_group(self, pid):
        if alive(pid):
            try:
                os.killpg(pid, signal.SIGKILL)
            except OSError:
                pass  # gone already

    def lane_slots_held(self):
        """The numbers of the wrapper's own slots that are locked: the core leaves a released slot's record in its
        file, counting it only while the flock is held."""
        held = []
        if not os.path.isdir(self.lane_dir):
            return held
        for number in (1, 2, 3):
            with open(os.path.join(self.lane_dir, "slot-%d" % number), "a+") as slot:
                try:
                    fcntl.flock(slot, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    held.append(number)
        return held

    def lane_env(self, **extra):
        """The environment that runs the real configured wrapper on this test's synthetic tools, plus `extra`."""
        return self.env(PATH=self.bin + os.pathsep + os.environ.get("PATH", os.defpath),
                        SYNTHETIC_PROJECT=os.path.join(self.tmp, ".process", "project.json"),
                        SYNTHETIC_HOME=os.path.join(self.tmp, "home"),
                        SYNTHETIC_LANE=os.path.join(LANE, CONFIGURED_SCRIPT), SYNTHETIC_LANE_DIR=self.lane_dir,
                        SYNTHETIC_DOTNET=os.path.join(self.bin, "dotnet"), SYNTHETIC_POOL="qa",
                        TEST_SLOT_DIR=os.path.join(self.tmp, "test-slots"), TEST_SLOT_LOAD="0", **extra)

    def interrupted(self, number, at_spawn=False):
        """(heavy-lock's exit code, whether the synthetic pnpm outlived it, the reviewer slot's record, the wrapper's
        slots still held) after heavy-lock gets signal `number` while the wrapper runs pnpm test, read the moment
        heavy-lock has ended; whatever outlived it is killed, group and all."""
        self.count += 1
        pidfile = os.path.join(self.tmp, "pid-%d" % self.count)
        env = self.lane_env(SYNTHETIC_PID=pidfile)
        boundary = pidfile + ".boundary"
        if at_spawn:
            env["SYNTHETIC_SPAWN_BOUNDARY"] = boundary
        process = self.start(["--wait", "0", "--wait", "0", "pnpm", "test"], env)
        pid = self.wait_for(pidfile)
        self.addCleanup(self.kill_group, pid)
        if at_spawn:
            wrapper_pid = self.wait_for(boundary)
        if at_spawn == "inner":
            os.kill(wrapper_pid, number)
        else:
            process.send_signal(number)
        try:
            code = process.wait(timeout=LIMIT)
        except subprocess.TimeoutExpired:
            code = None
        found = (code, alive(pid), self.reviewer_text(), self.lane_slots_held())
        self.kill_group(pid)
        return found

    def reviewer_text(self):
        with open(os.path.join(self.lock_dir, "slot-1")) as f:
            return f.read()

    def test_sigint_ends_the_wrapper_and_its_command_before_the_slot_is_released(self):
        for at_spawn in (False, True, "inner"):
            with self.subTest(at_spawn=at_spawn):
                self.assertEqual((130, False, "", []), self.interrupted(signal.SIGINT, at_spawn))

    def test_sigterm_ends_the_wrapper_and_its_command_before_the_slot_is_released(self):
        for at_spawn in (False, True, "inner"):
            with self.subTest(at_spawn=at_spawn):
                self.assertEqual((143, False, "", []), self.interrupted(signal.SIGTERM, at_spawn))

    def test_sighup_ends_the_wrapper_and_its_command_before_the_slot_is_released(self):
        for at_spawn in (False, True, "inner"):
            with self.subTest(at_spawn=at_spawn):
                self.assertEqual((129, False, "", []), self.interrupted(signal.SIGHUP, at_spawn))

    @unittest.skipUnless(sys.platform.startswith("linux"), "the configured wrapper starts through test-slot, whose "
                         "runner calls setsid(): on macOS that workload has left the run's session, criterion 1's "
                         "documented limitation (#1902)")
    def test_a_killed_heavy_lock_keeps_the_slot_for_a_nested_workload_group_on_the_configured_wrapper(self):
        """#1902: the synthetic pnpm, in the configured wrapper's workload group, starts a worker in it that keeps
        no slot descriptor, waits for a go file and exits 0. SIGKILL goes to heavy-lock's own pid only; once the leader,
        the wrapper and the admission that holds slot-1 have all ended, a competitor is still refused while the worker
        lives, and the next run reclaims the slot after it."""
        workload = os.path.join(self.tmp, "workload.py")
        with open(workload, "w") as f:
            f.write(WORKLOAD)
        with open(os.path.join(self.bin, "pnpm"), "w") as f:
            f.write("#!/bin/sh\n[ -n \"$SYNTHETIC_GO\" ] || exit 0\n"
                    "exec python3 -I \"$SYNTHETIC_WORKLOAD\" leader \"$SYNTHETIC_READY\" \"$SYNTHETIC_RELEASE\" "
                    "\"$SYNTHETIC_GO\"\n")
        self.count += 1
        ready = os.path.join(self.tmp, "ready-%d" % self.count)
        release, go = ready + ".release", ready + ".go"
        self.releases.append(release)
        process = self.start(["--wait", "0", "--wait", "0", "pnpm", "test"], self.lane_env(
            SYNTHETIC_WORKLOAD=workload, SYNTHETIC_READY=ready, SYNTHETIC_RELEASE=release, SYNTHETIC_GO=go))
        worker = self.wait_for(ready)
        self.addCleanup(self.kill_group, worker)
        leader = self.wait_for(ready + ".leader")
        holder = json.loads(self.reviewer_text())  # the admission entry holding slot-1
        os.kill(process.pid, signal.SIGKILL)
        code = process.wait(timeout=LIMIT)
        with open(go, "w"):
            pass
        for pid in (leader, holder["pid"]):
            self.wait_gone(pid)
        competitor = self.finish(self.start(["--wait", "0", "--wait", "0", "pnpm", "test"], self.lane_env()))
        refused = (competitor[0], any("slot-1" in line for line in competitor[2]), alive(worker))
        with open(release, "w"):
            pass
        self.wait_gone(worker)
        self.wait_free("slot-1")
        admitted = self.finish(self.start(["--wait", "5", "--wait", "0", "pnpm", "test"], self.lane_env()))
        self.assertEqual((-9, 3, True, True, 0, True), (code,) + refused + (
            admitted[0], self.reclaimed("slot-1", holder["pid"], holder["command"]) in admitted[2]))


class WrapperKilledTests(TreeCase):
    """main and run (#1902): heavy-lock killed with SIGKILL, sent to its own pid only and never a group, never lets a
    second heavy run start while the first's command, or any process in the session it leads, still runs, even when that
    workload keeps no slot descriptor. A competitor --wait 0 is refused with a line naming slot-1 while the workload
    lives; once it has ended, the next run reclaims the slot from the stale holder. Where the real heavy-lock bash wrapper
    runs, its python3 is this test's interpreter."""

    def setUp(self):
        super().setUp()
        self.bin = os.path.join(self.tmp, "bin")
        os.mkdir(self.bin)
        os.symlink(sys.executable, os.path.join(self.bin, "python3"))
        self.workload = os.path.join(self.tmp, "workload.py")
        with open(self.workload, "w") as f:
            f.write(WORKLOAD)

    def wrapper_env(self):
        return self.env(PATH=self.bin + os.pathsep + os.environ.get("PATH", os.defpath))

    def workload_command(self, mode, go=None):
        """(the WORKLOAD command in `mode`, its ready file, its release file). `go` "-" makes a leader exit at once,
        "file" makes it wait for a go file, the command's last argument: its ready file followed by .go."""
        self.count += 1
        ready = os.path.join(self.tmp, "ready-%d" % self.count)
        release = ready + ".release"
        self.releases.append(release)
        tail = {None: [], "-": ["-"], "file": [ready + ".go"]}[go]
        return [sys.executable, "-I", self.workload, mode, ready, release] + tail, ready, release

    def kill(self, pid):
        if alive(pid):
            os.kill(pid, signal.SIGKILL)  # by its process ID

    def started(self, ready, *names):
        """The process IDs the workload published: its worker's from `ready`, then each of `names`' (ready + name);
        each is killed by its pid in cleanup."""
        found = [self.wait_for(ready + name) for name in ("",) + names]
        for pid in found:
            self.addCleanup(self.kill, pid)
        return found

    def killed(self, process):
        """The exit status of `process` after SIGKILL to its own pid."""
        os.kill(process.pid, signal.SIGKILL)
        return process.wait(timeout=LIMIT)

    def outcome(self, worker, release):
        """(a competitor --wait 0's exit code, whether a line of its stderr names slot-1, whether the worker still lives
        after it returns, then a competitor --wait 5's (exit code, stdout, stderr lines) once the worker has been
        released, has ended and slot-1 is free)."""
        code, out, err = self.run_lock(["--wait", "0", sys.executable, "-I", "-c", "pass"])
        refused = (code, any("slot-1" in line for line in err), alive(worker))
        with open(release, "w"):
            pass
        self.wait_gone(worker)
        self.wait_free("slot-1")
        return refused + (self.run_lock(["--wait", "5", sys.executable, "-I", "-c", "pass"]),)

    def expected(self, pid, command):
        """The outcome when heavy-lock `pid` running `command` was killed and the slot is kept for its workload."""
        return (3, True, True, (0, "", [self.reclaimed("slot-1", pid, command)]))

    def test_a_killed_heavy_lock_keeps_the_slot_while_its_command_runs_without_the_descriptor(self):
        command, ready, release = self.workload_command("worker")
        process = self.start(["--wait", "0"] + command, self.wrapper_env(), program=[self.wrapper])
        worker, = self.started(ready)
        code = self.killed(process)
        self.assertEqual((-9,) + self.expected(process.pid, command), (code,) + self.outcome(worker, release))

    def test_native_wrapper_refuses_bounded_work_before_launch(self):
        self.write_project(dict(MINIMAL, heavyRuns={"orphanReclaimSeconds": 2}))
        marker = os.path.join(self.tmp, "started")
        code, _, lines = self.run_lock([sys.executable, "-c", "open(%r, 'w').close()" % marker],
                                       self.wrapper_env(), program=[self.wrapper])
        self.assertEqual(code, 2)
        self.assertIn("disposable executor", " ".join(lines))
        self.assertFalse(os.path.exists(marker))

    def test_disposable_removal_confirmation_at_reclaim_deadline(self):
        for elapsed, expected in [(1.99, True), (2, True), (2.01, False)]:
            clock = FakeClock()
            def remove(identity, remaining):
                self.assertEqual((identity, clock.now, remaining), ("fixture", 101, 1))
                clock.now = 100 + elapsed
                return True
            self.assertEqual(load_module().retire_disposable("fixture", 2, remove, clock), expected)

    def test_removal_and_absence_checks_share_the_remaining_time(self):
        module = load_module()
        clock = FakeClock()
        calls = []
        def docker(argv, capture_output, timeout):
            calls.append((argv[1], timeout))
            clock.sleep(1)
            return subprocess.CompletedProcess(argv, int(argv[1]=="rm"), b"engine" if argv[1]=="info" else b"")
        with unittest.mock.patch.object(module.time, "monotonic", clock.monotonic), \
             unittest.mock.patch.object(module.subprocess, "run", docker):
            self.assertTrue(module.remove_disposable("fixture", 3, b"engine"))
            self.assertEqual(calls, [("rm",3), ("info",2), ("ps",1)])
            calls.clear()
            self.assertFalse(module.remove_disposable("fixture", 2, b"engine"))
            self.assertEqual(calls, [("rm",2), ("info",1)])

    @unittest.skipUnless(sys.platform == "darwin" and os.getuid() != 0, "ordinary macOS user required")
    def test_foreign_denial_releases_but_own_denial_retains_the_orphan_slot(self):
        # The PID and credentials are real. Only the session-inspection error is injected.
        denied = os.path.join(self.tmp, "denied")
        seen = os.path.join(self.tmp, "seen")
        with open(self.script) as source:
            before, entry = source.read().rsplit('if __name__ == "__main__":', 1)
        with open(self.script, "w") as target:
            target.write(before + """
real_getsid = os.getsid
def fixture_getsid(pid):
    if os.path.exists(%r):
        with open(%r) as marker:
            blocked = int(marker.read())
        if pid == blocked:
            marker = %r
            temporary = marker + '.' + str(os.getpid())
            with open(temporary, 'w') as observed:
                observed.write(str(pid))
            os.replace(temporary, marker)
            raise PermissionError(errno.EPERM, 'injected session inspection denial')
    return real_getsid(pid)
os.getsid = fixture_getsid
""" % (denied, denied, seen) + 'if __name__ == "__main__":' + entry)
        for pid, expected in ((1, 0), (os.getpid(), 3)):
            with self.subTest(pid=pid):
                command, ready, release = self.workload_command("worker")
                process = self.start(["--wait", "0"] + command, self.wrapper_env(), program=[self.wrapper])
                worker, = self.started(ready)
                self.assertEqual(self.killed(process), -9)
                with open(denied, "w") as marker:
                    marker.write(str(pid))
                try:
                    with open(release, "w"):
                        pass
                    self.wait_gone(worker)
                    self.assertEqual(self.wait_for(seen), pid)
                    wait = "5" if expected == 0 else "0"
                    code, _, err = self.run_lock(["--wait", wait, sys.executable, "-I", "-c", "pass"])
                    self.assertEqual(code, expected, err)
                    if expected == 0:
                        self.assertIn(self.reclaimed("slot-1", process.pid, command), err)
                finally:
                    os.unlink(denied)
                    if os.path.exists(seen):
                        os.unlink(seen)
                    self.wait_free("slot-1")

    def test_a_sigkill_to_the_wrappers_whole_group_keeps_the_slot_while_its_command_runs(self):
        """The real wrapper starts in a session of its own, so its group is heavy-lock's; SIGKILL goes to that whole
        group (killpg), as a terminal or a supervisor may send it. The keeper must not be in it (Codex security review,
        2026-12-02, criterion 1)."""
        command, ready, release = self.workload_command("worker")
        process = subprocess.Popen([self.wrapper, "--wait", "0"] + command, cwd=self.tmp, env=self.wrapper_env(),
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                   preexec_fn=default_interrupt, start_new_session=True)
        self.processes.append(process)
        worker, = self.started(ready)
        os.killpg(process.pid, signal.SIGKILL)
        code = process.wait(timeout=LIMIT)
        self.assertEqual((-9,) + self.expected(process.pid, command), (code,) + self.outcome(worker, release))

    def test_a_killed_heavy_lock_keeps_the_slot_while_a_descendant_runs_after_its_leader_exits(self):
        command, ready, release = self.workload_command("leader", "file")
        process = self.start(["--wait", "0"] + command, self.wrapper_env(), program=[self.wrapper])
        worker, leader = self.started(ready, ".leader")
        code = self.killed(process)
        with open(command[-1], "w"):
            pass
        self.wait_gone(leader)
        self.assertEqual((-9,) + self.expected(process.pid, command), (code,) + self.outcome(worker, release))

    def test_a_killed_heavy_lock_keeps_the_slot_at_the_launch_boundary(self):
        """heavy-lock is paused right after the launch, before it waits on the command, and killed there."""
        command, ready, release = self.workload_command("worker")
        driver = os.path.join(self.tmp, "launch-pause.py")
        with open(driver, "w") as f:
            f.write(LAUNCH_PAUSE)
        process = self.start([self.script, ready, "--wait", "0"] + command, program=[sys.executable, "-I", "-B", driver])
        worker, = self.started(ready)
        self.assertEqual(self.wait_for(ready + ".paused"), worker)
        code = self.killed(process)
        self.assertEqual((-9,) + self.expected(process.pid, command), (code,) + self.outcome(worker, release))

    def test_a_killed_heavy_lock_keeps_the_slot_after_its_leader_exits_and_cleanup_ran(self):
        """The leader exits 0 on its own, leaving its worker; heavy-lock is paused after run() and its hand-off, before
        main() releases anything, and killed there."""
        command, ready, release = self.workload_command("leader", "-")
        marker = ready + ".released"
        driver = os.path.join(self.tmp, "release-pause.py")
        with open(driver, "w") as f:
            f.write(RELEASE_PAUSE)
        process = self.start([self.script, marker, "--wait", "0"] + command,
                             program=[sys.executable, "-I", "-B", driver])
        worker, leader = self.started(ready, ".leader")
        self.wait_for(marker)
        code = self.killed(process)
        self.assertEqual((-9,) + self.expected(process.pid, command), (code,) + self.outcome(worker, release))

    @unittest.skipUnless(sys.platform.startswith("linux"), "the Linux keeper is the child subreaper (#1902)")
    def test_on_linux_a_killed_heavy_lock_keeps_the_slot_for_a_worker_that_left_the_session(self):
        """The worker calls setsid() and closes its descriptors; heavy-lock is killed before the command exits, so the
        keeper's exit report fails, and the command is reaped first."""
        command, ready, release = self.workload_command("setsid-leader", "file")
        process = self.start(["--wait", "0"] + command, self.wrapper_env(), program=[self.wrapper])
        worker, leader = self.started(ready, ".leader")
        code = self.killed(process)
        with open(command[-1], "w"):
            pass
        self.wait_gone(leader)
        self.assertEqual((-9,) + self.expected(process.pid, command), (code,) + self.outcome(worker, release))

    @unittest.skipUnless(sys.platform.startswith("linux"), "the Linux keeper is outside the group stop() kills (#1902)")
    def test_on_linux_stop_kills_the_command_group_and_the_keeper_keeps_the_slot_for_a_nested_group(self):
        """The command ignores SIGTERM, so stop() reaches its group SIGKILL; its worker, in a nested group, ignores
        SIGTERM and survives. heavy-lock, still alive after stop() returns, is then killed by its pid."""
        command, ready, release = self.workload_command("stubborn")
        stopped = ready + ".stopped"
        driver = os.path.join(self.tmp, "stop-pause.py")
        with open(driver, "w") as f:
            f.write(STOP_PAUSE)
        process = self.start([self.script, stopped, "--wait", "0"] + command,
                             program=[sys.executable, "-I", "-B", driver])
        worker, leader = self.started(ready, ".leader")
        process.send_signal(signal.SIGTERM)
        end = time.monotonic() + LIMIT
        while not os.path.exists(stopped):
            self.assertLess(time.monotonic(), end, "stop() never returned")
            time.sleep(0.02)
        self.wait_gone(leader)
        after_stop = alive(worker)
        code = self.killed(process)
        self.assertEqual((True, -9) + self.expected(process.pid, command),
                         (after_stop, code) + self.outcome(worker, release))


class SessionScanTests(unittest.TestCase):
    """scan_session (#1902): one scan of a kernel snapshot says the session `pid` leads is empty only when every
    snapshot process was inspected, still has its snapshot start time and is in another session; injected tables, no
    real processes."""

    @staticmethod
    def scan(processes, table):
        """scan_session for session 77 over `processes`, inspect answering from `table` (raising an exception there)."""

        def inspect(pid):
            found = table[pid]
            if isinstance(found, BaseException):
                raise found
            return found

        return load_module().scan_session(77, processes, inspect)

    def test_a_process_that_ended_after_the_snapshot_leaves_the_scan_unclean_and_its_successor_is_found(self):
        """W forked S and exited between the snapshot and its inspection; the next scan's snapshot holds S."""
        self.assertEqual((False, False), (self.scan([(10, (1, 0))], {10: ProcessLookupError(10)}),
                                          self.scan([(11, (2, 0))], {11: (77, (2, 0))})))

    def test_a_reused_pid_leaves_the_scan_unclean(self):
        self.assertFalse(self.scan([(10, (1, 0))], {10: (55, (9, 0))}))

    def test_only_a_clean_scan_of_foreign_processes_is_empty(self):
        self.assertEqual((True, False), (self.scan([(10, (1, 0)), (11, (2, 0))], {10: (55, (1, 0)), 11: (56, (2, 0))}),
                                         self.scan([(10, (1, 0))], {10: OSError(errno.EPERM, "denied")})))


class RunningTests(unittest.TestCase):
    """running (#1902, the zombie fix): a snapshot leaves out zombies (kp_proc.p_stat SZOMB, 5), which run nothing.
    macOS's getsid() raises ESRCH for a zombie, and a zombie can last for days (measured at planning: pid 6947,
    LogiTuneProvider, a zombie for 769417 s), so a scan that inspected one would never be clean."""

    def test_a_zombie_record_is_left_out_and_a_live_one_is_kept(self):
        self.assertEqual([(11, (2, 0))], load_module().running(kinfo(10, (1, 0), 5) + kinfo(11, (2, 0))))


class SnapshotTests(unittest.TestCase):
    """snapshot (#1902): one complete, atomic KERN_PROC_ALL table as [(pid, (seconds, microseconds))], read through an
    injected sysctl(mib, size), which answers the size it needs when `size` is None and the table's bytes otherwise."""

    @staticmethod
    def sysctl(fills):
        """A sysctl whose size queries answer two records and whose fills give the next of `fills`, raising it when it
        is an exception."""

        def sysctl(mib, size):
            if size is None:
                return 2 * RECORD_SIZE
            found = fills.pop(0)
            if isinstance(found, BaseException):
                raise found
            return found

        return sysctl

    def test_a_buffer_the_table_outgrew_is_sized_again_and_the_whole_table_is_read(self):
        module = load_module()
        found = module.snapshot(self.sysctl([OSError(errno.ENOMEM, "full"), kinfo(10, (1, 0)) + kinfo(11, (2, 0))]))
        self.assertEqual(([(10, (1, 0)), (11, (2, 0))], False),
                         (found, module.scan_session(77, found, {10: (55, (1, 0)), 11: (77, (2, 0))}.get)))

    def test_a_partial_record_or_a_table_that_never_fits_raises(self):
        module = load_module()
        for label, fills in (("partial", [kinfo(10, (1, 0)) + b"\0"]), ("never fits", [OSError(errno.ENOMEM, "full")] * 8)):
            with self.subTest(label), self.assertRaises((OSError, ValueError)):
                module.snapshot(self.sysctl(list(fills)))

    @unittest.skipUnless(sys.platform == "darwin", "KERN_PROC_ALL is the macOS kernel's table")
    def test_the_real_snapshot_holds_this_process_with_its_kernel_start_time(self):
        module = load_module()
        self.assertIn((os.getpid(), module.native_process_info(os.getpid())[1]), module.snapshot())


class SessionEmptyTests(TreeCase):
    """session_empty (#1902, macOS release): a scan that would conclude empty takes another snapshot and concludes
    only when it holds no (pid, start time) identity not already inspected; any new identity is inspected and scanned
    again. No clock decides anything."""

    @staticmethod
    def empty(snapshots):
        """session_empty for session 77 over `snapshots`, each (its processes, the inspect table in force from it on;
        an exception there is raised)."""
        module, table, listed = load_module(), {}, iter(snapshots)

        def take_snapshot():
            processes, found = next(listed)
            table.update(found)
            return processes

        def inspect(pid):
            if isinstance(table[pid], BaseException):
                raise table[pid]
            return table[pid]

        return module.session_empty(77, take_snapshot, inspect)

    def test_a_hand_off_missed_by_the_first_snapshot_is_found_in_the_second(self):
        """Also when the first snapshot holds W, which ended before its inspection (ProcessLookupError): an ended
        identity can't come back, so the later snapshot decides, and S, the successor W forked, is a new identity
        there."""
        foreign = [(10, (1, 0)), (11, (2, 0))]
        table = {10: (55, (1, 0)), 11: (56, (2, 0))}
        ended = {**table, 13: ProcessLookupError(13)}
        successor = (foreign + [(12, (3, 0))], {12: (77, (3, 0))})
        self.assertEqual((False, True, False, True), (
            self.empty([(foreign, table), successor]), self.empty([(foreign, table), (foreign, {})]),
            self.empty([(foreign + [(13, (4, 0))], ended), successor]),
            self.empty([(foreign + [(13, (4, 0))], ended), (foreign, {})])))

    def test_a_successor_with_an_earlier_start_time_or_a_changed_one_is_a_new_identity(self):
        first = ([(10, (1000, 0))], {10: (55, (1000, 0))})
        self.assertEqual((False, False), (
            self.empty([first, ([(10, (1000, 0)), (12, (900, 0))], {12: (77, (900, 0))})]),
            self.empty([first, ([(10, (1001, 0))], {10: (77, (1001, 0))})])))

    @unittest.skipUnless(sys.platform == "darwin", "the snapshot scan is the macOS release condition")
    def test_a_successor_with_an_earlier_start_time_keeps_the_slot_held(self):
        """heavy-lock's own snapshot and inspection are replaced (SUCCESSOR); its command exits at once."""
        gone = os.path.join(self.tmp, "successor-gone")
        driver = os.path.join(self.tmp, "successor.py")
        with open(driver, "w") as f:
            f.write(SUCCESSOR)
        command = [sys.executable, "-I", "-c", "pass"]
        process = self.start([self.script, gone, "--wait", "0"] + command, program=[sys.executable, "-I", "-B", driver])
        first = self.finish(process)
        refused = self.run_lock(["--wait", "0"] + command)[0]
        with open(gone, "w"):
            pass
        self.wait_free("slot-1")
        admitted = self.run_lock(["--wait", "5"] + command)
        self.assertEqual(((0, "", []), 3, (0, "", [self.reclaimed("slot-1", process.pid, command)])),
                         (first, refused, admitted))


class SessionEndedTests(unittest.TestCase):
    """session_ended (#1902, macOS): the bounded end-of-run form of the release rule, which scans again until it has
    positive evidence. One check in SNAPSHOT_TRIES that finds the session empty says ended; with no such check (a live
    member, or no clean scan) it says not ended, and the keeper holds the slot."""

    def test_one_empty_check_in_the_tries_ends_the_session_and_a_live_member_never_does(self):
        module, found = load_module(), []
        for answers in ([True, True, False], [True] * module.SNAPSHOT_TRIES):
            checks = iter(answers)
            with unittest.mock.patch.object(module, "session_alive", lambda pid: next(checks)):
                found.append(module.session_ended(77))
        self.assertEqual([True, False], found)


GROUP_LEADER = """import subprocess, sys
worker = subprocess.Popen([sys.executable, "-I", "-c", "import os, sys, time\\nend = time.monotonic() + 60\\n"
                           "while not os.path.exists(sys.argv[1]) and time.monotonic() < end:\\n    time.sleep(0.05)",
                           sys.argv[1]], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
print(worker.pid, flush=True)
"""


class SessionAliveTests(unittest.TestCase):
    """session_alive (#1902, macOS release): the command's process group is checked first, and a member alive there
    holds the slot whatever the session snapshot shows. KERN_PROC_ALL isn't atomic: a worker that forks its successor
    and is reaped between the kernel's pid collection and its record reads is missing from the table (Codex)."""

    @contextlib.contextmanager
    def group_worker(self):
        """A leader of its own session starts a worker in its group and exits, and is reaped, so kill(leader, 0) gives
        ESRCH. Yields (the leader's pid, a function that releases the worker and waits until it is gone)."""
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        release, worker = os.path.join(tmp, "release"), None
        leader = subprocess.Popen([sys.executable, "-I", "-c", GROUP_LEADER, release], stdout=subprocess.PIPE,
                                  start_new_session=True)

        def ended():
            with open(release, "w"):
                pass
            end = time.monotonic() + 10
            while time.monotonic() < end:
                try:
                    os.kill(worker, 0)
                except ProcessLookupError:
                    return
                time.sleep(0.05)

        try:
            worker = int(leader.stdout.readline())
            leader.stdout.close()
            leader.wait()
            yield leader.pid, ended
        finally:
            if worker is not None:
                try:
                    os.kill(worker, signal.SIGKILL)
                except ProcessLookupError:
                    pass  # the worker has already ended, as ended() waits for

    @unittest.skipUnless(sys.platform == "darwin", "the session scan is the macOS release condition")
    def test_a_live_group_member_missing_from_the_snapshot_holds_the_slot_until_it_ends(self):
        """The snapshot is replaced by an empty one, which misses the live worker."""
        module = load_module()
        with self.group_worker() as (leader, ended), unittest.mock.patch.object(module, "snapshot", lambda: []):
            while_member = module.session_alive(leader)
            ended()
            after = module.session_alive(leader)
        self.assertEqual((True, False), (while_member, after))

    @unittest.skipUnless(sys.platform == "darwin", "the session scan is the macOS release condition")
    def test_a_group_check_refused_with_eperm_holds_the_slot_while_a_member_lives(self):
        """XNU's group iterator can miss a same-user fork/reap handoff and still return EPERM (Director adjudication of
        PR #3000): with kill(-leader, 0) raising PermissionError while the worker lives and the snapshot empty, the
        slot is held. Once the worker has ended, with the real kill (ESRCH), it is released."""
        module, real_kill = load_module(), os.kill
        with self.group_worker() as (leader, ended), unittest.mock.patch.object(module, "snapshot", lambda: []):

            def refused(pid, number):
                if (pid, number) == (-leader, 0):
                    raise PermissionError(errno.EPERM, os.strerror(errno.EPERM))
                return real_kill(pid, number)

            with unittest.mock.patch.object(module.os, "kill", refused):
                while_member = module.session_alive(leader)
            ended()
            after = module.session_alive(leader)
        self.assertEqual((True, False), (while_member, after))


class ReapTests(TreeCase):
    """reap_until_empty and status_report (#1902, the Linux keeper's loop, run here with an injected waitpid): it reports
    each reaped child and returns only when waitpid raises ChildProcessError (ECHILD), and a failed exit report never
    ends it."""

    def test_the_loop_returns_only_once_the_kernel_reports_no_child_left(self):
        module, reported, steps, worker_ends = load_module(), [], [], threading.Event()

        def waitpid(pid, options):
            steps.append(pid)
            if len(steps) == 1:
                return 4242, 0  # the original command
            if len(steps) == 2:
                worker_ends.wait(LIMIT)  # the final worker, a distinct pid, lives until the event
                return 4243, 0
            raise ChildProcessError(errno.ECHILD, "no child")

        loop = threading.Thread(target=module.reap_until_empty,
                                args=(waitpid, lambda pid, status: reported.append((pid, status))))
        loop.start()
        end = time.monotonic() + LIMIT
        while not reported or len(steps) < 2:
            self.assertLess(time.monotonic(), end, "the command's reap was never reported")
            time.sleep(0.01)
        running = loop.is_alive()
        worker_ends.set()
        loop.join(LIMIT)
        self.assertEqual((True, [(4242, 0), (4243, 0)], False), (running, reported, loop.is_alive()))

    def test_a_loop_whose_children_keep_ending_keeps_reaping(self):
        module, reported = load_module(), []

        def waitpid(pid, options):
            if len(reported) < 200:
                return 5000 + len(reported), 0
            raise ChildProcessError(errno.ECHILD, "no child")

        module.reap_until_empty(waitpid, lambda pid, status: reported.append(pid))
        self.assertEqual(list(range(5000, 5200)), reported)

    def test_a_failed_exit_report_doesnt_end_the_keeper(self):
        """A forked keeper holds a real slot-1 and reports to a pipe whose reader the test closes before the command is
        reaped; it reaps the final worker only once the test lets it."""
        module = load_module()
        reap, report, quiet = module.reap_until_empty, module.status_report, module.keeper_signals
        os.makedirs(self.lock_dir, 0o700)
        held = open(os.path.join(self.lock_dir, "slot-1"), "a+")
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        module.record(held, ["keeper", "test"])
        closed, reported, ends = (os.path.join(self.tmp, name) for name in ("closed", "reported", "worker-ends"))
        reader, writer = os.pipe()
        keeper = os.fork()
        if keeper == 0:
            code = 1
            try:
                os.close(reader)
                quiet()
                steps = []

                def waitpid(pid, options):
                    steps.append(pid)
                    if len(steps) == 1:
                        while not os.path.exists(closed):
                            time.sleep(0.01)
                        return 4242, 0
                    if len(steps) == 2:
                        open(reported, "w").close()
                        while not os.path.exists(ends):
                            time.sleep(0.01)
                        return 4243, 0
                    raise ChildProcessError(errno.ECHILD, "no child")

                reap(waitpid, report(writer, 4242))
                code = 0
            finally:
                os._exit(code)
        self.addCleanup(lambda: alive(keeper) and os.kill(keeper, signal.SIGKILL))
        held.close()
        os.close(writer)
        os.close(reader)
        open(closed, "w").close()
        end = time.monotonic() + LIMIT
        while not os.path.exists(reported):
            self.assertLess(time.monotonic(), end, "the keeper never reaped the command")
            time.sleep(0.01)
        running = os.waitpid(keeper, os.WNOHANG) == (0, 0)
        code, out, err = self.run_lock(["--wait", "0", sys.executable, "-I", "-c", "pass"])
        open(ends, "w").close()
        status = os.waitpid(keeper, 0)[1]
        self.wait_free("slot-1")
        admitted = self.run_lock(["--wait", "5", sys.executable, "-I", "-c", "pass"])
        self.assertEqual((True, 3, True, 0, (0, "", [self.reclaimed("slot-1", os.getpid(), ["keeper", "test"])])),
                         (running, code, any("slot-1" in line for line in err), status, admitted))


class KeptCommandTests(unittest.TestCase):
    """KeptCommand (#1902, Linux): stop() of a command the Linux keeper started signals the command's group only and
    reads the keeper's exit report; the keeper, its pid and its group are never signaled."""

    def test_stop_signals_only_the_command_group_and_never_the_keeper(self):
        module, events = load_module(), []
        reader, writer = os.pipe()
        os.write(writer, b"S0\n")
        os.close(writer)
        status = os.fdopen(reader, "rb")
        self.addCleanup(status.close)

        class Keeper:
            pid = 5151

        with unittest.mock.patch.object(module.os, "killpg", lambda group, number: events.append((group, number))), \
                unittest.mock.patch.object(module.os, "kill", lambda pid, number: events.append((pid, number))), \
                unittest.mock.patch.object(module.signal, "signal"), \
                unittest.mock.patch.object(module.signal, "pthread_sigmask"):
            module.stop(module.KeptCommand(Keeper(), 4242, status))
        self.assertEqual([(4242, signal.SIGTERM), (4242, signal.SIGKILL)], events)


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux pidfd, /proc and child subreaper")
class KeepSessionTests(TreeCase):
    """keep_session (#1902, the Linux keeper entry, run here in a forked child): heavy-lock killed after the command
    starts, before the keeper reports R, leaves no reader; the failed R report is dropped and the keeper goes on to reap,
    holding the slot while the command lives (Codex conformance 2026-12-02, criterion 1)."""

    def test_a_started_report_with_no_reader_left_doesnt_end_the_keeper(self):
        """In the forked keeper, prctl is stubbed (macOS has none), os.write closes the status pipe's only reader just
        before the R report, and os.waitpid marks its first call. The parent waits for that mark or the keeper's end;
        no fixed sleep decides anything."""
        module = load_module()
        workload = os.path.join(self.tmp, "workload.py")
        with open(workload, "w") as f:
            f.write(WORKLOAD)
        ready = os.path.join(self.tmp, "ready")
        release, reaping = ready + ".release", ready + ".reaping"
        self.releases.append(release)
        os.makedirs(self.lock_dir, 0o700)
        held = open(os.path.join(self.lock_dir, "slot-1"), "a+")
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        module.record(held, ["keeper", "test"])
        keeper = os.fork()
        if keeper == 0:
            code = 1
            try:
                reader, writer = os.pipe()
                write, waitpid = os.write, os.waitpid

                class Libc:
                    @staticmethod
                    def prctl(*arguments):
                        return 0

                def reader_closed_first(descriptor, data):
                    if descriptor == writer and data == b"R\n":
                        os.close(reader)  # heavy-lock killed: no reader is left for the R report
                    return write(descriptor, data)

                def marked(pid, options):
                    if not os.path.exists(reaping):
                        open(reaping, "w").close()
                    return waitpid(pid, options)

                module.libc = lambda: Libc()
                os.write, os.waitpid = reader_closed_first, marked
                code = module.keep_session([str(writer), str(held.fileno()), "--", sys.executable, "-I", workload,
                                            "worker", ready, release])
            finally:
                os._exit(code)
        self.addCleanup(lambda: alive(keeper) and os.kill(keeper, signal.SIGKILL))
        held.close()
        worker = self.wait_for(ready)
        self.addCleanup(lambda: alive(worker) and os.kill(worker, signal.SIGKILL))
        end, ended = time.monotonic() + LIMIT, None
        while not os.path.exists(reaping) and ended is None:
            self.assertLess(time.monotonic(), end, "the keeper neither reaped nor ended")
            done, status = os.waitpid(keeper, os.WNOHANG)
            ended = status if done else None
            time.sleep(0.01)
        code, out, err = self.run_lock(["--wait", "0", sys.executable, "-I", "-c", "pass"])
        refused = (ended, code, any("slot-1" in line for line in err), alive(worker))
        with open(release, "w"):
            pass
        status = ended if ended is not None else os.waitpid(keeper, 0)[1]
        self.wait_free("slot-1")
        admitted = self.run_lock(["--wait", "5", sys.executable, "-I", "-c", "pass"])
        self.assertEqual((None, 3, True, True, 0, (0, "", [self.reclaimed("slot-1", os.getpid(), ["keeper", "test"])])),
                         refused + (os.waitstatus_to_exitcode(status), admitted))


class ExitCodeTests(TreeCase):
    """main: 2 with the usage line for bad arguments, before anything is made; 127 for a command that can't start;
    128 + N for a command signal N ends."""

    def test_bad_arguments_exit_2_with_the_usage_line_and_make_nothing(self):
        for args in ([], ["--wait"], ["--wait", "x", "true"], ["--wait", "-1", "true"], ["--wait", "1"],
                     ["-x"], ["--wait", "0", "-x"], ["--wait", "1 ", "true"]):
            with self.subTest(args=args):
                self.assertEqual((2, "", [USAGE], False), self.run_lock(args) + (os.path.exists(self.lock_dir),))

    def test_the_slot_keeper_is_no_public_option_and_runs_nothing(self):
        """#1902 security review (R3): `--slot-keeper <descriptor> <descriptors> -- <command>` is refused like any
        other option, with the usage line, and its command never runs (it would write a marker file) and no slot or
        lock folder is made: the keeper starts only inside a heavy-lock that already holds its slots."""
        marker = os.path.join(self.tmp, "ran")
        found = self.run_lock(["--slot-keeper", "1", "", "--", sys.executable, "-I", "-c",
                               "import sys; open(sys.argv[1], 'w').close()", marker])
        self.assertEqual((2, "", [USAGE], False, False), found + (os.path.exists(marker), os.path.exists(self.lock_dir)))

    def test_run_leaves_the_stopping_signals_unblocked_when_the_command_cant_start(self):
        """Characterization (mutation-red: the mutant that drops the unblock in run's Popen failure fails it)."""
        module = load_module()
        before = signal.pthread_sigmask(signal.SIG_BLOCK, [])
        with self.assertRaises(OSError):
            module.run([os.path.join(self.tmp, "missing")], dict(os.environ), ())
        self.assertEqual(before, signal.pthread_sigmask(signal.SIG_BLOCK, []))

    def test_a_command_that_cant_start_exits_127(self):
        missing = os.path.join(self.tmp, "missing")
        code, out, err = self.run_lock([missing])
        self.assertEqual((127, "", ["heavy-lock: %s can't be run: No such file or directory" % missing], ""),
                         (code, out, err, self.slot_text(1)))

    def test_a_command_that_cant_start_leaves_no_signal_blocked(self):
        self.addCleanup(signal.pthread_sigmask, signal.SIG_SETMASK, signal.pthread_sigmask(signal.SIG_BLOCK, []))
        code, lines = self.main_in_process([os.path.join(self.tmp, "missing")], 0)
        self.assertEqual((127, []), (code, sorted(int(n) for n in signal.pthread_sigmask(signal.SIG_BLOCK, []))))

    def test_a_command_ended_by_a_signal_exits_128_plus_its_number(self):
        self.assertEqual((137, "", []), self.run_lock([sys.executable, "-I", "-c",
                                                       "import os, signal; os.kill(os.getpid(), signal.SIGKILL)"]))

    def test_the_wrapper_is_executable_and_runs_heavy_lock(self):
        self.assertTrue(os.path.exists(self.wrapper), "missing " + WRAPPER)
        self.assertEqual(0o755, stat.S_IMODE(os.stat(self.wrapper).st_mode))
        self.assertEqual((5, "w\n", []), self.run_lock([sys.executable, "-I", "-c", "print('w'); raise SystemExit(5)"],
                                                       program=[self.wrapper]))


class RefusalFileTests(TreeCase):
    """#1844: when the caller's environment names an absolute path in REFUSAL_VARIABLE, heavy-lock's own refusal (it
    ran nothing) writes its stderr line there; a command's own exit never does, and the command never sees it."""

    def marker(self):
        """A fresh, absolute path for a refusal file."""
        self.count += 1
        return os.path.join(self.tmp, "refusal-%d" % self.count)

    def refusal_text(self, path):
        """The text of the refusal file, None when there is none."""
        if not os.path.exists(path):
            return None
        with open(path, encoding="utf-8") as f:
            return f.read()

    def reset(self):
        """The project, settings and lock folder as setUp made them."""
        self.write_project(self.project)
        self.write_settings(dict({"lockDir": self.lock_dir}, **self.settings))
        if os.path.islink(self.lock_dir):
            os.unlink(self.lock_dir)
        shutil.rmtree(self.lock_dir, True)

    def test_the_variable_is_named_by_the_module(self):
        self.assertEqual(VARIABLE, getattr(load_module(), "REFUSAL_VARIABLE", None))

    def test_every_own_refusal_writes_its_line_to_the_refusal_file_and_keeps_its_exit_code(self):
        ran, missing = os.path.join(self.tmp, "ran"), os.path.join(self.tmp, "missing")
        sentinel = [sys.executable, "-I", "-c", "open(%r, 'w').close()" % ran]
        real = os.path.join(self.tmp, "real")
        os.mkdir(real, 0o700)

        def project():
            self.write_project("{")

        def settings():
            self.write_settings("{")

        def link():
            os.symlink(real, self.lock_dir)

        def held():
            self.hold()

        path = os.path.join(self.tmp, ".process", "project.json")
        for name, args, setup, code, start in (
                ("no arguments", [], None, 2, USAGE),
                ("--wait with no number", ["--wait"], None, 2, USAGE),
                ("an option and no wrapper", ["-x"] + sentinel, None, 2, USAGE),
                ("a project.json that isn't JSON", sentinel, project, 2, "heavy-lock: project.json %s is not JSON" % path),
                ("settings that aren't JSON", sentinel, settings, 2,
                 "heavy-lock: settings %s is not JSON" % self.settings_path),
                ("a lock folder that is a link", sentinel, link, 2,
                 "heavy-lock: %s can't be opened as a folder: " % self.lock_dir),
                ("a command that can't be started", [missing], None, 127,
                 "heavy-lock: %s can't be run: No such file or directory" % missing),
                ("the wait ran out at capacity", ["--wait", "0"] + sentinel, held, 3,
                 "heavy-lock: refused after waiting 0 s: ")):
            with self.subTest(name=name):
                self.reset()
                if setup:
                    setup()
                found = self.marker()
                code_found, out, err = self.run_lock(args, env=self.env(**{VARIABLE: found}))
                text = self.refusal_text(found)
                mode = stat.S_IMODE(os.stat(found).st_mode) if text is not None else None
                self.assertEqual((code, "", False, err[-1] + "\n", 0o600),
                                 (code_found, out, os.path.exists(ran), text, mode))
                self.assertTrue(err[-1].startswith(start), err)

    def test_a_held_slot_file_that_is_gone_writes_its_line_to_the_refusal_file(self):
        module = load_module()
        module.PROJECT = os.path.join(self.tmp, ".process", "project.json")
        slot, lines, found = os.path.join(self.lock_dir, "slot-1"), [], self.marker()
        real_record = module.record

        def vanish(held, command):
            real_record(held, command)
            os.unlink(slot)

        with unittest.mock.patch.object(module, "record", vanish), \
                unittest.mock.patch.object(module, "run", lambda *args: self.fail("ran")), \
                unittest.mock.patch.object(module, "say", lines.append):
            code = module.main(["a"], self.env(**{VARIABLE: found}))
        self.assertEqual((2, ["heavy-lock: the held slot file is gone from %s" % self.lock_dir],
                          "heavy-lock: the held slot file is gone from %s\n" % self.lock_dir),
                         (code, lines, self.refusal_text(found)))

    def test_a_command_that_ran_passes_its_exit_and_a_refusal_look_alike_through_and_makes_no_file(self):
        look_alike = "heavy-lock: refused after waiting 1 s: x"
        for code in (0, 1, 2, 3, 127):
            with self.subTest(code=code):
                found = self.marker()
                self.assertEqual((code, look_alike + "\n", []),
                                 self.run_lock([sys.executable, "-I", "-c",
                                                "print(%r); raise SystemExit(%d)" % (look_alike, code)],
                                               env=self.env(**{VARIABLE: found})))
                self.assertIsNone(self.refusal_text(found))

    def test_the_command_never_sees_the_variable_and_a_heavy_lock_it_runs_cant_write_the_callers_file(self):
        found = self.marker()
        inner = ("import os, subprocess, sys\n"
                 "print(os.environ.get(%r))\n"
                 "sys.stdout.flush()\n"
                 "sys.exit(subprocess.call([sys.executable, '-I', '-B', %r]))\n" % (VARIABLE, self.script))
        self.assertEqual((2, "None\n", [USAGE]),
                         self.run_lock([sys.executable, "-I", "-c", inner], env=self.env(**{VARIABLE: found})))
        self.assertIsNone(self.refusal_text(found))

    def test_a_value_that_isnt_a_usable_absolute_path_is_ignored_and_changes_nothing_else(self):
        target = os.path.join(self.tmp, "target")
        with open(target, "w") as f:
            f.write("keep\n")
        link = os.path.join(self.tmp, "link")
        os.symlink(target, link)
        for name, value in (("relative", "relative-refusal"), ("empty", ""),
                            ("in a folder that isn't there", os.path.join(self.tmp, "nowhere", "refusal")),
                            ("a link", link)):
            with self.subTest(name=name):
                self.assertEqual((2, "", [USAGE]), self.run_lock([], env=self.env(**{VARIABLE: value})))
                self.assertEqual((False, "keep\n"), (os.path.exists(os.path.join(self.tmp, "relative-refusal")),
                                                      self.refusal_text(target)))

    def test_the_docstring_and_the_wrapper_comment_name_the_variable_in_their_exit_codes(self):
        module = load_module()
        with open(WRAPPER, encoding="utf-8") as f:
            comment = [line for line in f.read().splitlines() if line.startswith("# Exit codes")]
        for name, text in (("the docstring", module.__doc__.split("Exit codes:", 1)[-1]),
                           ("the wrapper comment", " ".join(comment))):
            with self.subTest(name=name):
                self.assertIn(VARIABLE, text)
                for code in ("2", "3", "127"):
                    self.assertRegex(text, r"\b%s\b" % code)
        self.assertIn("absolute", module.__doc__.split("Exit codes:", 1)[-1])


class SettingsRefusalTests(TreeCase):
    """load_settings and check_settings: settings that can't be read or break a rule exit 2, naming the reason,
    before the lock folder is made."""

    def test_bad_settings_exit_2_naming_the_reason_before_anything_is_made(self):
        lock = self.lock_dir
        window = {"from": "08:00", "to": "21:00", "ceiling": 25}
        rows = [("[1]", "is not a JSON object"), ("{", "is not JSON"), ("\xff", "is not JSON"),
                ({"lockDir": lock, "capacity": 1}, ": unknown keys capacity"),
                ({"lockDir": lock, "slots": 0}, ": slots must be a whole number at least 2 (total capacity)"),
                ({"lockDir": lock, "slots": "1"}, ": slots must be a whole number at least 2 (total capacity)"),
                ({"lockDir": lock, "slots": True}, ": slots must be a whole number at least 2 (total capacity)"),
                ({"lockDir": lock, "slots": 1.0}, ": slots must be a whole number at least 2 (total capacity)"),
                ({"lockDir": lock, "slots": 1}, ": slots must be a whole number at least 2 (total capacity)"),
                ({"lockDir": lock, "slots": -1}, ": slots must be a whole number at least 2 (total capacity)"),
                ({"lockDir": "lock"}, ": lockDir must be an absolute path"),
                ({"lockDir": 1}, ": lockDir must be an absolute path"),
                ({"lockDir": lock, "timeZone": "Nowhere/Else"}, ": timeZone must be an IANA time zone"),
                ({"lockDir": lock, "timeZone": 5}, ": timeZone must be an IANA time zone"),
                ({"lockDir": lock, "loadCeilings": []}, ": loadCeilings must be a list of at least one window"),
                ({"lockDir": lock, "loadCeilings": window}, ": loadCeilings must be a list of at least one window")]
        rule = ": each loadCeilings window must have exactly from, to and ceiling"
        for bad in ({"from": "08:00", "to": "21:00"}, dict(window, extra=1), ["08:00", "21:00", 25]):
            rows.append(({"lockDir": lock, "loadCeilings": [window, bad]}, rule))
        for key in ("from", "to"):
            for value in ("24:00", "8:00", "08:60", "08:00 ", 800, "08-00"):
                rows.append(({"lockDir": lock, "loadCeilings": [dict(window, **{key: value})]},
                             ": a window's %s must be a time HH:MM" % key))
        rows.append(({"lockDir": lock, "loadCeilings": [dict(window, to="08:00")]},
                     ": a window's from and to must differ"))
        for value in (0, -1, True, "25", None):
            rows.append(({"lockDir": lock, "loadCeilings": [dict(window, ceiling=value)]},
                         ": a window's ceiling must be a number above 0"))
        for settings, reason in rows:
            with self.subTest(settings=settings):
                self.write_settings(settings)
                code = self.run_lock(["true"])
                sep = " " if reason[0] != ":" else ""
                self.assertEqual((2, "", ["heavy-lock: settings %s%s%s" % (self.settings_path, sep, reason)], False),
                                 code + (os.path.exists(lock),))

    def test_bad_reviewer_slots_in_settings_exit_2_before_anything_is_made(self):
        for value in (0, "1", True, 2):
            with self.subTest(value=value):
                self.write_settings({"lockDir": self.lock_dir, "reviewerSlots": value})
                self.assertEqual((2, "", ["heavy-lock: settings %s: reviewerSlots must be exactly 1"
                                          % self.settings_path], False),
                                 self.run_lock(["true"]) + (os.path.exists(self.lock_dir),))

    def test_a_settings_folder_that_is_a_file_exits_2(self):
        folder = os.path.join(self.tmp, "file")
        with open(folder, "w"):
            pass
        path = os.path.join(folder, "heavy-lock.json")
        code = self.run_lock(["true"], env=self.env(DIRECTOR_SETTINGS_DIR=folder))
        self.assertEqual((2, "", ["heavy-lock: settings %s can't be read: Not a directory" % path]), code)

    def test_settings_that_arent_an_ordinary_file_exit_2_without_blocking(self):
        for name, target in self.not_ordinary_files().items():
            with self.subTest(name=name):
                os.unlink(self.settings_path)
                os.symlink(target, self.settings_path)
                self.assertEqual((2, "", ["heavy-lock: settings %s is not an ordinary file" % self.settings_path],
                                  False), self.run_lock(["true"]) + (os.path.exists(self.lock_dir),))

    def test_good_settings_are_accepted(self):
        self.write_settings({"lockDir": self.lock_dir, "slots": 2, "timeZone": "America/New_York",
                             "loadCeilings": [{"from": "08:00", "to": "21:00", "ceiling": 1000},
                                              {"from": "21:00", "to": "08:00", "ceiling": 1000.5}]})
        self.assertEqual((0, "", []), self.run_lock(["true"]))


class SettingsFolderTests(TreeCase):
    """settings_path and load_settings: the settings are heavy-lock.json in the Director's settings folder,
    DIRECTOR_SETTINGS_DIR else ~/.config/director; a relative folder exits 2; HEAVY_LOCK_SETTINGS is never read."""

    def test_the_settings_are_heavy_lock_json_in_the_director_folder(self):
        module = load_module()
        default = os.path.join(os.path.expanduser("~"), ".config", "director", "heavy-lock.json")
        self.assertEqual(["/x/y/heavy-lock.json", default, default],
                         [module.settings_path(environ) for environ in
                          ({"DIRECTOR_SETTINGS_DIR": "/x/y"}, {}, {"DIRECTOR_SETTINGS_DIR": ""})])

    def test_a_relative_settings_folder_exits_2_before_anything_is_made(self):
        for folder in ("director", "./director", "~/director"):
            with self.subTest(folder=folder):
                self.assertEqual((2, "", ["heavy-lock: settings folder %s must be an absolute path" % folder], False),
                                 self.run_lock(["true"], env=self.env(DIRECTOR_SETTINGS_DIR=folder))
                                 + (os.path.exists(self.lock_dir),))

    def test_heavy_lock_settings_is_never_read(self):
        bad = os.path.join(self.tmp, "bad.json")
        with open(bad, "w") as f:
            f.write("{")
        self.assertEqual((0, "", []), self.run_lock(["true"], env=self.env(HEAVY_LOCK_SETTINGS=bad)))

    def test_the_default_lock_folder_is_under_the_system_temp_folder(self):
        self.assertEqual(os.path.join(tempfile.gettempdir(), "heavy-lock-%d" % os.getuid()), load_module().LOCK_DIR)


class ProjectLockDirTests(TreeCase):
    """main and load_project: heavyRuns.lockDir names the lock folder, "<uid>" standing for this user's numeric ID;
    the settings' lockDir overrides it; a relative one exits 2 before anything is made."""

    def test_a_lock_dir_is_used_with_each_uid_expanded(self):
        uid = str(os.getuid())
        rows = {"once, in project.json": ({"lockDir": os.path.join(self.tmp, "plock-<uid>")}, {},
                                          os.path.join(self.tmp, "plock-" + uid), os.path.join(self.tmp, "plock-<uid>")),
                "twice, in the settings": ({}, {"lockDir": os.path.join(self.tmp, "s-<uid>", "<uid>")},
                                           os.path.join(self.tmp, "s-" + uid, uid), os.path.join(self.tmp, "s-<uid>"))}
        for row, (runs, settings, expanded, literal) in rows.items():
            with self.subTest(row=row):
                self.write_project(dict(MINIMAL, heavyRuns=runs))
                self.write_settings(settings)
                self.assertEqual(((0, "", []), True, False),
                                 (self.run_lock(["true"]), os.path.isdir(expanded), os.path.exists(literal)))

    def test_the_settings_lock_dir_overrides_the_project_lock_dir(self):
        self.write_project(dict(MINIMAL, heavyRuns={"lockDir": os.path.join(self.tmp, "plock")}))
        self.assertEqual(((0, "", []), True, False), (self.run_lock(["true"]), os.path.isdir(self.lock_dir),
                                                      os.path.exists(os.path.join(self.tmp, "plock"))))

    def test_a_relative_project_lock_dir_exits_2_before_anything_is_made(self):
        path = os.path.join(self.tmp, ".process", "project.json")
        self.write_settings({})
        for value in ("plock", "./plock", "~/plock", "", 1, os.path.join(self.tmp, "plock") + "\0x",
                      os.path.join(self.tmp, "plock") + "\ud800x"):  # a lone surrogate can't be a file name
            with self.subTest(value=value):
                self.write_project(dict(MINIMAL, heavyRuns={"lockDir": value}))
                self.assertEqual((2, "", ["heavy-lock: project.json %s: heavyRuns.lockDir must be an absolute path"
                                          % path], False),
                                 self.run_lock(["true"]) + (os.path.exists(os.path.join(self.tmp, "plock")),))


class ProjectRefusalTests(TreeCase):
    """load_project: a project.json that can't be read, or whose heavyRuns breaks a rule, exits 2 before the lock
    folder is made."""

    def test_bad_project_json_exits_2_naming_the_reason(self):
        path = os.path.join(self.tmp, ".process", "project.json")
        runs = {"slots": 2, "commands": [["x"]]}
        rows = [("{", "%s is not JSON" % path), ("[]", "%s is not a JSON object" % path),
                (dict(MINIMAL, heavyRuns=[]), "%s: heavyRuns must be an object" % path)]
        for wait in (-1, True, "5", 1.5):
            rows.append((dict(MINIMAL, heavyRuns=dict(runs, wrapper="w", waitSeconds=wait)),
                         "%s: heavyRuns.waitSeconds must be a whole number" % path))
        for wrapper in ("/bin/sh", "", 1, "name\0suffix", "name\ud800suffix", "\0name", "name\0",
                        "\ud800name", "name\udbff", "name\udc00suffix", "name\udc7fsuffix",
                        "name\udd00suffix", "name\udfffsuffix"):
            rows.append((dict(MINIMAL, heavyRuns=dict(runs, wrapper=wrapper)),
                         "%s: heavyRuns.wrapper must be a path from the repository root" % path))
        for project, reason in rows:
            with self.subTest(project=project):
                self.write_project(project)
                self.assertEqual((2, "", ["heavy-lock: project.json " + reason], False),
                                 self.run_lock(["true"]) + (os.path.exists(self.lock_dir),))

    def test_bad_tuning_keys_in_project_json_exit_2_naming_the_reason(self):
        path = os.path.join(self.tmp, ".process", "project.json")
        window = {"from": "08:00", "to": "21:00", "ceiling": 25}
        rows = [({"slots": value}, "heavyRuns.slots must be a whole number at least 2 (total capacity)")
                for value in (0, "1", True, 1.0, 1, -1)]
        rows += [({"timeZone": value}, "heavyRuns.timeZone must be an IANA time zone") for value in ("Nowhere/Else", 5)]
        rows += [({"loadCeilings": value}, "heavyRuns.loadCeilings must be a list of at least one window")
                 for value in ([], window)]
        rows += [({"loadCeilings": [window, {"from": "08:00", "to": "21:00"}]},
                  "each heavyRuns.loadCeilings window must have exactly from, to and ceiling"),
                 ({"loadCeilings": [dict(window, ceiling=0)]},
                  "a heavyRuns.loadCeilings window's ceiling must be a number above 0")]
        for runs, reason in rows:
            with self.subTest(runs=runs):
                self.write_project(dict(MINIMAL, heavyRuns=runs))
                self.assertEqual((2, "", ["heavy-lock: project.json %s: %s" % (path, reason)], False),
                                 self.run_lock(["true"]) + (os.path.exists(self.lock_dir),))

    def test_bad_reviewer_keys_in_project_json_exit_2_naming_the_reason(self):
        path = os.path.join(self.tmp, ".process", "project.json")
        rows = [({"reviewerSlots": value}, "heavyRuns.reviewerSlots must be exactly 1")
                for value in (0, "1", True, 2)]
        rows += [({"reviewerEnv": value}, "heavyRuns.reviewerEnv must be an object of at least one variable name "
                                          "and its value") for value in ([], {}, "A=1", {"": "x"}, {"A=B": "x"},
                                                                         {"A": 1})]
        for runs, reason in rows:
            with self.subTest(runs=runs):
                self.write_project(dict(MINIMAL, heavyRuns=runs))
                self.assertEqual((2, "", ["heavy-lock: project.json %s: %s" % (path, reason)], False),
                                 self.run_lock(["true"]) + (os.path.exists(self.lock_dir),))

    def test_a_project_json_that_isnt_an_ordinary_file_exits_2_without_blocking(self):
        path = os.path.join(self.tmp, ".process", "project.json")
        for name, target in self.not_ordinary_files().items():
            with self.subTest(name=name):
                os.unlink(path)
                os.symlink(target, path)
                self.assertEqual((2, "", ["heavy-lock: project.json %s is not an ordinary file" % path], False),
                                 self.run_lock(["true"]) + (os.path.exists(self.lock_dir),))

    def test_a_missing_project_json_exits_2(self):
        path = os.path.join(self.tmp, ".process", "project.json")
        os.unlink(path)
        self.assertEqual((2, "", ["heavy-lock: project.json %s can't be read: No such file or directory" % path]),
                         self.run_lock(["true"]))


class FolderTests(TreeCase):
    """open_folder: the lock folder is made mode 0700; one that is a link, isn't a folder, isn't this user's or is
    open to other users exits 2; a slot file that is a link exits 2."""

    def test_the_lock_folder_is_made_private(self):
        for row, value in (("as written", self.lock_dir), ("with a trailing slash", self.lock_dir + "/"),
                           ("ending in /.", self.lock_dir + "/.")):
            with self.subTest(row=row):
                shutil.rmtree(self.lock_dir, True)
                self.write_settings({"lockDir": value})
                self.assertEqual((0, "", []), self.run_lock(["true"]))
                self.assertEqual(0o700, stat.S_IMODE(os.lstat(self.lock_dir).st_mode))

    def test_a_lock_folder_that_is_a_link_or_a_file_exits_2(self):
        target = os.path.join(self.tmp, "real")
        os.mkdir(target, 0o700)
        os.symlink(target, self.lock_dir)
        code = self.run_lock(["true"])
        self.assertEqual((2, ""), code[:2])
        self.assertRegex(code[2][0], "^heavy-lock: %s can't be opened as a folder: " % self.lock_dir)
        os.unlink(self.lock_dir)
        with open(self.lock_dir, "w"):
            pass
        code = self.run_lock(["true"])
        self.assertEqual((2, "", ["heavy-lock: %s can't be opened as a folder: Not a directory" % self.lock_dir]),
                         code)

    def test_a_lock_folder_open_to_other_users_exits_2(self):
        os.mkdir(self.lock_dir)
        for mode in ("0710", "0701", "0702", "0704", "0720", "0740"):
            with self.subTest(mode=mode):
                os.chmod(self.lock_dir, int(mode, 8))
                self.assertEqual((2, "", ["heavy-lock: %s is open to other users (mode %s)" % (self.lock_dir, mode)]),
                                 self.run_lock(["true"]))

    def test_a_lock_folder_that_isnt_this_users_exits_2(self):
        module = load_module()
        os.mkdir(self.lock_dir, 0o700)
        real = os.getuid()
        with unittest.mock.patch.object(module.os, "getuid", lambda: real + 1):
            with self.assertRaises(module.Failure) as raised:
                module.open_folder(self.lock_dir)
        self.assertEqual("%s isn't this user's" % self.lock_dir, str(raised.exception))

    def test_a_settings_lock_dir_that_isnt_this_users_or_is_writable_by_others_exits_2(self):
        self.write_settings({"lockDir": "/"})
        self.assertEqual((2, "", ["heavy-lock: / isn't this user's"]), self.run_lock(["true"]))
        shared = os.path.join(self.tmp, "shared")
        os.mkdir(shared)
        self.write_settings({"lockDir": shared})
        for mode in ("0770", "0703", "0777", "1777"):
            with self.subTest(mode=mode):
                os.chmod(shared, int(mode, 8))
                self.assertEqual((2, "", ["heavy-lock: %s is open to other users (mode %s)" % (shared, mode)]),
                                 self.run_lock(["true"]))

    def test_a_relative_settings_lock_dir_exits_2_before_anything_is_made(self):
        for value in ("lock", "./lock", "~/lock", "", self.lock_dir + "\0x", self.lock_dir + "\ud800x"):
            with self.subTest(value=value):
                self.write_settings({"lockDir": value})
                self.assertEqual((2, "", ["heavy-lock: settings %s: lockDir must be an absolute path"
                                          % self.settings_path], False, False),
                                 self.run_lock(["true"]) + (os.path.exists(self.lock_dir),
                                                            os.path.exists(os.path.join(self.tmp, "~"))))

    def test_a_lock_folder_or_parent_that_cant_be_made_exits_2(self):
        parent = os.path.join(self.tmp, "file")
        with open(parent, "w"):
            pass
        self.write_settings({"lockDir": os.path.join(parent, "a", "lock")})
        self.assertEqual((2, "", ["heavy-lock: %s can't be made: Not a directory" % os.path.join(parent, "a")]),
                         self.run_lock(["true"]))
        closed = os.path.join(self.tmp, "closed")
        os.mkdir(closed, 0o500)
        self.addCleanup(os.chmod, closed, 0o700)
        self.write_settings({"lockDir": os.path.join(closed, "lock")})
        self.assertEqual((2, "", ["heavy-lock: %s can't be made: Permission denied" % os.path.join(closed, "lock")]),
                         self.run_lock(["true"]))

    def test_a_slot_file_that_is_a_link_exits_2(self):
        os.mkdir(self.lock_dir, 0o700)
        target = os.path.join(self.tmp, "elsewhere")
        with open(target, "w"):
            pass
        os.symlink(target, os.path.join(self.lock_dir, "slot-1"))
        code = self.run_lock(["true"])
        self.assertEqual((2, ""), code[:2])
        self.assertRegex(code[2][0], "^heavy-lock: %s can't be opened: " % os.path.join(self.lock_dir, "slot-1"))
        self.assertEqual(0, os.path.getsize(target))

    def test_a_slot_file_is_closed_when_taking_it_fails(self):
        module = load_module()
        os.mkdir(self.lock_dir, 0o700)
        real_open, real_fdopen, opened, made = os.open, os.fdopen, [], []

        def spy_open(*args, **options):
            opened.append(real_open(*args, **options))
            return opened[-1]

        class ReadFails:
            """A slot file whose read fails, as on an I/O error; kept in `made`, so garbage collection never closes
            it for the code under test."""
            def __init__(self, descriptor, mode):
                self.real = real_fdopen(descriptor, mode)
                made.append(self.real)

            def fileno(self):
                return self.real.fileno()

            @property
            def buffer(self):
                return self

            def read(self):
                raise OSError(errno.EIO, "Input/output error")

            def close(self):
                self.real.close()

        def wrap_fails(descriptor, mode):
            raise OSError(errno.EMFILE, "Too many open files")

        def kept(descriptor, mode):
            made.append(real_fdopen(descriptor, mode))
            return made[-1]

        def lock_fails(f, operation):
            raise OSError(errno.ENOLCK, "No locks available")

        folder = module.open_folder(self.lock_dir)
        self.addCleanup(os.close, folder)
        for name, fdopen, flock in (("wrapping it", wrap_fails, module.fcntl.flock),
                                    ("reading it", ReadFails, module.fcntl.flock),
                                    ("locking it", kept, lock_fails)):
            with self.subTest(failing=name):
                opened.clear()
                with contextlib.ExitStack() as cleanup:
                    cleanup.callback(close_all, made, opened)
                    with unittest.mock.patch.object(module.os, "open", spy_open), \
                            unittest.mock.patch.object(module.os, "fdopen", fdopen), \
                            unittest.mock.patch.object(module.fcntl, "flock", flock):
                        with self.assertRaises(OSError):
                            module.try_slot(folder, 1, self.lock_dir)
                    with self.assertRaises(OSError, msg="slot-1's descriptor was left open"):
                        os.fstat(opened[0])

    def test_a_slot_that_isnt_an_ordinary_file_exits_2(self):
        os.mkdir(self.lock_dir, 0o700)
        slot = os.path.join(self.lock_dir, "slot-1")
        os.mkfifo(slot, 0o600)
        self.assertEqual((2, "", ["heavy-lock: %s is not an ordinary file" % slot]), self.run_lock(["true"]))

    # macOS extended ACLs (#1858): helpers.

    def private(self, path=None):
        """`path` (default the lock folder) made mode 0700; its ACL is removed when the test ends."""
        path = path or self.lock_dir
        os.mkdir(path, 0o700)
        os.chmod(path, 0o700)
        self.addCleanup(subprocess.run, ["/bin/chmod", "-N", path], stderr=subprocess.DEVNULL)
        return path

    def write_acl(self, entries, path=None):
        """Replaces the ACL of `path` (default the lock folder) with the native `entries`, each (GUID, kind, rights),
        in order, through acl_copy_int_native and acl_set_fd_np."""
        path = path or self.lock_dir
        subprocess.run(["/bin/chmod", "-N", path], check=True)
        raw = struct.pack("=I16s16sII", 0x012cc16d, bytes(16), bytes(16), len(entries), 0)
        for guid, kind, rights in entries:
            raw += guid + struct.pack("=II", kind, rights)
        lib = system_library()
        acl = lib.acl_copy_int_native(ctypes.create_string_buffer(raw, len(raw)))
        self.assertTrue(acl)
        try:
            descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
            try:
                self.assertEqual(0, lib.acl_set_fd_np(descriptor, acl, 0x100))
            finally:
                os.close(descriptor)
        finally:
            lib.acl_free(acl)

    def add_acl(self, *entries, path=None):
        """Replaces the ACL of `path` (default the lock folder) with the chmod `entries`, placed in order."""
        path = path or self.lock_dir
        subprocess.run(["/bin/chmod", "-N", path], check=True)
        for index, entry in enumerate(entries):
            subprocess.run(["/bin/chmod", "+a#", str(index), entry, path], check=True)

    def owner_entry(self, rights=OWNER_TEXT):
        return "user:%s allow %s" % (pwd.getpwuid(os.getuid()).pw_name, rights)

    def line(self, reason, path=None):
        return "%s %s" % (path or self.lock_dir, reason)

    def refusal(self, reason, path=None):
        return 2, "", ["heavy-lock: " + self.line(reason, path)]

    def verdict(self, module, path=None):
        """None when open_folder accepts `path` (default the lock folder), its descriptor closed, else its Failure; an
        OSError that escapes it is returned as "escaped: <error>", so the test fails on its assertion."""
        try:
            descriptor = module.open_folder(path or self.lock_dir)
        except module.Failure as error:
            return str(error)
        except OSError as error:
            return "escaped: %r" % error
        os.close(descriptor)
        return None

    def run_main(self, module):
        """(exit code, stderr lines, whether the command ran) of `module`'s main on a command that creates a file."""
        sentinel = os.path.join(self.tmp, "sentinel")
        if os.path.exists(sentinel):
            os.unlink(sentinel)
        lines = []
        with unittest.mock.patch.object(module, "PROJECT", os.path.join(self.tmp, ".process", "project.json")), \
                unittest.mock.patch.object(module, "say", lines.append), \
                unittest.mock.patch.object(module.signal, "signal"):
            code = module.main([sys.executable, "-I", "-c", SENTINEL, sentinel], self.env())
        return code, lines, os.path.exists(sentinel)

    def spies(self, stack, module):
        """{name: a mock wrapping it} for each identity lookup and the membership source, patched in `stack`."""
        lib, found = module.libsystem(), {}
        for name in ("mbr_uuid_to_id", "mbr_uid_to_uuid", "mbr_gid_to_uuid", "mbr_check_membership"):
            found[name] = stack.enter_context(unittest.mock.patch.object(lib, name, wraps=getattr(lib, name)))
        found["getgrgid"] = stack.enter_context(
            unittest.mock.patch.object(module.grp, "getgrgid", wraps=module.grp.getgrgid))
        found["group_members"] = stack.enter_context(
            unittest.mock.patch.object(module, "group_members", wraps=module.group_members))
        return found

    # macOS extended ACLs (#1858): end to end through heavy-lock.

    @DARWIN
    def test_an_explicit_everyone_allow_on_the_lock_folder_exits_2(self):
        self.private()
        self.add_acl("group:everyone allow list")
        self.assertEqual(self.refusal(GRANTS), self.run_lock(["true"]))

    @DARWIN
    def test_an_inherited_everyone_allow_exits_2(self):
        parent = self.private(os.path.join(self.tmp, "parent"))
        self.add_acl("everyone allow list,file_inherit,directory_inherit", path=parent)
        made = os.path.join(parent, "made")
        os.mkdir(made, 0o700)
        for row, path in (("made by heavy-lock", os.path.join(parent, "lock")), ("made before", made)):
            with self.subTest(row=row):
                self.write_settings({"lockDir": path, "slots": 2})
                self.assertEqual(self.refusal(GRANTS, path), self.run_lock(["true"]))

    @DARWIN
    def test_an_only_inherit_grant_applies_to_a_child_folder_and_not_the_folder(self):
        self.private()
        self.add_acl("everyone allow list,directory_inherit,only_inherit")
        self.assertEqual((0, "", []), self.run_lock(["true"]))
        child = os.path.join(self.lock_dir, "child")
        os.mkdir(child, 0o700)
        self.write_settings({"lockDir": child, "slots": 2})
        self.assertEqual(self.refusal(GRANTS, child), self.run_lock(["true"]))

    @DARWIN
    def test_a_deny_before_an_allow_of_the_same_identity_covers_only_its_rights(self):
        self.private()
        self.add_acl("user:nobody deny list,search", "user:nobody allow list,search")
        self.assertEqual((0, "", []), self.run_lock(["true"]))
        self.add_acl("user:nobody deny list", "user:nobody allow list,search")
        self.assertEqual(self.refusal(GRANTS), self.run_lock(["true"]))

    @DARWIN
    def test_an_everyone_deny_covers_any_later_allow_of_its_rights(self):
        self.private()
        rows = (("user:nobody allow list", (0, "", [])), ("everyone allow list", (0, "", [])),
                ("user:nobody allow list,search", self.refusal(GRANTS)))
        for allow, expected in rows:
            with self.subTest(allow=allow):
                self.add_acl(self.owner_entry(), "everyone deny list", allow)
                self.assertEqual(expected, self.run_lock(["true"]))

    @DARWIN
    def test_a_staff_deny_before_a_staff_allow_runs_and_a_staff_allow_alone_exits_2(self):
        self.private()
        self.add_acl(self.owner_entry("list"), "group:staff deny list", "group:staff allow list")
        self.assertEqual((0, "", []), self.run_lock(["true"]))
        self.add_acl(self.owner_entry("list"), "group:staff allow list")
        sentinel = os.path.join(self.tmp, "sentinel")
        self.assertEqual(self.refusal(UNDETERMINED) + (False,),
                         self.run_lock([sys.executable, "-I", "-c", SENTINEL, sentinel]) + (os.path.exists(sentinel),))

    @DARWIN
    def test_the_first_applying_entry_decides_a_right(self):
        self.private()
        for entries in (("user:nobody allow list", "user:nobody deny list"),
                        ("user:nobody deny list,directory_inherit,only_inherit", "user:nobody allow list")):
            with self.subTest(entries=entries):
                self.add_acl(*entries)
                self.assertEqual(self.refusal(GRANTS), self.run_lock(["true"]))

    @DARWIN
    def test_a_one_entry_everyone_deny_is_no_grant(self):
        module = load_module()
        self.private()
        descriptor = os.open(self.lock_dir, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, descriptor)
        subprocess.run(["/bin/chmod", "+a", "everyone deny list", self.lock_dir], check=True)
        self.assertIsNone(module.acl_grant(descriptor, os.getuid()))
        self.assertEqual((2, "", ["heavy-lock: %s can't be opened as a folder: Permission denied" % self.lock_dir]),
                         self.run_lock(["true"]))

    @DARWIN
    def test_generic_rights_are_expanded(self):
        self.private()
        self.write_acl([(nobody(), ALLOW, GENERIC_READ)])
        self.assertEqual(self.refusal(GRANTS), self.run_lock(["true"]))

    @DARWIN
    def test_the_owner_and_nobody_principals_grant_no_other_identity(self):
        self.private()
        for name, principal in (("OWNER", OWNER_PRINCIPAL), ("NOBODY", NOBODY_PRINCIPAL)):
            with self.subTest(principal=name):
                self.write_acl([(principal, ALLOW, LIST)])
                self.assertEqual((0, "", []), self.run_lock(["true"]))

    @DARWIN
    def test_a_deny_only_or_owner_only_acl_runs(self):
        self.private()
        for entry in ("user:nobody deny list,add_file", self.owner_entry("list")):
            with self.subTest(entry=entry):
                self.add_acl(entry)
                self.assertEqual((0, "", []), self.run_lock(["true"]))

    @DARWIN
    def test_the_mode_line_wins_over_an_acl_grant(self):
        self.private()
        os.chmod(self.lock_dir, 0o740)
        self.add_acl("group:everyone allow list")
        self.assertEqual((2, "", ["heavy-lock: %s is open to other users (mode 0740)" % self.lock_dir]),
                         self.run_lock(["true"]))

    # macOS extended ACLs (#1858): through the module.

    @DARWIN
    def test_an_everyone_deny_covers_without_any_lookup(self):
        module = load_module()
        self.private()
        self.write_acl([(OWNER_PRINCIPAL, ALLOW, OWNER_RIGHTS), (EVERYONE, DENY, LIST), (nobody(), ALLOW, LIST)])
        with contextlib.ExitStack() as stack:
            watched = self.spies(stack, module)
            self.assertIsNone(self.verdict(module))
        for name in ("mbr_uuid_to_id", "mbr_uid_to_uuid", "mbr_gid_to_uuid", "getgrgid", "group_members"):
            with self.subTest(lookup=name):
                watched[name].assert_not_called()

    @DARWIN
    def test_a_group_deny_never_covers_through_membership(self):
        module = load_module()
        lib = module.libsystem()
        developer = group_guid(grp.getgrnam("_developer").gr_gid)
        self.private()

        def member(user, group, found):
            found._obj.value = 1
            return 0
        for name, deny in (("_developer", developer), ("GROUP", GROUP_PRINCIPAL)):
            with self.subTest(deny=name):
                self.write_acl([(OWNER_PRINCIPAL, ALLOW, OWNER_RIGHTS), (deny, DENY, LIST), (nobody(), ALLOW, LIST)])
                with unittest.mock.patch.object(lib, "mbr_check_membership", side_effect=member) as stub:
                    self.assertEqual((2, ["heavy-lock: " + self.line(UNDETERMINED)], False), self.run_main(module))
                stub.assert_not_called()

    @DARWIN
    def test_a_containing_groups_deny_never_covers_a_group_allow(self):
        module = load_module()
        self.private()
        self.write_acl([(OWNER_PRINCIPAL, ALLOW, OWNER_RIGHTS),
                        (group_guid(grp.getgrnam("_developer").gr_gid), DENY, LIST),
                        (group_guid(grp.getgrnam("admin").gr_gid), ALLOW, LIST)])
        with unittest.mock.patch.object(module, "group_members", membership(me(), nobody())):
            self.assertEqual(self.line(UNDETERMINED), self.verdict(module))

    @DARWIN
    def test_complete_membership_with_each_non_owner_denied_is_accepted(self):
        module = load_module()
        self.private()
        owner = (OWNER_PRINCIPAL, ALLOW, OWNER_RIGHTS)
        allow = (staff(), ALLOW, LIST | SEARCH)
        source = membership(me(), nobody(), daemon())
        rows = (("both denied", [owner, (nobody(), DENY, LIST | SEARCH), (daemon(), DENY, LIST | SEARCH), allow], None),
                ("daemon not denied", [owner, (nobody(), DENY, LIST | SEARCH), allow], self.line(GRANTS)))
        for row, entries, expected in rows:
            with self.subTest(row=row):
                self.write_acl(entries)
                with unittest.mock.patch.object(module, "group_members", source):
                    self.assertEqual(expected, self.verdict(module))

    @DARWIN
    def test_incomplete_membership_is_refused_unless_an_identical_deny_covers(self):
        module = load_module()
        self.private()
        for row, members in (("only the owner", (me(),)), ("no members", ())):
            with self.subTest(row=row):
                self.write_acl([(OWNER_PRINCIPAL, ALLOW, OWNER_RIGHTS), (staff(), ALLOW, LIST)])
                with unittest.mock.patch.object(module, "group_members", membership(*members, complete=False)):
                    self.assertEqual(self.line(UNDETERMINED), self.verdict(module))
        self.write_acl([(OWNER_PRINCIPAL, ALLOW, OWNER_RIGHTS), (staff(), DENY, LIST), (staff(), ALLOW, LIST)])
        with unittest.mock.patch.object(module, "group_members", membership(me(), complete=False)) as source:
            self.assertIsNone(self.verdict(module))
        source.assert_not_called()

    @DARWIN
    def test_a_staff_allow_alone_follows_the_membership_evidence(self):
        module = load_module()
        self.private()
        self.write_acl([(staff(), ALLOW, LIST)])
        rows = (("complete, only the owner", membership(me()), None),
                ("complete, nobody too", membership(me(), nobody()), self.line(GRANTS)),
                ("incomplete", membership(me(), nobody(), complete=False), self.line(UNDETERMINED)))
        for row, source, expected in rows:
            with self.subTest(row=row):
                with unittest.mock.patch.object(module, "group_members", source):
                    self.assertEqual(expected, self.verdict(module))

    @DARWIN
    def test_an_allow_qualifier_that_cant_be_resolved_is_refused(self):
        module = load_module()
        lib = module.libsystem()
        missing = 424242
        with self.assertRaises(KeyError):
            pwd.getpwuid(missing)
        self.private()
        self.write_acl([(UNKNOWN_GUID, ALLOW, LIST)])
        rows = (("no such GUID", resolving(lib.mbr_uuid_to_id, UNKNOWN_GUID, errno.ENOENT)),
                ("a UID with no account", resolving(lib.mbr_uuid_to_id, UNKNOWN_GUID, 0, missing, 0)))
        for row, fake in rows:
            with self.subTest(row=row):
                with unittest.mock.patch.object(lib, "mbr_uuid_to_id", fake):
                    self.assertEqual(self.line(UNDETERMINED), self.verdict(module))

    @DARWIN
    def test_an_everyone_allow_is_judged_for_each_non_owner_account(self):
        module = load_module()
        mine, none, other = pwd.getpwuid(os.getuid()), pwd.getpwnam("nobody"), pwd.getpwnam("daemon")
        rows = (("owner and nobody", [], [mine, none], GRANTS),
                ("owner only", [], [mine], UNDETERMINED),
                ("nobody denied", [(nobody(), DENY, LIST)], [mine, none], UNDETERMINED),
                ("daemon not denied", [(nobody(), DENY, LIST)], [mine, none, other], GRANTS))
        self.private()
        for row, denies, accounts, reason in rows:
            with self.subTest(row=row):
                self.write_acl(denies + [(EVERYONE, ALLOW, LIST)])
                with unittest.mock.patch.object(module.pwd, "getpwall", return_value=accounts):
                    self.assertEqual(self.line(reason), self.verdict(module))

    @DARWIN
    def test_an_acl_that_cant_be_read_exits_2_running_nothing(self):
        module = load_module()
        lib = module.libsystem()
        self.private()
        self.write_acl([(nobody(), DENY, LIST), (nobody(), ALLOW, LIST | SEARCH)])
        size = 44 + 24 * 2
        invalid, failed, memory = "Invalid argument", "Input/output error", "Cannot allocate memory"
        rows = (("acl_get_fd_np", "EACCES", failing(lib.acl_get_fd_np, 1, None, errno.EACCES), "Permission denied"),
                ("acl_dup", "NULL", failing(lib.acl_dup, 1, None, errno.ENOMEM), memory),
                ("acl_valid", "-1", failing(lib.acl_valid, 1, -1, errno.EINVAL), invalid),
                ("acl_size", "not 44 + 24n", lambda acl: size + 1, invalid),
                ("acl_copy_ext_native", "short write",
                 rewritten(lib.acl_copy_ext_native, 0, b"", lambda found: found - 24), invalid),
                ("acl_copy_ext_native", "wrong magic",
                 rewritten(lib.acl_copy_ext_native, 0, struct.pack("=I", 0)), invalid),
                ("acl_copy_ext_native", "GUID", rewritten(lib.acl_copy_ext_native, 44, b"\0"), invalid),
                ("acl_copy_ext_native", "kind", rewritten(lib.acl_copy_ext_native, 60, struct.pack("=I", ALLOW)),
                 invalid),
                ("acl_get_entry", "first EIO", failing(lib.acl_get_entry, 1, -1, errno.EIO), failed),
                ("acl_get_entry", "later EIO", failing(lib.acl_get_entry, 2, -1, errno.EIO), failed),
                ("acl_get_entry", "EINVAL before the first", failing(lib.acl_get_entry, 1, -1, errno.EINVAL),
                 invalid),
                ("acl_get_entry", "EINVAL after the deny", failing(lib.acl_get_entry, 2, -1, errno.EINVAL),
                 invalid),
                ("acl_get_tag_type", "-1", failing(lib.acl_get_tag_type, 1, -1, errno.EIO), failed),
                ("acl_get_flagset_np", "-1", failing(lib.acl_get_flagset_np, 1, -1, errno.EIO), failed),
                ("acl_get_flag_np", "-1", failing(lib.acl_get_flag_np, 1, -1, errno.EIO), failed),
                ("acl_get_qualifier", "NULL", failing(lib.acl_get_qualifier, 1, None, errno.ENOMEM), memory))
        for name, how, fake, reason in rows:
            with self.subTest(call=name, failure=how):
                with unittest.mock.patch.object(lib, name, fake):
                    self.assertEqual((2, ["heavy-lock: %s can't have its ACL read: %s" % (self.lock_dir, reason)],
                                      False), self.run_main(module))

    @DARWIN
    def test_a_failing_qualifier_lookup_exits_2_running_nothing(self):
        module = load_module()
        lib = module.libsystem()
        self.private()
        self.write_acl([(nobody(), ALLOW, LIST)])
        with unittest.mock.patch.object(lib, "mbr_uuid_to_id", resolving(lib.mbr_uuid_to_id, nobody(), errno.EIO)):
            self.assertEqual((2, ["heavy-lock: " + self.line(UNDETERMINED)], False), self.run_main(module))

    @DARWIN
    def test_the_real_membership_source_never_proves_a_group_complete(self):
        module = load_module()
        lib = module.libsystem()
        guids = (staff(), UNKNOWN_GUID, EVERYONE)
        with contextlib.ExitStack() as stack:
            watched = [stack.enter_context(unittest.mock.patch.object(module.subprocess, name))
                       for name in ("run", "Popen", "check_output")]
            watched += [stack.enter_context(unittest.mock.patch.object(module.pwd, "getpwall")),
                        stack.enter_context(unittest.mock.patch.object(module.grp, "getgrall")),
                        stack.enter_context(unittest.mock.patch.object(module.grp, "getgrgid")),
                        stack.enter_context(unittest.mock.patch.object(module.grp, "getgrnam")),
                        stack.enter_context(unittest.mock.patch.object(lib, "mbr_check_membership"))]
            found = [module.group_members(guid) for guid in guids]
        self.assertEqual([((), False)] * 3, found)
        for mock in watched:
            mock.assert_not_called()

    @DARWIN
    def test_a_user_omitted_from_every_enumeration_is_never_ruled_out(self):
        module = load_module()
        real = pwd.getpwuid(os.getuid())
        gid = grp.getgrnam("staff").gr_gid
        # The owner's entry, its primary group controlled to staff, whatever the real account's is.
        owner = pwd.struct_passwd((real.pw_name, real.pw_passwd, real.pw_uid, gid, real.pw_gecos, real.pw_dir,
                                   real.pw_shell))
        listed = grp.struct_group(("staff", "*", gid, []))
        self.private()
        self.add_acl(self.owner_entry("list"), "group:staff allow list")
        real_run = subprocess.run
        record = "<dict><key>dsAttrTypeStandard:RecordName</key><array><string>%s</string></array>%s</dict>"
        users = record % (owner.pw_name, "<key>dsAttrTypeStandard:PrimaryGroupID</key><array><string>%d</string>"
                                         "</array>" % gid)
        group = record % ("staff", "<key>dsAttrTypeStandard:PrimaryGroupID</key><array><string>%d</string>"
                                   "</array>" % gid)  # no GroupMembership, GroupMembers or NestedGroups
        plist = "<?xml version=\"1.0\"?><plist version=\"1.0\"><array>%s</array></plist>"

        def run(args, *rest, **options):
            """dscl answers per query: only the owner in /Users, staff with no members in /Groups."""
            args = [str(arg) for arg in args]
            if os.path.basename(args[0]) != "dscl":
                return real_run(args, *rest, **options)
            if any(arg.startswith("/Users") for arg in args):
                return subprocess.CompletedProcess(args, 0, stdout=plist % users, stderr="")
            if any(arg.startswith("/Groups") for arg in args):
                return subprocess.CompletedProcess(args, 0, stdout=plist % group, stderr="")
            return subprocess.CompletedProcess(args, 0, stdout=plist % "", stderr="")
        with unittest.mock.patch.object(module.pwd, "getpwall", return_value=[owner]), \
                unittest.mock.patch.object(module.grp, "getgrgid", return_value=listed), \
                unittest.mock.patch.object(module.grp, "getgrall", return_value=[listed]), \
                unittest.mock.patch.object(module.subprocess, "run", run):
            self.assertEqual((2, ["heavy-lock: " + self.line(UNDETERMINED)], False), self.run_main(module))

    @DARWIN
    def test_the_group_principal_means_the_folders_owning_group(self):
        module = load_module()
        self.private()
        owning = group_guid(os.stat(self.lock_dir).st_gid)
        self.write_acl([(GROUP_PRINCIPAL, ALLOW, LIST)])
        for row, source, expected in (("nobody in it", membership(me(), nobody()), self.line(GRANTS)),
                                      ("only the owner", membership(me()), None)):
            with self.subTest(row=row):
                with unittest.mock.patch.object(module, "group_members", source):
                    self.assertEqual(expected, self.verdict(module))
                self.assertEqual([unittest.mock.call(owning)], source.call_args_list)

    @DARWIN
    def test_zero_rights_entries_grant_nothing_without_a_lookup(self):
        module = load_module()
        self.private()
        for row, guid in (("staff", staff()), ("an unknown GUID", UNKNOWN_GUID)):
            with self.subTest(row=row):
                self.write_acl([(guid, ALLOW, 0)])
                with contextlib.ExitStack() as stack:
                    watched = self.spies(stack, module)
                    self.assertIsNone(self.verdict(module))
                for name in ("mbr_uuid_to_id", "group_members", "mbr_check_membership"):
                    watched[name].assert_not_called()

    @DARWIN
    def test_a_deny_only_acl_needs_no_lookup(self):
        module = load_module()
        lib = module.libsystem()
        self.private()
        self.write_acl([(UNKNOWN_GUID, DENY, LIST)])
        lookup = unittest.mock.Mock(side_effect=resolving(lib.mbr_uuid_to_id, UNKNOWN_GUID, errno.ENOENT))
        with unittest.mock.patch.object(lib, "mbr_uuid_to_id", lookup), \
                unittest.mock.patch.object(module, "group_members", membership()) as source:
            self.assertIsNone(self.verdict(module))
        lookup.assert_not_called()
        source.assert_not_called()
        # The owner can also belong to this group. Deny creation so the kernel
        # still lets the test open the directory to inspect its deny-only ACL.
        self.write_acl([(GROUP_PRINCIPAL, DENY, ADD_FILE)])
        with unittest.mock.patch.object(module.grp, "getgrgid", side_effect=KeyError(0)):
            self.assertIsNone(self.verdict(module))

    @DARWIN
    def test_a_deny_that_cant_be_resolved_leaves_access_undetermined(self):
        module = load_module()
        lib = module.libsystem()
        self.private()
        self.write_acl([(UNKNOWN_GUID, DENY, LIST), (nobody(), ALLOW, LIST)])
        with unittest.mock.patch.object(lib, "mbr_uuid_to_id",
                                        resolving(lib.mbr_uuid_to_id, UNKNOWN_GUID, errno.ENOENT)):
            self.assertEqual(self.line(UNDETERMINED), self.verdict(module))

    @DARWIN
    def test_identical_group_principals_cover_without_a_lookup(self):
        module = load_module()
        self.private()
        self.write_acl([(OWNER_PRINCIPAL, ALLOW, OWNER_RIGHTS), (GROUP_PRINCIPAL, DENY, LIST),
                        (GROUP_PRINCIPAL, ALLOW, LIST)])
        for row in ("owning group unresolved", "owning group resolved"):
            with self.subTest(row=row):
                with contextlib.ExitStack() as stack:
                    watched = self.spies(stack, module)
                    if row == "owning group unresolved":
                        watched["getgrgid"].side_effect = KeyError(0)
                    self.assertIsNone(self.verdict(module))
                for name in ("getgrgid", "mbr_gid_to_uuid", "mbr_uuid_to_id", "group_members",
                             "mbr_check_membership"):
                    watched[name].assert_not_called()

    @DARWIN
    def test_a_right_an_identical_group_principal_deny_leaves_open_is_judged(self):
        module = load_module()
        self.private()
        self.write_acl([(OWNER_PRINCIPAL, ALLOW, OWNER_RIGHTS), (GROUP_PRINCIPAL, DENY, LIST),
                        (GROUP_PRINCIPAL, ALLOW, LIST | SEARCH)])
        with unittest.mock.patch.object(module.grp, "getgrgid", side_effect=KeyError(0)):
            self.assertEqual(self.line(UNDETERMINED), self.verdict(module))
        with unittest.mock.patch.object(module, "group_members", membership(me(), nobody())):
            self.assertEqual(self.line(GRANTS), self.verdict(module))

    @DARWIN
    def test_an_everyone_deny_covers_group_principal_entries_without_a_lookup(self):
        module = load_module()
        self.private()
        owner = (OWNER_PRINCIPAL, ALLOW, OWNER_RIGHTS)
        self.write_acl([owner, (GROUP_PRINCIPAL, DENY, LIST), (EVERYONE, DENY, LIST), (nobody(), ALLOW, LIST)])
        with unittest.mock.patch.object(module.grp, "getgrgid", side_effect=KeyError(0)):
            self.assertIsNone(self.verdict(module))
        self.write_acl([owner, (EVERYONE, DENY, LIST), (GROUP_PRINCIPAL, ALLOW, LIST)])
        with unittest.mock.patch.object(module.grp, "getgrgid", side_effect=KeyError(0)) as lookup, \
                unittest.mock.patch.object(module, "group_members", membership()) as source:
            self.assertIsNone(self.verdict(module))
        lookup.assert_not_called()
        source.assert_not_called()

    @DARWIN
    def test_an_unrecognized_right_reaching_a_user_is_refused_unless_covered(self):
        module = load_module()
        self.private()
        owner = (OWNER_PRINCIPAL, ALLOW, OWNER_RIGHTS)
        rights = GENERIC_READ | ADD_FILE | UNRECOGNIZED
        rows = (("alone", [(nobody(), ALLOW, UNRECOGNIZED)], self.line(UNDETERMINED)),
                ("covered", [owner, (EVERYONE, DENY, rights), (nobody(), ALLOW, rights)], None),
                ("left open", [owner, (EVERYONE, DENY, GENERIC_READ | ADD_FILE), (nobody(), ALLOW, rights)],
                 self.line(UNDETERMINED)))
        for row, entries, expected in rows:
            with self.subTest(row=row):
                self.write_acl(entries)
                self.assertEqual(expected, self.verdict(module))

    @DARWIN
    def test_an_unrecognized_right_reaching_only_the_owner_is_accepted(self):
        module = load_module()
        self.private()
        self.write_acl([(OWNER_PRINCIPAL, ALLOW, OWNER_RIGHTS), (staff(), ALLOW, LIST | UNRECOGNIZED)])
        for row, source, expected in (("complete", membership(me()), None),
                                      ("incomplete", membership(me(), complete=False), self.line(UNDETERMINED))):
            with self.subTest(row=row):
                with unittest.mock.patch.object(module, "group_members", source):
                    self.assertEqual(expected, self.verdict(module))

    # macOS extended ACLs (#1858), conformance round 1.

    @DARWIN
    def test_a_last_entry_call_other_than_minus_one_is_a_read_error(self):
        module = load_module()
        lib = module.libsystem()
        self.private()
        self.write_acl([(nobody(), DENY, LIST), (nobody(), ALLOW, LIST | SEARCH)])
        # Call 3 is the one past the second and last entry: it answers 1 with errno EINVAL, not -1.
        with unittest.mock.patch.object(lib, "acl_get_entry", failing(lib.acl_get_entry, 3, 1, errno.EINVAL)):
            self.assertEqual((2, ["heavy-lock: %s can't have its ACL read: Invalid argument" % self.lock_dir], False),
                             self.run_main(module))

    @DARWIN
    def test_errno_is_reset_before_each_acl_and_membership_call(self):
        """Every libSystem call here leaves errno set when it succeeds (success doesn't define errno), so each ACL
        and membership call, acl_free and mbr_* included, must start with errno reset to 0."""
        module = load_module()
        lib = module.libsystem()
        self.private()
        self.write_acl([(GROUP_PRINCIPAL, ALLOW, LIST), (nobody(), ALLOW, LIST)])
        seen = []

        def stale(name, real):
            def call(*args):
                seen.append((name, ctypes.get_errno()))
                found = real(*args)
                if found not in (-1, None):
                    ctypes.set_errno(errno.EIO)
                return found
            return call
        names = ("acl_get_fd_np", "acl_dup", "acl_valid", "acl_free", "acl_size", "acl_copy_ext_native",
                 "acl_get_entry", "acl_get_tag_type", "acl_get_flagset_np", "acl_get_flag_np", "acl_get_qualifier",
                 "mbr_uid_to_uuid", "mbr_gid_to_uuid", "mbr_uuid_to_id")
        source = membership(me())
        with contextlib.ExitStack() as stack:
            for name in names:
                stack.enter_context(unittest.mock.patch.object(lib, name, stale(name, getattr(lib, name))))
            stack.enter_context(unittest.mock.patch.object(module, "group_members", source))
            self.assertEqual(self.line(GRANTS), self.verdict(module))
        self.assertEqual(set(names), {name for name, _ in seen})
        self.assertEqual([], [(name, code) for name, code in seen if code])

    @DARWIN
    def test_an_everyone_candidate_whose_guid_cant_be_found_leaves_access_undetermined(self):
        module = load_module()
        lib = module.libsystem()
        mine, other, none = pwd.getpwuid(os.getuid()), pwd.getpwnam("daemon"), pwd.getpwnam("nobody")
        self.private()
        self.write_acl([(EVERYONE, ALLOW, LIST)])
        real = lib.mbr_uid_to_uuid

        def lookup(uid, found):
            return errno.ENOENT if uid == other.pw_uid else real(uid, found)
        # daemon's GUID can't be found; nobody, listed after it, would be granted.
        with unittest.mock.patch.object(module.pwd, "getpwall", return_value=[mine, other, none]), \
                unittest.mock.patch.object(lib, "mbr_uid_to_uuid", lookup):
            self.assertEqual(self.line(UNDETERMINED), self.verdict(module))

    @DARWIN
    def test_an_unrecognized_right_beside_a_granted_one_is_undetermined(self):
        module = load_module()
        self.private()
        self.write_acl([(nobody(), ALLOW, LIST | UNRECOGNIZED)])
        self.assertEqual(self.line(UNDETERMINED), self.verdict(module))

    @DARWIN
    def test_an_account_listing_that_fails_leaves_access_undetermined(self):
        module = load_module()
        self.private()
        self.write_acl([(EVERYONE, ALLOW, LIST)])
        with unittest.mock.patch.object(module.pwd, "getpwall", side_effect=OSError(errno.EIO, "Input/output error")):
            self.assertEqual(self.line(UNDETERMINED), self.verdict(module))

    @DARWIN
    def test_an_account_lookup_that_fails_leaves_access_undetermined(self):
        module = load_module()
        self.private()
        self.write_acl([(nobody(), ALLOW, LIST)])
        with unittest.mock.patch.object(module.pwd, "getpwuid", side_effect=OSError(errno.EIO, "Input/output error")):
            self.assertEqual(self.line(UNDETERMINED), self.verdict(module))

    @DARWIN
    def test_a_group_lookup_that_fails_leaves_access_undetermined(self):
        module = load_module()
        self.private()
        for row, guid in (("staff", staff()), ("GROUP", GROUP_PRINCIPAL)):
            with self.subTest(row=row):
                self.write_acl([(guid, ALLOW, LIST)])
                with unittest.mock.patch.object(module.grp, "getgrgid",
                                                side_effect=OSError(errno.EIO, "Input/output error")):
                    self.assertEqual(self.line(UNDETERMINED), self.verdict(module))

    # macOS extended ACLs (#1858), conformance round 2.

    @DARWIN
    def test_an_owning_group_that_cant_be_read_leaves_access_undetermined(self):
        module = load_module()
        self.private()
        self.write_acl([(GROUP_PRINCIPAL, ALLOW, LIST)])
        real, calls = os.fstat, []

        def fstat(descriptor):
            """open_folder's own check (call 1) reads the folder; the owning-group read (call 2) fails."""
            calls.append(descriptor)
            if len(calls) == 2:
                raise OSError(errno.EIO, "Input/output error")
            return real(descriptor)
        with unittest.mock.patch.object(module.os, "fstat", fstat):
            self.assertEqual(self.line(UNDETERMINED), self.verdict(module))
        self.assertEqual(2, len(calls))


class CeilingTests(unittest.TestCase):
    """ceiling: the load ceiling of the window holding the time, each from its start up to, not including, its
    end, past midnight when it wraps; the lowest ceiling between windows; None with no table."""
    table = {"loadCeilings": [{"from": "08:00", "to": "21:00", "ceiling": 25},
                              {"from": "21:00", "to": "08:00", "ceiling": 45}]}

    def test_each_window_and_both_boundaries(self):
        module = load_module()
        rows = (("07:59", 45), ("08:00", 25), ("12:00", 25), ("20:59", 25), ("21:00", 45), ("23:59", 45),
                ("00:00", 45), ("03:00", 45))
        found = [(clock, module.ceiling(self.table, datetime.datetime(2026, 11, 13, int(clock[:2]),
                                                                      int(clock[3:])))) for clock, _ in rows]
        self.assertEqual(list(rows), found)

    def test_a_window_past_midnight_listed_first_holds_its_start_and_not_its_end(self):
        module = load_module()
        table = {"loadCeilings": list(reversed(self.table["loadCeilings"]))}
        rows = (("20:59", 25), ("21:00", 45), ("07:59", 45), ("08:00", 25))
        self.assertEqual(list(rows), [(clock, module.ceiling(table, datetime.datetime(2026, 11, 13, int(clock[:2]),
                                                                                       int(clock[3:]))))
                                      for clock, _ in rows])

    def test_a_window_holds_its_start_when_its_ceiling_is_the_higher(self):
        module = load_module()
        table = {"loadCeilings": [{"from": "08:00", "to": "21:00", "ceiling": 45},
                                  {"from": "21:00", "to": "08:00", "ceiling": 25}]}
        self.assertEqual([45, 25], [module.ceiling(table, datetime.datetime(2026, 11, 13, hour, 0)) for hour in (8, 21)])

    def test_a_missing_table_has_no_ceiling(self):
        module = load_module()
        self.assertEqual([None, None], [module.ceiling({}, datetime.datetime(2026, 11, 13, 8, 0)),
                                        module.ceiling({"slots": 2},datetime.datetime(2026, 11, 13, 22, 0))])

    def test_a_time_in_no_window_takes_the_lowest_ceiling(self):
        module = load_module()
        table = {"loadCeilings": [{"from": "08:00", "to": "09:00", "ceiling": 30},
                                  {"from": "10:00", "to": "11:00", "ceiling": 20}]}
        self.assertEqual([20, 30, 20], [module.ceiling(table, datetime.datetime(2026, 11, 13, hour, 30))
                                        for hour in (9, 8, 10)])

    def test_the_time_is_read_in_the_settings_time_zone(self):
        module = load_module()
        found = module.current_time({"timeZone": "America/New_York"})
        self.assertEqual("America/New_York", str(found.tzinfo))
        self.assertIsNone(module.current_time({}).tzinfo)


class FakeClock:
    def __init__(self):
        self.now, self.sleeps = 100.0, 0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps += 1
        self.now += seconds


class LoadTests(unittest.TestCase):
    """attempt and acquire: over the load ceiling, a caller waits, runs once the load is at or below it, and on
    timeout refuses naming the load and its ceiling."""

    def setUp(self):
        self.module = load_module()
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.path = os.path.join(self.tmp, "lock")
        self.folder = self.module.open_folder(self.path)
        self.addCleanup(os.close, self.folder)
        self.settings = {"loadCeilings": [{"from": "00:00", "to": "12:00", "ceiling": 25},
                                          {"from": "12:00", "to": "00:00", "ceiling": 25}]}

    def acquire(self, loads, wait):
        lines, clock = [], FakeClock()
        self.module.RETRY = 0.25  # exact in binary, so the fake clock's sums are exact
        with unittest.mock.patch.object(self.module.os, "getloadavg", side_effect=[(load, 0, 0) for load in loads]):
            try:
                held, stale, waited = self.module.acquire(self.folder, self.settings, self.path, wait, lines.append,
                                                          clock)
            except self.module.Refused as error:
                return lines, str(error), clock.sleeps
        held.close()
        return lines, waited, clock.sleeps

    def test_over_the_ceiling_it_waits_and_runs_once_the_load_is_at_or_below_it(self):
        lines, waited, sleeps = self.acquire([30.5, 26, 25], 10)
        self.assertEqual((["heavy-lock: waiting up to 10 s: the 1-minute load 30.50 is over the ceiling 25"], 2),
                         (lines, sleeps))
        self.assertEqual(0.5, waited)

    def test_at_or_below_the_ceiling_it_runs_without_waiting(self):
        self.assertEqual(([], None, 0), self.acquire([25], 10))

    def test_over_the_ceiling_until_the_wait_runs_out_it_refuses_naming_the_load(self):
        lines, error, sleeps = self.acquire([40] * 30, 1)
        self.assertEqual("heavy-lock: refused after waiting 1 s: the 1-minute load 40.00 is over the ceiling 25",
                         error)
        self.assertEqual(4, sleeps)


if __name__ == "__main__":
    unittest.main()
