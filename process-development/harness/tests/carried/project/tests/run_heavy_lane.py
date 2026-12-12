"""Tests for ../heavy-lane.sh (moved from .claude/scripts/tests by #1833; a thin wrapper stays at the old path until
#1774). Each test runs heavy_lane.main, from the heavy_lane.py beside the script under test,
in its own process (python3 -I -B -c DRIVER), with LOCK_DIR set to a folder in a fresh temporary folder, so no test
takes or reads the machine's real slots. The commands held are HOLD processes, each of which writes its process ID to
its ready file and then runs until its release file appears (or HOLD_LIMIT seconds pass); every test ends by
releasing each HOLD it started and waiting for it to exit, so none is left running. Sessions are synthetic: a holder
runs with CLAUDE_CODE_SESSION_ID=session-<n>, or none, and no other session variable. Each TestCase class covers one
rule of heavy_lane.py, named in its docstring. LimitTests runs heavy_lane.py's own SLOTS; every other class sets SLOTS
to RULE_SLOTS (3) first, so its rule is shown with three holders whatever the limit.

Usage: python3 -I -B run_heavy_lane.py [path/to/heavy-lane.sh]   (default: ../heavy-lane.sh, the moved script)
"""
import ast
import contextlib
import fcntl
import importlib.util
import json
import os
import pwd
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

here = os.path.dirname(os.path.abspath(__file__))
sys.dont_write_bytecode = True  # no __pycache__ in the tree, as heavy-lane.sh's -B
ROOT = os.path.realpath(os.path.join(here, "..", "..", ".."))
script = os.path.join(ROOT, ".process", "scripts", "heavy-lane.sh")
USAGE = "usage: heavy-lane.sh [--wait <seconds>] [--load] [--pool <name>] [--port-offset <n>] <command> [<argument>...]"
# run_write_protection.py's synthetic settings (complete, complete_text, without) and its literal refusal text.
spec = importlib.util.spec_from_file_location("run_write_protection",
                                              os.path.join(ROOT, ".claude", "scripts", "tests", "run_write_protection.py"))
run_write_protection = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run_write_protection)
SESSION_VARIABLES = ("HC_TERMINAL_ID", "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID")
# Runs heavy_lane.main from the module at argv[1], with LOCK_DIR set to argv[2], on the arguments after them.
DRIVER = ("import importlib.util, sys\n"
          "spec = importlib.util.spec_from_file_location('heavy_lane', sys.argv[1])\n"
          "module = importlib.util.module_from_spec(spec)\n"
          "spec.loader.exec_module(module)\n"
          "module.LOCK_DIR = sys.argv[2]\n"
          "module.protection_refusal = lambda: None\n")  # the settings of this tree aren't what these tests are about
RUN_MAIN = "sys.exit(module.main(sys.argv[3:]))\n"
# DRIVER for the tests of the other rules, whose held commands are HOLD processes: every command counts as heavy.
ANY_COMMAND = "module.heavy = lambda command: True\n"
# A fake pnpm or dotnet, written to bin/ in the temporary folder: writes its name and each argument, one per line, to
# the file FAKE_RAN names, the MSBUILDDISABLENODEREUSE it was given ("unset" when none) to FAKE_RAN.env, and the
# UseSharedCompilation, UseRazorBuildServer and DOTNET_CLI_USE_MSBUILD_SERVER it was given, in that order, each
# "unset" when none, to FAKE_RAN.servers, and appends its name and arguments, as one line, to FAKE_RAN.calls, so every
# run is recorded and not only the last (#1906), then exits 0.
FAKE_TOOL = ("#!/bin/sh\nprintf '%s\\n' \"$(basename \"$0\")\" \"$@\" > \"$FAKE_RAN\"\n"
             "printf '%s %s\\n' \"$(basename \"$0\")\" \"$*\" >> \"$FAKE_RAN.calls\"\n"
             "printf '%s' \"${MSBUILDDISABLENODEREUSE-unset}\" > \"$FAKE_RAN.env\"\n"
             "printf '%s %s %s' \"${UseSharedCompilation-unset}\" \"${UseRazorBuildServer-unset}\" "
             "\"${DOTNET_CLI_USE_MSBUILD_SERVER-unset}\" > \"$FAKE_RAN.servers\"\n"
             "printf '%s %s' \"${MULTIPLI_HEAVY_LANE_POOL-unset}\" \"${MULTIPLI_SQL_POOL-unset}\" > \"$FAKE_RAN.pool\"\n"
             "printf '%s' \"${MULTIPLI_LOCAL_PORT_OFFSET-unset}\" > \"$FAKE_RAN.offset\"\n"
             "printf '%s %s' \"${E2E_PORT-unset}\" \"${E2E_DEV_PORT-unset}\" > \"$FAKE_RAN.ports\"\n")
# The build-server switches heavy-lane sets for every heavy command (#1906), as a caller might set them the other way.
BUILD_SERVERS_ON = {"UseSharedCompilation": "true", "UseRazorBuildServer": "true", "DOTNET_CLI_USE_MSBUILD_SERVER": "1"}
# The values heavy-lane sets them to, each build server off.
BUILD_SERVERS_OFF = {"UseSharedCompilation": "false", "UseRazorBuildServer": "false",
                     "DOTNET_CLI_USE_MSBUILD_SERVER": "0"}
# The stream forms heavy-lane lists, in project.json's heavyRuns.commands order (one per stream, then task and all).
# That every stream has its form is run_stream_commands.py's check; this only spells the wrapper's refusal text.
with open(os.path.join(ROOT, ".process", "project.json"), encoding="utf-8") as _project:
    STREAM_FORMS = ", ".join(" ".join(command) for command in json.load(_project)["heavyRuns"]["commands"]
                             if command[:2] == ["bash", ".process/project/test-stream.sh"])
REFUSED = ("heavy-lane: refused %s: not an allowed heavy command; allowed: " + STREAM_FORMS.replace("%", "%%") + ", "
           "dotnet test [-m:1] <relative path>.sln|"
           ".csproj [--filter <expression>] [--logger trx] [--results-directory <relative path>], pnpm test, pnpm "
           "test:e2e, pnpm test:schema")
# DRIVER as another user would run it: os.getuid gives a uid one past this one's once the module is loaded.
OTHER_USER = "import os\nreal = os.getuid()\nmodule.os.getuid = lambda: real + 1\n"
# DRIVER patch: every open file but a folder reads as another user's (fstat's st_uid one past the real one).
OTHER_FILES = ("import os, stat\nreal_fstat = os.fstat\n"
               "def fstat(descriptor):\n"
               "    found = real_fstat(descriptor)\n"
               "    if stat.S_ISDIR(found.st_mode):\n"
               "        return found\n"
               "    return os.stat_result(found[:4] + (found.st_uid + 1,) + found[5:])\n"
               "module.os.fstat = fstat\n")
# DRIVER patch, % an expression of the real uid `real`: LOCK_DIR's parent reads as owned by that uid (lstat's st_uid).
PARENT_OWNER = ("import os\nreal, real_lstat = os.getuid(), os.lstat\nparent = os.path.dirname(module.LOCK_DIR)\n"
                "def lstat(path, *args, **kwargs):\n"
                "    found = real_lstat(path, *args, **kwargs)\n"
                "    if path != parent:\n"
                "        return found\n"
                "    return os.stat_result(found[:4] + (%s,) + found[5:])\n"
                "module.os.lstat = lstat\n")
# DRIVER patch: no uid has an account name (pwd.getpwuid raises KeyError, as for a user with no passwd entry).
NO_ACCOUNT = "import pwd\ndef missing(uid):\n    raise KeyError(uid)\npwd.getpwuid = missing\n"
HOLD_LIMIT = 30  # seconds a HOLD process runs at most
# DRIVER patch for stop, % (each group's owner, the caller's owner): run_owner gives a group's owner (the caller's for a
# group the dict doesn't name: a run heavy-lane itself started for the caller), kernel_owner the caller's.
OWNERS = ("owners, caller = %r, %r\n"
          "module.run_owner = lambda group, home=None: owners.get(group, caller)\n"
          "module.kernel_owner = lambda pid, home=None: caller\n")


def owner_text(uid):
    """How heavy-lane names the owner `uid` of a folder: "<name> (uid <n>)", or "uid <n>" when it has no account name."""
    try:
        return "%s (uid %d)" % (pwd.getpwuid(uid).pw_name, uid)
    except KeyError:
        return "uid %d" % uid
# A held command, written to hold.py in the temporary folder so its command line is one line: writes its process ID
# to argv[1], then exits 0 once argv[2] exists, or after HOLD_LIMIT seconds.
HOLD = ("import os, sys, time\n"
        "with open(sys.argv[1], 'w') as f:\n"
        "    f.write(str(os.getpid()))\n"
        "end = time.monotonic() + %d\n"
        "while not os.path.exists(sys.argv[2]) and time.monotonic() < end:\n"
        "    time.sleep(0.02)\n" % HOLD_LIMIT)
WAIT_LIMIT = 10  # seconds a test waits for a file to appear or a process to end
RULE_SLOTS = 3  # the SLOTS every class but LimitTests sets, so its holders fill every slot
LIMIT = 2  # two development slots; the third machine slot is reserved for QA
STOP_USAGE = "usage: heavy-lane.sh stop [--kill] <group>; waits up to 10 s for the run to end after each signal"
SLOT_FD = 9  # the descriptor a GROUP process holds its slot file on, as a run holds the one heavy-lane passes it
# A detached workload group for the stop tests (#2484), written to group.py in the temporary folder and started with
# start_new_session, so it leads its own group. argv: ready, release, marker, slot, flags, session. On SIGTERM it writes
# the marker file and exits, or keeps running when flags hold "ignore"; with "termrelease" each process that gets it
# also closes SLOT_FD, releasing the slot it holds; with "termleave=<group>" the leader also moves
# into that other group of its session when SIGTERM comes. When slot isn't "-", it takes that slot file's flock on
# descriptor SLOT_FD (waiting for it when flags hold "queue") and writes a record as run_group's are: session, its own
# process ID as the holder, a command and its group. "outside": it first forks a child in its own session, outside the
# group, that keeps the slot descriptor; "member": it forks a member of its group that keeps it, and the leader then
# exits, unless a "leave=<group>" flag moves the leader into that other group of its session at once, or a
# "termleave=" flag is given, where it keeps running. Each
# child writes its ID to <ready>.<kind>; the leader writes its own to ready last. Each runs until release exists or
# HOLD_LIMIT seconds pass.
GROUP = ("import fcntl, json, os, signal, sys, time\n"
         "ready, release, marker, slot, flags, session = sys.argv[1:7]\n"
         "flags = flags.split(',')\n"
         "leader = os.getpid()\n"
         "def term(number, frame):\n"
         "    open(marker, 'w').close()\n"
         "    for flag in flags:\n"
         "        if flag.startswith('termleave=') and os.getpid() == leader:\n"
         "            os.setpgid(0, int(flag[len('termleave='):]))\n"
         "    if 'termrelease' in flags:\n"
         "        try:\n"
         "            os.close(%d)\n"
         "        except OSError:\n"
         "            pass\n"
         "    if 'ignore' not in flags:\n"
         "        os._exit(0)\n"
         "signal.signal(signal.SIGTERM, term)\n"
         "def wait():\n"
         "    end = time.monotonic() + %d\n"
         "    while not os.path.exists(release) and time.monotonic() < end:\n"
         "        time.sleep(0.02)\n"
         "def note(path, pid):\n"
         "    with open(path + '.tmp', 'w') as f:\n"
         "        f.write(str(pid))\n"
         "    os.rename(path + '.tmp', path)\n"
         "if slot != '-':\n"
         "    opened = os.open(slot, os.O_RDWR | os.O_CREAT, 0o600)\n"
         "    os.dup2(opened, %d)\n"
         "    os.close(opened)\n"
         "    while True:\n"
         "        try:\n"
         "            fcntl.flock(%d, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
         "            break\n"
         "        except BlockingIOError:\n"
         "            if 'queue' not in flags:\n"
         "                raise\n"
         "            time.sleep(0.005)\n"
         "    os.ftruncate(%d, 0)\n"
         "    os.pwrite(%d, json.dumps({'session': session, 'pid': os.getpid(), 'command': ['group'],\n"
         "                              'group': os.getpgrp()}).encode(), 0)\n"
         "for kind in ('outside', 'member'):\n"
         "    if kind in flags:\n"
         "        child = os.fork()\n"
         "        if child == 0:\n"
         "            if kind == 'outside':\n"
         "                os.setsid()\n"
         "            note(ready + '.' + kind, os.getpid())\n"
         "            wait()\n"
         "            os._exit(0)\n"
         "        while not os.path.exists(ready + '.' + kind):\n"
         "            time.sleep(0.02)\n"
         "for flag in flags:\n"
         "    if flag.startswith('leave='):\n"
         "        os.setpgid(0, int(flag[len('leave='):]))\n"
         "note(ready, os.getpid())\n"
         "if 'member' in flags and not any(flag.startswith(('leave=', 'termleave=')) for flag in flags):\n"
         "    os._exit(0)\n"
         "wait()\n" % ((SLOT_FD, HOLD_LIMIT) + (SLOT_FD,) * 4))
DAY = 24 * 3600  # seconds in a day: a ledger entry is never expired, however old (#2484)
RUNS = "runs"  # the run ledger's folder, beside the slot files in the lock folder (#2484)
# What the fake pnpm's `ls` of the lock folder prints while it runs: the ledger's folder, then the slot it holds.
HELD = ["held " + RUNS, "slot-1"]


def wait_for(condition, limit=WAIT_LIMIT):
    """Whether condition() became true within `limit` seconds."""
    end = time.monotonic() + limit
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.02)
    return condition()


def gone(pid):
    """Whether no process has the ID `pid`."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


def default_interrupt():
    """In each heavy-lane child, between fork and exec: SIGINT back to its default, so a runner started with SIGINT
    ignored (a background job of a non-interactive shell) still tests heavy-lane's interrupt handling."""
    signal.signal(signal.SIGINT, signal.SIG_DFL)


def file_text(path):
    """The text of the ordinary file `path`, else None (a FIFO, say, which a read would block on)."""
    if not os.path.isfile(path):
        return None
    with open(path) as f:
        return f.read()


def project_variables(project):
    """The environment variable names project.json holds (the keys of codex.environment, and sqlPools.variable)."""
    if not isinstance(project, dict):
        return []
    codex, pools = project.get("codex"), project.get("sqlPools")
    environment = codex.get("environment") if isinstance(codex, dict) else None
    variable = pools.get("variable") if isinstance(pools, dict) else None
    names = set(environment) if isinstance(environment, dict) else set()
    if isinstance(variable, str) and variable:
        names.add(variable)
    return sorted(names)


class LaneCase(unittest.TestCase):
    slots = RULE_SLOTS  # the SLOTS each run sets before its patch; None keeps heavy_lane.py's own

    def run_wrapper(self, *args):
        environment = dict(os.environ, TEST_SLOT_DIR=os.path.join(self.tmp, "test-slots"), TEST_SLOT_LOAD="0")
        return subprocess.run([script, *args], capture_output=True, text=True, timeout=WAIT_LIMIT, env=environment)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = temporary.name
        self.lock_dir = os.path.join(self.tmp, "lanes")  # missing until a run makes it
        self.module = os.path.join(os.path.dirname(os.path.abspath(script)), "heavy_lane.py")
        self.hold_file = os.path.join(self.tmp, "hold.py")
        with open(self.hold_file, "w") as f:
            f.write(HOLD)
        # DOTNET for every run, a fake with no link in its path (a heavy command needs a usable one, #1444): no test
        # depends on the machine's own dotnet, and none runs it.
        self.pinned = os.path.join(os.path.realpath(self.tmp), "pin", "dotnet")
        os.makedirs(os.path.dirname(self.pinned))
        with open(self.pinned, "w") as f:
            f.write(FAKE_TOOL)
        os.chmod(self.pinned, 0o700)
        self.processes = []
        self.names = []
        self.addCleanup(self.stop_all)

    def stop_all(self):
        """Kills each heavy_lane process still running, then releases each HOLD that ran and waits for it to exit."""
        for process in self.processes:
            if process.poll() is None:
                process.kill()
            process.wait()
            for stream in (process.stdout, process.stderr):
                stream.close()
        for name in self.names:
            open(self.marker(name, "release"), "w").close()
            if self.ran(name):
                with open(self.marker(name, "ready")) as f:
                    pid = int(f.read())
                self.assertTrue(wait_for(lambda: gone(pid)), "%s's command %d is still running" % (name, pid))

    def pid(self, path):
        """The process ID written to the file `path`."""
        with open(path) as f:
            return int(f.read())

    def marker(self, name, kind):
        return os.path.join(self.tmp, "%s.%s" % (name, kind))

    def hold_command(self, name, *extra):
        return [sys.executable, "-I", self.hold_file, self.marker(name, "ready"), self.marker(name, "release")] + list(
            extra)

    def start(self, args, session=None, patch=ANY_COMMAND):
        """heavy_lane.main on `args` in a new process, run in the temporary folder, with no session variable but
        CLAUDE_CODE_SESSION_ID set to `session` when it is a string, or each variable of `session` when it is a
        dict, after SLOTS is set to the class's `slots` (unless None) and the code `patch` (by default ANY_COMMAND)
        runs on the loaded module; stdout and stderr piped."""
        env = {key: value for key, value in os.environ.items()
               if key not in SESSION_VARIABLES + ("MSBUILDDISABLENODEREUSE",  # unset, so a test sees who set it
                                                  "MULTIPLI_HEAVY_LANE_POOL",
                                                  "CI") + tuple(BUILD_SERVERS_ON)}  # CI admits split parts (#2105)
        if isinstance(session, dict):
            env.update(session)
        elif session:
            env["CLAUDE_CODE_SESSION_ID"] = session
        limit = "" if self.slots is None else "module.SLOTS = %d\n" % self.slots
        limit += "module.DOTNET = %r\n" % self.pinned
        process = subprocess.Popen([sys.executable, "-I", "-B", "-c", DRIVER + limit + patch + RUN_MAIN, self.module,
                                    self.lock_dir] + args,
                                   cwd=self.tmp, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                   preexec_fn=default_interrupt)
        self.processes.append(process)
        return process

    def hold(self, name, session=None, wait=0, extra=()):
        """A heavy_lane process holding HOLD `name` (with the `extra` arguments), started with --wait `wait`."""
        self.names.append(name)
        return self.start(["--wait", str(wait)] + self.hold_command(name, *extra), session)

    def holding(self, name, session=None, extra=()):
        """A heavy_lane process (--wait 0) whose HOLD `name` is running."""
        process = self.hold(name, session, extra=extra)
        self.assertTrue(wait_for(lambda: self.ran(name)), "%s never ran: %r" % (name, process.poll()))
        return process

    def release(self, name, process):
        open(self.marker(name, "release"), "w").close()
        process.wait(WAIT_LIMIT)
        self.assertEqual(0, process.returncode)

    def finish(self, process):
        """(exit code, stdout, stderr) of a process that ends within WAIT_LIMIT seconds."""
        out, err = process.communicate(timeout=WAIT_LIMIT)
        return process.returncode, out, err

    def ran(self, name):
        return os.path.exists(self.marker(name, "ready")) and os.path.getsize(self.marker(name, "ready")) > 0

    def holder_text(self, slot, session, process, name):
        """A holder's text, ending with its command's process group: HOLD `name`'s own process ID, as it leads it."""
        return "%s CLAUDE_CODE_SESSION_ID=%s pid %d running %s, process group %d" % (
            slot, session, process.pid, shlex.join(self.hold_command(name)), self.pid(self.marker(name, "ready")))

    def every_holder(self, holders):
        return "; ".join(self.holder_text("slot-%d" % n, "session-%d" % n, holders[n - 1], "h%d" % n)
                         for n in (1, 2, 3))

    def three_holders(self):
        return [self.holding("h%d" % n, "session-%d" % n) for n in (1, 2, 3)]

    def run_with_fakes(self, command, caller=None):
        """(exit code, stdout, stderr, the fake's lines or None when no fake ran) of heavy_lane.main on `command`, not
        patched, with a fake pnpm and dotnet first on PATH (and the fake dotnet at DOTNET, the pinned path, as every
        run has: the machine's own dotnet never runs) and each variable of the dict `caller` set."""
        tools = os.path.join(self.tmp, "bin")
        os.makedirs(tools, exist_ok=True)
        for name in ("pnpm", "dotnet"):
            path = os.path.join(tools, name)
            with open(path, "w") as f:
                f.write(FAKE_TOOL)
            os.chmod(path, 0o700)
        ran = os.path.join(self.tmp, "fake.ran")
        for path in (ran, ran + ".env", ran + ".servers", ran + ".calls", ran + ".pool", ran + ".offset", ran + ".ports"):
            if os.path.exists(path):
                os.unlink(path)
        environment = dict(caller or {}, PATH=tools + os.pathsep + "/usr/bin:/bin", FAKE_RAN=ran)
        code, out, err = self.finish(self.start(command, environment, patch=""))
        if not os.path.exists(ran):
            return code, out, err, None
        with open(ran) as f:
            return code, out, err, f.read().splitlines()

    def assert_refused(self, rows):
        """Each row of `rows`, run by run_with_fakes, exits 2 with REFUSED naming it, running nothing."""
        for command in rows:
            with self.subTest(command=command):
                shown = shlex.join(command)
                code, out, err, ran = self.run_with_fakes(command)
                self.assertEqual((2, "", [REFUSED % (shown if shown.isprintable() else repr(shown))], None),
                                 (code, out, err.splitlines(), ran))

    def fake_saw(self):
        """The MSBUILDDISABLENODEREUSE the last fake ran with, or "unset"."""
        with open(os.path.join(self.tmp, "fake.ran.env")) as f:
            return f.read()


class AdmitTests(LaneCase):
    """acquire: up to SLOTS (here RULE_SLOTS) holders hold slots at once, each its own slot, the first free one."""

    def test_three_holders_run_their_commands_at_once(self):
        holders = self.three_holders()
        for process in holders:
            self.assertIsNone(process.poll())  # all three still hold their slots
        self.assertEqual([RUNS, "slot-1", "slot-2", "slot-3"], sorted(os.listdir(self.lock_dir)))
        for n, process in enumerate(holders, 1):
            self.release("h%d" % n, process)

    def test_a_freed_slot_is_the_one_the_next_holder_takes(self):
        holders = self.three_holders()
        self.release("h2", holders[1])
        fourth = self.holding("h4", "session-4")
        code, _, err = self.finish(self.hold("h5"))
        self.assertEqual(3, code)
        self.assertIn(self.holder_text("slot-2", "session-4", fourth, "h4"), err)


class LimitTests(LaneCase):
    """SLOTS, as heavy_lane.py sets it: LIMIT holders in a pool run at once, and the next one waits for a slot."""
    slots = None  # heavy_lane.py's own SLOTS

    def every_slot_held(self):
        """LIMIT holders, each with --wait 0 and so admitted at once or refused."""
        return [self.holding("h%d" % n, "session-%d" % n) for n in range(1, LIMIT + 1)]

    def test_the_third_holder_runs_without_waiting(self):
        holders = self.every_slot_held()
        self.assertEqual([RUNS] + ["slot-%d" % n for n in range(1, LIMIT + 1)], sorted(os.listdir(self.lock_dir)))
        for n, process in enumerate(holders, 1):
            self.release("h%d" % n, process)

    def test_the_fourth_holder_waits_until_a_slot_frees(self):
        holders = self.every_slot_held()
        fourth = self.hold("h4", "session-4", wait=WAIT_LIMIT)
        waiting = fourth.stderr.readline()
        self.assertTrue(waiting.startswith("heavy-lane: all %d slots are held; waiting up to " % LIMIT), waiting)
        self.assertFalse(self.ran("h4"))
        self.release("h1", holders[0])
        self.assertTrue(wait_for(lambda: self.ran("h4")))
        self.release("h4", fourth)


class WaitTests(LaneCase):
    """acquire: with every slot held, a 4th waits up to --wait seconds, naming the holders once, and takes the
    first slot that frees."""

    def test_a_fourth_waits_then_runs_when_a_slot_frees(self):
        holders = self.three_holders()
        fourth = self.hold("h4", "session-4", wait=WAIT_LIMIT)
        time.sleep(0.5)
        self.assertFalse(self.ran("h4"))
        self.assertIsNone(fourth.poll())
        self.release("h1", holders[0])
        self.assertTrue(wait_for(lambda: self.ran("h4")))
        self.release("h4", fourth)
        self.assertEqual(["heavy-lane: all 3 slots are held; waiting up to %d s: %s"
                          % (WAIT_LIMIT, self.every_holder(holders))], fourth.stderr.read().splitlines())

    def test_two_waiters_racing_for_one_slot_get_one_each_in_turn(self):
        holders = self.three_holders()
        waiters = {name: self.hold(name, wait=WAIT_LIMIT) for name in ("w1", "w2")}
        time.sleep(0.5)
        self.release("h3", holders[2])
        self.assertTrue(wait_for(lambda: self.ran("w1") or self.ran("w2")))
        time.sleep(0.5)
        self.assertEqual(1, [self.ran("w1"), self.ran("w2")].count(True))
        second = "w2" if self.ran("w1") else "w1"
        self.release("h2", holders[1])
        self.assertTrue(wait_for(lambda: self.ran(second)))
        for name, process in waiters.items():
            self.release(name, process)

    def test_a_wait_that_runs_out_refuses_after_the_bound(self):
        self.three_holders()
        start = time.monotonic()
        code, _, err = self.finish(self.hold("h4", "session-4", wait=1))
        self.assertGreaterEqual(time.monotonic() - start, 1)
        self.assertEqual(3, code)
        self.assertFalse(self.ran("h4"))
        self.assertTrue(err.splitlines()[-1].startswith("heavy-lane: all 3 slots are still held after 1 s: "), err)


class WaitBoundTests(LaneCase):
    """acquire, in this process with a fake clock: it tries again only while the clock reads before the start plus
    `wait`, and refuses at the first reading at or past it."""

    def test_the_refusal_comes_at_the_first_clock_reading_at_the_bound(self):
        spec = importlib.util.spec_from_file_location("heavy_lane_under_test", self.module)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.POOL = None  # the shared pool, whatever MULTIPLI_HEAVY_LANE_POOL this runner was given
        module.LOCK_DIR = self.lock_dir
        module.SLOTS = self.slots
        os.mkdir(self.lock_dir, 0o700)
        for n in (1, 2, 3):  # this process holds every slot, each on its own open file
            slot = open(os.path.join(self.lock_dir, "slot-%d" % n), "a+")
            self.addCleanup(slot.close)
            fcntl.flock(slot, fcntl.LOCK_EX | fcntl.LOCK_NB)
        readings, sleeps = iter([100.0, 100.5, 101.0]), []
        clock = types.SimpleNamespace(monotonic=lambda: next(readings, 1e9), sleep=sleeps.append)
        with self.assertRaises(module.Refused):
            module.acquire(["true"], 1, [].append, time=clock)
        self.assertEqual(1, len(sleeps))  # one retry, at 100.5; the reading of 101.0 ends the wait
        self.assertEqual(1e9, next(readings, 1e9))  # every reading was taken: start, 100.5, 101.0


class SwappedFolderTests(LaneCase):
    """acquire, in this process with a fake clock: it keeps the lock folder it checked open for the whole wait and
    opens each slot in it, so a folder swapped in under LOCK_DIR's name while it waits gets no write."""

    def test_a_folder_swapped_in_during_the_wait_gets_no_write(self):
        spec = importlib.util.spec_from_file_location("heavy_lane_under_test", self.module)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.POOL = None  # the shared pool, whatever MULTIPLI_HEAVY_LANE_POOL this runner was given
        module.LOCK_DIR = self.lock_dir
        module.SLOTS = self.slots
        os.mkdir(self.lock_dir, 0o700)
        canary = os.path.join(self.tmp, "canary")
        with open(canary, "w") as f:
            f.write("CANARY\n")
        held = []
        for n in (1, 2, 3):  # this process holds every slot, each on its own open file
            slot = open(os.path.join(self.lock_dir, "slot-%d" % n), "a+")
            held.append(slot)
            fcntl.flock(slot, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.addCleanup(lambda: [slot.close() for slot in held])

        def swap(seconds):  # the first retry's sleep: the holders end, and another folder takes LOCK_DIR's name
            for slot in held:
                slot.close()
            os.rename(self.lock_dir, self.lock_dir + ".old")
            os.mkdir(self.lock_dir, 0o700)
            os.link(canary, os.path.join(self.lock_dir, "slot-1"))

        clock = types.SimpleNamespace(monotonic=iter([100.0, 100.5]).__next__, sleep=swap)
        taken = module.acquire(["true"], 10, [].append, time=clock)
        taken.close()
        with open(canary) as f:
            self.assertEqual("CANARY\n", f.read())


class RefuseTests(LaneCase):
    """acquire: when the wait runs out, it exits 3 without running the command, naming each holder's slot, session,
    process ID and command on one line."""

    def test_a_fourth_with_no_wait_is_refused_with_every_holder_named(self):
        holders = self.three_holders()
        code, out, err = self.finish(self.hold("h4", "session-4"))
        self.assertEqual((3, ""), (code, out))
        self.assertFalse(self.ran("h4"))
        self.assertEqual(["heavy-lane: all 3 slots are still held after 0 s: %s" % self.every_holder(holders)],
                         err.splitlines())


class SessionTests(LaneCase):
    """session: a holder's session is the first of HC_TERMINAL_ID, CLAUDE_CODE_SESSION_ID and CODEX_THREAD_ID set,
    as NAME=value, else "no session variable"."""

    def test_the_first_session_variable_set_names_the_holder(self):
        rows = (({"HC_TERMINAL_ID": "t1", "CLAUDE_CODE_SESSION_ID": "c", "CODEX_THREAD_ID": "x"}, "HC_TERMINAL_ID=t1"),
                ({"HC_TERMINAL_ID": "", "CLAUDE_CODE_SESSION_ID": "c", "CODEX_THREAD_ID": "x"},
                 "CLAUDE_CODE_SESSION_ID=c"),
                ({"CODEX_THREAD_ID": "x"}, "CODEX_THREAD_ID=x"),
                ({}, "no session variable"))
        for n, (variables, named) in enumerate(rows, 1):
            with self.subTest(named=named):
                holder = self.holding("v%d" % n, variables)
                self.holding("v%da" % n, "a")
                self.holding("v%db" % n, "b")
                _, _, err = self.finish(self.hold("v%dc" % n))
                self.assertIn(": slot-1 %s pid %d running %s, process group %d; " % (
                    named, holder.pid, shlex.join(self.hold_command("v%d" % n)),
                    self.pid(self.marker("v%d" % n, "ready"))), err)
                for process in self.processes:
                    if process.poll() is None:
                        process.kill()
                        process.wait()
                for name in ("v%d" % n, "v%da" % n, "v%db" % n):  # each command holds its slot too (F2a)
                    command = self.pid(self.marker(name, "ready"))
                    open(self.marker(name, "release"), "w").close()
                    self.assertTrue(wait_for(lambda: gone(command)))


class DescribeTests(LaneCase):
    """describe: a holder's record shows on one line; one that isn't a record is named as unreadable."""

    def test_a_record_with_a_line_break_is_shown_in_repr_form(self):
        holders = self.three_holders()
        self.release("h2", holders[1])
        fourth = self.holding("h4", "session-4", extra=("a\nb",))
        code, _, err = self.finish(self.hold("h5"))
        self.assertEqual(3, code)
        self.assertEqual(1, len(err.splitlines()), err)
        self.assertIn("; slot-2 %r; " % ("CLAUDE_CODE_SESSION_ID=session-4 pid %d running %s, process group %d"
                                          % (fourth.pid, shlex.join(self.hold_command("h4", "a\nb")),
                                             self.pid(self.marker("h4", "ready")))), err)

    def test_an_unreadable_holder_record_is_named_as_such(self):
        holders = self.three_holders()
        with open(os.path.join(self.lock_dir, "slot-2"), "w") as f:
            f.write("not json")
        _, _, err = self.finish(self.hold("h4"))
        self.assertIn("; slot-2 an unreadable holder record; ", err)
        self.assertIn(self.holder_text("slot-3", "session-3", holders[2], "h3"), err)


class ReleaseTests(LaneCase):
    """the kernel and main: a slot is free once its holder's process has ended, however it ended; an interrupt or
    terminate ends the command too."""

    def test_a_holder_killed_with_sigkill_frees_its_slot_once_its_command_ends(self):
        holders = self.three_holders()
        holders[1].send_signal(signal.SIGKILL)
        holders[1].wait(WAIT_LIMIT)
        command = self.pid(self.marker("h2", "ready"))
        open(self.marker("h2", "release"), "w").close()  # its command inherits the slot (F2a), so it ends first
        self.assertTrue(wait_for(lambda: gone(command)))
        fourth = self.holding("h4", "session-4")
        code, _, err = self.finish(self.hold("h5"))
        self.assertEqual(3, code)
        self.assertIn(self.holder_text("slot-2", "session-4", fourth, "h4"), err)

    def test_an_interrupt_or_terminate_while_holding_ends_the_command_and_frees_the_slot(self):
        # The ready command signals its holder itself: controller scheduling cannot let HOLD_LIMIT expire first.
        signal_file = os.path.join(self.tmp, "signal.py")
        with open(signal_file, "w") as f:
            f.write("import os,signal,sys,time\n"
                    "with open(sys.argv[1], 'w') as f: f.write(str(os.getpid()))\n"
                    "os.kill(os.getppid(), int(sys.argv[3]))\n"
                    "time.sleep(%d)\n" % HOLD_LIMIT)
        for number in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(signal=number):
                with mock.patch.object(self, "hold_file", signal_file):
                    holder = self.holding("s%d" % number, extra=(str(int(number)),))
                with open(self.marker("s%d" % number, "ready")) as f:
                    command = int(f.read())
                holder.wait(WAIT_LIMIT)
                self.assertEqual(128 + number, holder.returncode)
                self.assertTrue(wait_for(lambda: gone(command)))
                holders = self.three_holders()  # its slot is free again
                for n, process in enumerate(holders, 1):
                    self.release("h%d" % n, process)
                    os.unlink(self.marker("h%d" % n, "release"))
                    os.unlink(self.marker("h%d" % n, "ready"))

    def test_an_interrupt_while_waiting_takes_no_slot(self):
        holders = self.three_holders()
        waiter = self.hold("h4", wait=WAIT_LIMIT)
        self.assertTrue(waiter.stderr.readline().startswith("heavy-lane: all 3 slots are held; waiting up to "))
        waiter.send_signal(signal.SIGINT)
        waiter.wait(WAIT_LIMIT)
        self.assertEqual(128 + signal.SIGINT, waiter.returncode)
        self.release("h1", holders[0])
        self.holding("h5")
        self.assertFalse(self.ran("h4"))


class CommandGroupCase(LaneCase):
    def start_group(self, name):
        """(heavy_lane process, the sh's pid file) for a command that is a sh writing its process ID to a file and
        running HOLD `name` in the background, then waiting for it; returns once HOLD runs."""
        self.names.append(name)
        sh_pid = os.path.join(self.tmp, name + ".sh")
        command = ["/bin/sh", "-c", 'echo $$ > "$1"; shift; "$@" & wait', "sh", sh_pid] + self.hold_command(name)
        process = self.start(["--wait", "0"] + command)
        self.assertTrue(wait_for(lambda: self.ran(name) and os.path.getsize(sh_pid)), process.poll())
        return process, sh_pid

    def slot_held(self, number=1):
        """Whether another holder has slot `number`: this process can't flock it."""
        with open(os.path.join(self.lock_dir, "slot-%d" % number), "a+") as slot:
            try:
                fcntl.flock(slot, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            return False


class InheritTests(CommandGroupCase):
    """run: the command inherits the slot descriptors, so a slot stays held, even after heavy-lane is SIGKILLed,
    until every process holding them has exited (QA F2a)."""

    def test_after_sigkill_the_slot_stays_held_until_the_command_s_child_exits(self):
        process, sh_pid = self.start_group("g1")
        process.send_signal(signal.SIGKILL)
        process.wait(WAIT_LIMIT)
        os.kill(self.pid(sh_pid), signal.SIGKILL)  # the command itself gone too; only its child, HOLD g1, lives
        self.assertTrue(self.slot_held())
        child = self.pid(self.marker("g1", "ready"))
        open(self.marker("g1", "release"), "w").close()
        self.assertTrue(wait_for(lambda: gone(child)))
        self.assertTrue(wait_for(lambda: not self.slot_held()))


class GroupTests(CommandGroupCase):
    """run: the command runs in its own process group, and SIGTERM or SIGINT to heavy-lane kills that whole group
    before the slot is released, so no child of the command survives (QA F2b)."""

    def test_after_sigterm_or_sigint_no_child_of_the_command_survives(self):
        for number in (signal.SIGTERM, signal.SIGINT):
            with self.subTest(signal=number):
                name = "t%d" % number
                process, sh_pid = self.start_group(name)
                child = self.pid(self.marker(name, "ready"))
                process.send_signal(number)
                process.wait(WAIT_LIMIT)
                survived = not wait_for(lambda: gone(child), 3)
                if survived:
                    os.kill(child, signal.SIGKILL)
                self.assertFalse(survived, "the command's child %d outlived heavy-lane's signal %d" % (child, number))
                self.assertTrue(wait_for(lambda: not self.slot_held()))

    def test_after_sighup_heavy_lane_exits_129_with_no_child_left_and_its_slot_free(self):
        """A closed terminal: SIGHUP is handled as SIGTERM is."""
        process, _ = self.start_group("hup")
        child = self.pid(self.marker("hup", "ready"))
        process.send_signal(signal.SIGHUP)
        process.wait(WAIT_LIMIT)
        survived = not wait_for(lambda: gone(child), 3)
        if survived:
            os.kill(child, signal.SIGKILL)
        self.assertEqual((128 + signal.SIGHUP, False), (process.returncode, survived))
        self.assertTrue(wait_for(lambda: not self.slot_held()))


class CommandTests(LaneCase):
    """main: the command runs in the current folder with this environment, and its exit code is heavy-lane's."""

    def test_the_command_exit_code_and_folder_pass_through(self):
        command = [sys.executable, "-I", "-c", "import os, sys; print(os.getcwd()); sys.exit(7)"]
        code, out, err = self.finish(self.start(command))
        self.assertEqual((7, ""), (code, err))
        self.assertEqual(os.path.realpath(self.tmp), os.path.realpath(out.strip()))

    def test_a_command_that_cannot_be_started_exits_127_and_frees_its_slot(self):
        missing = os.path.join(self.tmp, "missing-tool")
        code, _, err = self.finish(self.start([missing]))
        self.assertEqual(127, code)
        self.assertEqual(["heavy-lane: %s can't be run: No such file or directory" % missing], err.splitlines())
        self.three_holders()


class CommandLineLimitTests(LaneCase):
    """main (#1910): a command line over 262144 bytes is refused with exit 2 and one bounded stderr line naming its size
    and the limit, with at most its first 80 characters and never an environment value; nothing starts and no slot is
    held. Under the limit nothing changes."""

    slots = 1  # one slot, so the run after a refusal can only be admitted to the slot the refusal would have held
    ENTRY = os.path.join(ROOT, ".claude", "scripts", "heavy-lane.sh")  # the real entry QA ran
    MEGABYTE = "A" * 1000000

    def entry(self, command, **values):
        """The real entry on `--wait 0 <command>`, with only PATH (this interpreter's folder first, so the entry's
        python3 is this one), HOME and the test-slot variables in the temporary folder, and the variables `values`;
        stdout and stderr as bytes."""
        environment = dict(values, PATH=os.path.dirname(sys.executable) + os.pathsep + "/usr/bin:/bin", HOME=self.tmp,
                           TEST_SLOT_DIR=os.path.join(self.tmp, "test-slots"), TEST_SLOT_LOAD="0")
        return subprocess.run([self.ENTRY, "--wait", "0", *command], capture_output=True, timeout=WAIT_LIMIT,
                              env=environment)

    @staticmethod
    def size(command):
        return len(os.fsencode(shlex.join(command)))

    def candidate(self, command):
        return ("command line too long: %d bytes, limit 262144 bytes: %s...\n"
                % (self.size(command), shlex.join(command)[:80])).encode()

    def fallback(self, command):
        return ("command line too long: %d bytes, limit 262144 bytes...\n" % self.size(command)).encode()

    def assert_refused_with(self, result, expected):
        """Exit 2, at most 1024 bytes of stderr, then stderr exactly `expected`; messages never quote the output."""
        self.assertEqual(2, result.returncode)
        self.assertTrue(len(result.stderr) <= 1024, "stderr is %d bytes, not <= 1024" % len(result.stderr))
        self.assertEqual(expected, result.stderr)

    def assert_nowhere(self, result, *markers):
        """No marker in stdout, stderr or any file under the temporary folder (the test-slot folder included)."""
        written = []
        for folder, _, files in os.walk(self.tmp):
            for name in files:
                with open(os.path.join(folder, name), "rb") as f:
                    written.append(f.read())
        for marker in markers:
            for place, data in (("stdout", result.stdout), ("stderr", result.stderr), ("a file", b"\0".join(written))):
                self.assertFalse(marker.encode() in data, "%s holds %r" % (place, marker))

    def test_a_1_mb_argument_is_refused_with_at_most_1024_bytes_of_stderr(self):
        command = ["pnpm", "test", self.MEGABYTE]
        result = self.entry(command)
        self.assert_refused_with(result, self.candidate(command))
        self.assertRegex(result.stderr.decode(), r"command line too long: \d+ bytes, limit \d+ bytes")

    def test_a_secret_late_in_the_argument_or_in_the_environment_is_never_written(self):
        command = ["pnpm", "test", self.MEGABYTE + "SYNTHETIC-1910-SECRET-ARG"]
        result = self.entry(command, SYNTHETIC_1910_SECRET="SYNTHETIC-1910-SECRET-ENV")
        self.assertEqual(2, result.returncode)
        self.assert_nowhere(result, "SYNTHETIC-1910-SECRET-ARG", "SYNTHETIC-1910-SECRET-ENV", "A" * 81)

    def test_an_environment_value_inside_the_preview_drops_it(self):
        for value in ("SYNTHETIC-1910-SECRET-ENV", "q7Z!"):
            with self.subTest(value=value):
                command = ["pnpm", "test", "x", value, "y", self.MEGABYTE]
                result = self.entry(command, SYNTHETIC_1910_SHORT=value)
                self.assert_refused_with(result, self.fallback(command))
                self.assert_nowhere(result, value)

    def test_an_environment_value_cut_by_the_bound_drops_the_preview(self):
        # "pnpm test " and 60 B are 70 characters, so the 80-character bound falls after "SYNTHETIC-".
        command = ["pnpm", "test", "B" * 60 + "SYNTHETIC-1910-SECRET-ENV" + self.MEGABYTE]
        result = self.entry(command, SYNTHETIC_1910_SECRET="SYNTHETIC-1910-SECRET-ENV")
        self.assert_refused_with(result, self.fallback(command))
        self.assert_nowhere(result, "SYNT")

    def test_a_newline_inside_the_preview_ends_it(self):
        command = ["pnpm", "test", "x", "a\nSYNTHETIC-1910-AFTER", self.MEGABYTE]
        result = self.entry(command)
        self.assert_refused_with(result, ("command line too long: %d bytes, limit 262144 bytes: pnpm test x 'a...\n"
                                          % self.size(command)).encode())
        self.assertFalse(b"\\" in result.stderr, "stderr holds a backslash escape")
        self.assert_nowhere(result, "SYNTHETIC-1910-AFTER")

    def test_an_environment_value_completed_by_the_ellipsis_drops_the_preview(self):
        command = ["pnpm", "test", "x", self.MEGABYTE]
        result = self.entry(command, SYNTHETIC_1910_DOTS="AAA...")
        self.assert_refused_with(result, self.fallback(command))
        self.assert_nowhere(result, "AAA...")

    def test_an_environment_value_across_the_diagnostic_and_the_preview_drops_it(self):
        command = ["pnpm", "test", self.MEGABYTE]
        result = self.entry(command, SYNTHETIC_1910_BOUNDARY="bytes: pnpm")
        self.assert_refused_with(result, self.fallback(command))
        self.assert_nowhere(result, "bytes: pnpm")

    def test_two_environment_values_never_appear_in_the_line(self):
        command = ["pnpm", "test", self.MEGABYTE]
        result = self.entry(command, SYNTHETIC_1910_BOUNDARY="bytes: pnpm", SYNTHETIC_1910_TAIL="bytes: ...")
        self.assert_refused_with(result, self.fallback(command))
        self.assert_nowhere(result, "bytes: pnpm", "bytes: ...")

    def test_a_second_copy_of_a_value_the_limit_holds_drops_the_preview(self):
        command = ["pnpm", "test", "262144", self.MEGABYTE]
        result = self.entry(command, SYNTHETIC_1910_LIMIT="262144")
        self.assert_refused_with(result, self.fallback(command))

    def test_an_environment_value_of_optional_wording_is_never_written(self):
        command = ["pnpm", "test", self.MEGABYTE]
        result = self.entry(command, SYNTHETIC_1910_PREFIX="heavy-lane: refused")
        self.assert_refused_with(result, self.candidate(command))
        self.assert_nowhere(result, "heavy-lane: refused")

    # Copilot r1: --pool and --port-offset rewrite environment variables; the caller's own values must still be filtered.
    # The sentinel has no digit, so an incidental digit value of the entry's environment (bash's SHLVL=1) can't drop the
    # preview by itself and hide the leak.
    OPTION_SECRET = "SYNTHETIC-SECRET-OPTION-ENV"

    def test_a_pool_option_never_shows_the_callers_pool_value(self):
        command = ["pnpm", "test", self.OPTION_SECRET, self.MEGABYTE]
        result = self.entry(["--pool", "codex"] + command, MULTIPLI_SQL_POOL=self.OPTION_SECRET)
        self.assert_refused_with(result, self.fallback(command))
        self.assert_nowhere(result, self.OPTION_SECRET)

    def test_a_port_offset_option_never_shows_the_callers_offset_value(self):
        command = ["pnpm", "test", self.OPTION_SECRET, self.MEGABYTE]
        result = self.entry(["--port-offset", "50"] + command, MULTIPLI_LOCAL_PORT_OFFSET=self.OPTION_SECRET)
        self.assert_refused_with(result, self.fallback(command))
        self.assert_nowhere(result, self.OPTION_SECRET)

    # Copilot r2: the real entry's test-slot removes TEST_SLOT_PAUSE and replaces TEST_SLOT_HELD before heavy_lane.py
    # runs; the caller's own values must still be filtered. Digit-free values, as OPTION_SECRET.
    def assert_test_slot_value_never_shown(self, name, value, **others):
        command = ["pnpm", "test", value, self.MEGABYTE]
        result = self.entry(command, **{name: value}, **others)
        self.assert_refused_with(result, self.fallback(command))
        self.assert_nowhere(result, value)

    def test_a_callers_test_slot_pause_value_is_never_shown(self):
        self.assert_test_slot_value_never_shown("TEST_SLOT_PAUSE", "SYNTHETICPAUSEVALUE")

    def test_a_callers_test_slot_held_value_is_never_shown(self):
        self.assert_test_slot_value_never_shown("TEST_SLOT_HELD", "SYNTHETICHELDVALUE")

    # Copilot r3: a caller's own TEST_SLOT_CALLER_HELD or TEST_SLOT_CALLER_PAUSE must not be overwritten by the value
    # test-slot keeps there.
    def test_a_callers_own_test_slot_caller_held_value_is_never_shown(self):
        self.assert_test_slot_value_never_shown("TEST_SLOT_CALLER_HELD", "SYNTHETICCALLERSECRET",
                                                TEST_SLOT_HELD="not-a-slot")

    def test_a_callers_own_test_slot_caller_pause_value_is_never_shown(self):
        self.assert_test_slot_value_never_shown("TEST_SLOT_CALLER_PAUSE", "SYNTHETICCALLERSECRET",
                                                TEST_SLOT_PAUSE="not-a-pause")

    def test_100_kb_and_200_kb_arguments_keep_their_refusal_unchanged(self):
        for size in (100000, 200000):
            with self.subTest(size=size):
                command = ["pnpm", "test", "A" * size]
                result = self.entry(command)
                self.assertEqual((2, b""), (result.returncode, result.stdout))
                self.assertTrue(result.stderr == (REFUSED % shlex.join(command) + "\n").encode(),
                                "stderr is not the one REFUSED line naming the command (%d bytes)" % len(result.stderr))

    def test_a_command_under_the_limit_runs(self):
        command = [sys.executable, "-I", "-c", "import sys; print(len(sys.argv[1]))", "A" * 200000]
        self.assertEqual((0, "200000\n", ""), self.finish(self.start(["--wait", "0"] + command)))

    def test_an_oversized_command_is_not_started_and_the_slot_stays_free(self):
        marker = os.path.join(self.tmp, "started")
        command = [sys.executable, "-I", "-c", "open(%r, 'w').close()" % marker, self.MEGABYTE]
        code, out, err = self.finish(self.start(["--wait", "0"] + command))
        self.assertEqual((2, ""), (code, out))
        self.assertTrue(len(err.encode()) <= 1024, "stderr is %d bytes, not <= 1024" % len(err.encode()))
        self.assertRegex(err, r"\Acommand line too long: %d bytes, limit 262144 bytes(: [^\n]{0,80})?\.\.\.\n\Z"
                         % self.size(command))
        self.assertFalse(os.path.exists(marker), "the refused command started")
        self.assertEqual((0, "next\n", ""), self.finish(self.start(["--wait", "0", sys.executable, "-I", "-c",
                                                                    "print('next')"])))


class FolderCase(LaneCase):
    def refused(self, folder, prepare, message, patch=ANY_COMMAND):
        """With LOCK_DIR `folder`, after prepare(), heavy-lane, after the code `patch`, exits 2 with the one line
        `message`, running nothing."""
        self.lock_dir = folder
        prepare()
        open(self.marker("h1", "release"), "w").close()  # a HOLD run by mistake ends at once, so the asserts fail
        self.names.append("h1")
        code, out, err = self.finish(self.start(["--wait", "0"] + self.hold_command("h1"), patch=patch))
        self.assertEqual((2, ""), (code, out))
        self.assertEqual(["heavy-lane: %s" % message], err.splitlines())
        self.assertFalse(self.ran("h1"))


class MakeFolderTests(FolderCase):
    """make_folder: LOCK_DIR and its parent are made when missing, LOCK_DIR mode 0700; one that can't be made exits
    2 with one line naming the path."""

    def test_a_missing_folder_and_parent_are_made_the_folder_private(self):
        self.lock_dir = os.path.join(self.tmp, "parent", "lanes")
        self.holding("h1")
        self.assertEqual(0o700, stat.S_IMODE(os.lstat(self.lock_dir).st_mode))

    def test_a_folder_that_cannot_be_made_is_refused(self):
        file, parent = (os.path.join(self.tmp, name) for name in ("file", "parent"))
        rows = {"a parent that is a file": (os.path.join(file, "lanes"), lambda: open(file, "w").close(),
                                            "%s can't be made: File exists" % file),
                "a mode-000 parent": (os.path.join(parent, "lanes"), lambda: os.mkdir(parent, 0),
                                      "%s can't be made in %s, which belongs to %s (mode 0000): Permission denied"
                                      % (os.path.join(parent, "lanes"), parent, owner_text(os.getuid())))}
        try:
            for row, (folder, prepare, message) in rows.items():
                with self.subTest(row=row):
                    self.refused(folder, prepare, message)
        finally:
            if os.path.isdir(parent):
                os.chmod(parent, 0o700)

    def test_a_parent_this_user_cannot_write_is_refused_naming_it_and_its_owner(self):
        root = os.path.join(self.tmp, "root")
        try:
            self.refused(os.path.join(root, "lanes"), lambda: self.make(root, 0o555),
                         "%s can't be made in %s, which belongs to %s (mode 0555): Permission denied"
                         % (os.path.join(root, "lanes"), root, owner_text(os.getuid())))
        finally:
            if os.path.isdir(root):
                os.chmod(root, 0o700)

    def make(self, folder, mode):
        """Makes `folder` with exactly `mode`, whatever this process's umask."""
        os.mkdir(folder)
        os.chmod(folder, mode)

    def test_a_parent_behind_a_link_to_a_folder_this_user_cannot_write_is_refused_naming_the_folder_it_reaches(self):
        target, link = os.path.join(self.tmp, "target"), os.path.join(self.tmp, "link")
        try:
            self.refused(os.path.join(link, "lanes"), lambda: (self.make(target, 0o555), os.symlink(target, link)),
                         "%s can't be made in %s, which belongs to %s (mode 0555): Permission denied"
                         % (os.path.join(link, "lanes"), link, owner_text(os.getuid())))
        finally:
            if os.path.isdir(target):
                os.chmod(target, 0o700)

    def test_a_parent_two_levels_under_a_folder_this_user_cannot_write_is_refused_naming_the_closest_folder(self):
        root = os.path.join(self.tmp, "root")
        try:
            self.refused(os.path.join(root, "above", "lanes"), lambda: self.make(root, 0o555),
                         "%s can't be made in %s, which belongs to %s (mode 0555): Permission denied"
                         % (os.path.join(root, "above"), root, owner_text(os.getuid())))
        finally:
            if os.path.isdir(root):
                os.chmod(root, 0o700)

    def test_a_parent_two_levels_under_a_folder_this_user_cannot_search_is_refused_naming_that_folder(self):
        root = os.path.join(self.tmp, "root")
        try:
            self.refused(os.path.join(root, "above", "lanes"), lambda: os.mkdir(root, 0o600),
                         "%s can't be made in %s, which belongs to %s (mode 0600): Permission denied"
                         % (os.path.join(root, "above"), root, owner_text(os.getuid())))
        finally:
            if os.path.isdir(root):
                os.chmod(root, 0o700)

    def test_an_owner_with_no_account_name_is_named_by_uid(self):
        root = os.path.join(self.tmp, "root")
        try:
            self.refused(os.path.join(root, "lanes"), lambda: self.make(root, 0o555),
                         "%s can't be made in %s, which belongs to uid %d (mode 0555): Permission denied"
                         % (os.path.join(root, "lanes"), root, os.getuid()), ANY_COMMAND + NO_ACCOUNT)
        finally:
            if os.path.isdir(root):
                os.chmod(root, 0o700)


class CheckFolderTests(FolderCase):
    """check_folder: a LOCK_DIR that is a link, isn't a folder, isn't this user's or is open to other users exits 2
    with one line naming it."""

    def test_a_folder_that_is_not_a_private_folder_of_this_user_is_refused(self):
        target = os.path.join(self.tmp, "target")
        rows = {"a regular file": ("file", lambda f: open(f, "w").close(), "is not a folder"),
                "a link to a folder": ("link", lambda f: (os.mkdir(target, 0o700), os.symlink(target, f)),
                                       "is a link"),
                "a broken link": ("broken", lambda f: os.symlink(os.path.join(self.tmp, "nowhere"), f), "is a link"),
                "open to others": ("open", lambda f: (os.mkdir(f), os.chmod(f, 0o755)),
                                   "is open to other users (mode 0755)"),
                "open to its group": ("group", lambda f: (os.mkdir(f), os.chmod(f, 0o750)),
                                      "is open to other users (mode 0750)")}
        for row, (name, prepare, reason) in rows.items():
            with self.subTest(row=row):
                folder = os.path.join(self.tmp, name)
                self.refused(folder, lambda: prepare(folder), "%s %s" % (folder, reason))

    def test_a_folder_of_another_user_is_refused(self):
        os.mkdir(self.lock_dir, 0o700)
        open(self.marker("h1", "release"), "w").close()  # a HOLD run by mistake ends at once, so the asserts fail
        code, out, err = self.finish(self.start(["--wait", "0"] + self.hold_command("h1"),
                                               patch=ANY_COMMAND + OTHER_USER))
        self.assertEqual((2, ""), (code, out))
        self.assertEqual(["heavy-lane: %s isn't this user's; it belongs to %s" % (self.lock_dir, owner_text(os.getuid()))],
                         err.splitlines())
        self.assertFalse(self.ran("h1"))


class ParentFolderTests(FolderCase):
    """check_parent: LOCK_DIR's parent must be a folder of this user's, or root's with the sticky bit, and open to
    other users only with the sticky bit, else heavy-lane exits 2 with one line naming it, running nothing."""

    def parent(self, name, mode):
        """prepare() for refused: makes the folder `name` in the temporary folder with `mode`."""
        folder = os.path.join(self.tmp, name)
        return lambda: (os.mkdir(folder), os.chmod(folder, mode))

    def test_a_parent_another_could_change_is_refused(self):
        target = os.path.join(self.tmp, "target")
        other, root = PARENT_OWNER % "real + 1", PARENT_OWNER % "0"
        rows = {"another user's": ("other", self.parent("other", 0o700), other,
                                   "isn't this user's or root's with the sticky bit; it belongs to %s"
                                   % owner_text(os.getuid() + 1)),
                "root's without the sticky bit": ("root", self.parent("root", 0o755), root,
                                                  "isn't this user's or root's with the sticky bit; it belongs to %s"
                                                  % owner_text(0)),
                "open to others without the sticky bit": ("open", self.parent("open", 0o777), "",
                                                          "is open to other users without the sticky bit (mode 0777)"),
                "open to its group without the sticky bit": ("group", self.parent("group", 0o770), "",
                                                             "is open to other users without the sticky bit (mode "
                                                             "0770)"),
                "a link to a folder": ("link", lambda: (os.mkdir(target, 0o700),
                                                        os.symlink(target, os.path.join(self.tmp, "link"))), "",
                                       "is a link")}
        for row, (name, prepare, patch, reason) in rows.items():
            with self.subTest(row=row):
                parent = os.path.join(self.tmp, name)
                self.refused(os.path.join(parent, "lanes"), prepare, "%s %s" % (parent, reason), ANY_COMMAND + patch)

    def test_a_sticky_parent_of_this_user_or_root_is_accepted(self):
        rows = {"this user's": ("mine", ""), "root's": ("root", PARENT_OWNER % "0")}
        for row, (name, patch) in rows.items():
            with self.subTest(row=row):
                self.parent(name, 0o1777)()
                self.lock_dir = os.path.join(self.tmp, name, "lanes")
                open(self.marker(name, "release"), "w").close()  # HOLD ends as soon as it runs
                self.names.append(name)
                process = self.start(["--wait", "0"] + self.hold_command(name), patch=ANY_COMMAND + patch)
                self.assertEqual((0, "", ""), self.finish(process))
                self.assertTrue(self.ran(name))


class SlotFileTests(FolderCase):
    """try_slots: a slot file that can't be opened, in a mode-000 folder or as a link (O_NOFOLLOW), exits 2 with one
    line naming it."""

    def test_a_mode_000_folder_is_refused(self):
        closed = os.path.join(self.tmp, "closed")
        try:
            self.refused(closed, lambda: os.mkdir(closed, 0), "%s can't be read: Permission denied; %s belongs to %s "
                                                              "(mode 0000)" % (closed, closed, owner_text(os.getuid())))
        finally:
            if os.path.isdir(closed):
                os.chmod(closed, 0o700)

    def test_a_folder_that_vanishes_is_refused_naming_the_closest_folder_that_exists(self):
        patch = ANY_COMMAND + ("import os\nreal_lstat, real_stat, gone = os.lstat, os.stat, module.LOCK_DIR\n"
                               "def lstat(path, *args, **kwargs):\n"
                               "    if path == gone:\n"
                               "        raise FileNotFoundError(2, 'No such file or directory', path)\n"
                               "    return real_lstat(path, *args, **kwargs)\n"
                               "def stat(path, *args, **kwargs):\n"
                               "    if path == gone:\n"
                               "        raise FileNotFoundError(2, 'No such file or directory', path)\n"
                               "    return real_stat(path, *args, **kwargs)\n"
                               "module.os.lstat, module.os.stat = lstat, stat\n")
        self.refused(self.lock_dir, lambda: None, "%s can't be read: No such file or directory; %s belongs to %s "
                                                  "(mode 0700)" % (self.lock_dir, self.tmp, owner_text(os.getuid())),
                     patch)

    def test_a_slot_file_that_is_a_link_is_refused(self):
        os.mkdir(self.lock_dir, 0o700)
        slot = os.path.join(self.lock_dir, "slot-1")
        os.symlink(os.path.join(self.tmp, "elsewhere"), slot)
        self.refused(self.lock_dir, lambda: None, "%s can't be opened: Too many levels of symbolic links" % slot)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "elsewhere")))

    def test_a_slot_file_that_is_not_this_users_only_ordinary_file_is_refused_unwritten(self):
        canary = os.path.join(self.tmp, "canary")
        rows = {"a second link to a file": ("linked", lambda slot: os.link(canary, slot), ANY_COMMAND,
                                            "has 2 links; a slot file must have one"),
                "a FIFO": ("fifo", os.mkfifo, ANY_COMMAND, "is not an ordinary file"),
                "another user's file": ("owned", lambda slot: open(slot, "w").close(), ANY_COMMAND + OTHER_FILES,
                                        "isn't this user's")}
        for row, (name, prepare, patch, reason) in rows.items():
            with self.subTest(row=row):
                with open(canary, "w") as f:
                    f.write("CANARY\n")
                folder = os.path.join(self.tmp, name)
                slot = os.path.join(folder, "slot-1")
                planted = []

                def plant():
                    os.mkdir(folder, 0o700)
                    prepare(slot)
                    planted.append(file_text(slot))

                self.refused(folder, plant, "%s %s" % (slot, reason), patch)
                with open(canary) as f:
                    self.assertEqual("CANARY\n", f.read())
                self.assertEqual(planted, [file_text(slot)])  # the slot as planted: no record written to it


class HeavyTests(LaneCase):
    """heavy: only the fixed heavy commands run, each as an exact argument list and never through a shell; any other
    command exits 2 with one line naming it, running nothing and touching no slot."""

    def test_each_allowed_heavy_command_runs_as_given(self):
        rows = (["pnpm", "test"], ["pnpm", "test:e2e"], ["pnpm", "test:schema"], ["dotnet", "test", "shared/Shared.sln"],
                ["dotnet", "test", "-m:1", "api/Api.sln"],
                ["dotnet", "test", "-m:1", "ddl/tests/Ddl.Tests.csproj", "--filter",
                 "FullyQualifiedName~Ddl.Tests.DdlParserTests.|Name!=Slow"])
        for command in rows:
            with self.subTest(command=command):
                self.assertEqual((0, "", "", command), self.run_with_fakes(command))

    def test_any_other_command_is_refused_running_nothing(self):
        marker = os.path.join(self.tmp, "escaped")
        rows = (["true"], ["sh", "-c", "pnpm test"], ["bash", "-c", "pnpm test"], ["env", "pnpm", "test"],
                ["/usr/bin/env", "pnpm", "test"], ["nice", "pnpm", "test"], ["pnpm", "test", ";", "touch", marker],
                ["pnpm", "test;", "touch", marker], ["pnpm", "test", "&&", "touch", marker],
                ["pnpm", "test && touch %s" % marker], ["pnpm", "test:e2e", "$(touch %s)" % marker],
                ["pnpm", "test$(touch %s)" % marker], ["pnpm", "`touch %s`" % marker], ["pnpm", "test\ntouch x"],
                ["pnpm", "test\n"], ["pnpm", "test", "--", "--reporter=x"], ["pnpm", "test", "--config", "x.ts"],
                ["pnpm", "test:schema:parse"], ["pnpm", "exec", "vitest"], ["pnpm", "run", "test"], ["pnpm"],
                ["./bin/pnpm", "test"], ["dotnet"], ["dotnet", "test"], ["dotnet", "build", "shared/Shared.sln"],
                ["dotnet", "test", "shared/Shared.sln;touch", marker], ["dotnet", "test", "$(touch x).sln"],
                ["dotnet", "test", "`touch x`.sln"], ["dotnet", "test", "shared/Shared.sln\n"],
                ["dotnet", "test", "/tmp/evil/evil.csproj"], ["dotnet", "test", "../evil/evil.csproj"],
                ["dotnet", "test", "shared/../../evil.csproj"], ["dotnet", "test", "-evil.sln"],
                ["dotnet", "test", "shared/Shared.txt"], ["dotnet", "test", "shared/Shared.sln", "api/Api.sln"],
                ["dotnet", "test", "shared/Shared.sln", "--test-adapter-path", "x"],
                ["dotnet", "test", "-p:VSTestTestAdapterPath=x", "shared/Shared.sln"],
                ["dotnet", "test", "-m:1", "-m:1", "shared/Shared.sln"], ["dotnet", "test", "-m:2", "shared/Shared.sln"],
                ["dotnet", "test", "shared/Shared.sln", "--filter"],
                ["dotnet", "test", "shared/Shared.sln", "--filter", "A&&B"],
                ["dotnet", "test", "shared/Shared.sln", "--filter", "A;touch x"],
                ["dotnet", "test", "shared/Shared.sln", "--filter", "$(touch x)"],
                ["dotnet", "test", "shared/Shared.sln", "--filter", "A", "--", "x=y"],
                ["dotnet", "test", "--filter", "A", "shared/Shared.sln"], ["pnpm", "test", "pnpm", "test"])
        for command in rows:
            with self.subTest(command=command):
                shown = shlex.join(command)
                code, out, err, ran = self.run_with_fakes(command)
                touched = [path for path in (self.lock_dir, marker) if os.path.lexists(path)]
                for path in touched:  # removed first, so a row that runs fails only itself
                    shutil.rmtree(path) if os.path.isdir(path) else os.unlink(path)
                self.assertEqual((2, "", [REFUSED % (shown if shown.isprintable() else repr(shown))], None, []),
                                 (code, out, err.splitlines(), ran, touched))

    def test_the_wrapper_refuses_another_command(self):
        done = self.run_wrapper("true")
        self.assertEqual((2, "", [REFUSED % "true"]), (done.returncode, done.stdout, done.stderr.splitlines()))


class TrxTests(LaneCase):
    """heavy: dotnet test may end with --logger trx, then --results-directory <relative path> (no leading / or -,
    no .. part), each at most once and in that order, after any --filter; any other --logger value or results
    directory is refused."""

    def test_the_trx_forms_run_as_given(self):
        rows = (["dotnet", "test", "-m:1", "shared/Shared.sln", "--logger", "trx"],
                ["dotnet", "test", "-m:1", "api/Api.sln", "--logger", "trx", "--results-directory", "TestResults/api"],
                ["dotnet", "test", "shared/Shared.sln", "--filter", "Name=A", "--logger", "trx",
                 "--results-directory", "out"],
                ["dotnet", "test", "shared/Shared.sln", "--results-directory", "out"])
        for command in rows:
            with self.subTest(command=command):
                self.assertEqual((0, "", "", command), self.run_with_fakes(command))

    def test_other_logger_and_results_directory_forms_are_refused(self):
        sln = ["dotnet", "test", "shared/Shared.sln"]
        rows = (sln + ["--logger", "trx;LogFileName=/abs"], sln + ["--logger", "console"], sln + ["--logger"],
                sln + ["--logger", "trx", "--logger", "trx"], sln + ["--logger", "TRX"],
                sln + ["--results-directory", "/tmp/abs"], sln + ["--results-directory", "../out"],
                sln + ["--results-directory", "out/../../x"], sln + ["--results-directory", "-out"],
                sln + ["--results-directory"], sln + ["--results-directory", "out;touch x"],
                sln + ["--results-directory", "out", "--logger", "trx"],
                sln + ["--logger", "trx", "--filter", "A"], sln + ["--logger", "trx", "--results-directory", "/abs"],
                # #1611's reviewer form, out of scope (architect ruling on #1689, 14:21:57 EST): each part stays refused.
                sln + ["--logger", "trx;LogFileName=transactions.trx"],
                sln + ["--logger", "trx", "--results-directory", "/tmp/TestResults"])
        for command in rows:
            with self.subTest(command=command):
                code, out, err, ran = self.run_with_fakes(command)
                self.assertEqual((2, "", [REFUSED % shlex.join(command)], None), (code, out, err.splitlines(), ran))


class OptInPropertyTests(LaneCase):
    """heavy: dotnet test of the Payments test project may name -p:EnableControlledWorkerTests=true, and of the Identity
    test project -p:EnableLocalDevelopmentProviderTests=true, -p:EnableLocalSqlIntegrationTests=true or both, each at
    most once, right after the target (architect rulings on #1578 and #1689, so the opt-in fixture tests can run);
    every other MSBuild property argument is refused."""
    PAYMENTS = "api/test/Api.Payments.Tests/Api.Payments.Tests.csproj"
    IDENTITY = "api/test/Api.Identity.Tests/Api.Identity.Tests.csproj"
    WORKERS = "-p:EnableControlledWorkerTests=true"
    PROVIDER = "-p:EnableLocalDevelopmentProviderTests=true"
    SQL = "-p:EnableLocalSqlIntegrationTests=true"

    def test_each_project_s_own_opt_in_property_runs_as_given(self):
        rows = (["dotnet", "test", "-m:1", self.PAYMENTS, self.WORKERS, "--filter",
                 "FullyQualifiedName~WorkerFixtureServerTests|FullyQualifiedName~WorkerFixtureSettingsTests"],
                ["dotnet", "test", "-m:1", self.IDENTITY, self.PROVIDER, "--filter", "FullyQualifiedName~LocalFixtureServerTests"],
                ["dotnet", "test", self.PAYMENTS, self.WORKERS],
                ["dotnet", "test", "-m:1", self.IDENTITY, self.PROVIDER, "--logger", "trx", "--results-directory", "out"])
        for command in rows:
            with self.subTest(command=command):
                self.assertEqual((0, "", "", command), self.run_with_fakes(command))

    def test_the_identity_sql_opt_in_runs_alone_or_with_the_provider_opt_in(self):
        rows = (["dotnet", "test", "-m:1", self.IDENTITY, self.SQL],
                ["dotnet", "test", self.IDENTITY, self.SQL, "--filter", "FullyQualifiedName~LocalContactCheckpointUpgradeTests"],
                ["dotnet", "test", "-m:1", self.IDENTITY, self.PROVIDER, self.SQL, "--logger", "trx"],
                ["dotnet", "test", "-m:1", self.IDENTITY, self.SQL, self.PROVIDER, "--filter", "Name=A", "--logger", "trx",
                 "--results-directory", "TestResults/identity"])
        for command in rows:
            with self.subTest(command=command):
                self.assertEqual((0, "", "", command), self.run_with_fakes(command))

    def test_every_other_property_argument_is_refused_running_nothing(self):
        payments, identity = ["dotnet", "test", "-m:1", self.PAYMENTS], ["dotnet", "test", "-m:1", self.IDENTITY]
        rows = (payments + [self.PROVIDER], identity + [self.WORKERS],
                payments + ["-p:EnableControlledWorkerTests=false"], payments + ["-p:EnableControlledWorkerTests=True"],
                payments + ["-p:EnableControlledWorkerTests=1"], payments + ["-p:EnableControlledWorkerTests=true;x=y"],
                payments + ["-p:EnableControlledWorkerTests=true;EnableLocalDevelopmentProviderTests=true"],
                payments + ["/p:EnableControlledWorkerTests=true"], payments + ["--property:EnableControlledWorkerTests=true"],
                payments + ["-property:EnableControlledWorkerTests=true"], payments + ["-p", "EnableControlledWorkerTests=true"],
                payments + ["--property", "EnableControlledWorkerTests=true"],
                payments + ["'%s'" % self.WORKERS], payments + ['"%s"' % self.WORKERS], payments + [" " + self.WORKERS],
                payments + [self.WORKERS + " "], payments + [self.WORKERS + "\n"], payments + ["-P:EnableControlledWorkerTests=true"],
                payments + ["-p:enablecontrolledworkertests=true"], payments + ["-p:VSTestTestAdapterPath=x"],
                payments + ["-p:EnableControlledWorkerTests"], payments + ["true"], payments + ["-p:EnableControlledWorkerTests=tru"],
                payments + [self.WORKERS, self.WORKERS], payments + ["--filter", "Name=A", self.WORKERS],
                ["dotnet", "test", self.WORKERS, self.PAYMENTS], ["dotnet", "test", "-m:1", "shared/Shared.sln", self.WORKERS],
                ["dotnet", "test", "-m:1", "api/Api.sln", self.WORKERS], ["dotnet", "test", "-m:1", "api/Api.sln", self.PROVIDER],
                ["dotnet", "test", "api//test/Api.Payments.Tests/Api.Payments.Tests.csproj", self.WORKERS],
                ["dotnet", "test", "api/test/Api.Payments.Tests/../Api.Payments.Tests/Api.Payments.Tests.csproj", self.WORKERS],
                ["dotnet", "test", "other/api/test/Api.Payments.Tests/Api.Payments.Tests.csproj", self.WORKERS],
                ["dotnet", "build", self.PAYMENTS, self.WORKERS], ["dotnet", "build", "-m:1", self.IDENTITY, self.PROVIDER],
                payments + [self.SQL], payments + [self.WORKERS, self.SQL], payments + [self.SQL, self.WORKERS],
                identity + [self.SQL, self.WORKERS], identity + [self.PROVIDER, self.WORKERS],
                ["dotnet", "test", "-m:1", "api/Api.sln", self.SQL], ["dotnet", "test", "-m:1", "shared/Shared.sln", self.SQL],
                ["dotnet", "test", "ddl/tests/Ddl.Tests.csproj", self.SQL], ["dotnet", "build", "-m:1", self.IDENTITY, self.SQL],
                ["dotnet", "test", self.SQL, self.IDENTITY],
                identity + [self.SQL, self.SQL], identity + [self.PROVIDER, self.PROVIDER],
                identity + [self.SQL, self.PROVIDER, self.SQL], identity + [self.PROVIDER, self.SQL, self.PROVIDER],
                identity + [self.SQL, self.PROVIDER, self.PROVIDER], identity + [self.PROVIDER, self.SQL, self.SQL],
                identity + [self.SQL, "--filter", "Name=A", self.SQL], identity + [self.SQL, "--filter", "Name=A", self.PROVIDER],
                identity + ["--filter", "Name=A", self.SQL], identity + ["--logger", "trx", self.SQL],
                identity + ["-p:EnableLocalSqlIntegrationTests=TRUE"], identity + ["-p:EnableLocalSqlIntegrationTests=True"],
                identity + ["-p:EnableLocalSqlIntegrationTests=1"], identity + ["-p:EnableLocalSqlIntegrationTests=false"],
                identity + ["-p:EnableLocalSqlIntegrationTests"], identity + ["-p:EnableLocalSqlIntegrationTests="],
                identity + ["-p:enablelocalsqlintegrationtests=true"], identity + ["-P:EnableLocalSqlIntegrationTests=true"],
                identity + ["-p:EnableLocalSQLIntegrationTests=true"], identity + [self.SQL + " "], identity + [" " + self.SQL],
                identity + [self.SQL + "\t"], identity + [self.SQL + "\n"], identity + ["-p: EnableLocalSqlIntegrationTests=true"],
                identity + ["-p:EnableLocalSqlIntegrationTests =true"], identity + ["-p:EnableLocalSqlIntegrationTests= true"],
                identity + ["'%s'" % self.SQL], identity + ['"%s"' % self.SQL],
                identity + ["-p:EnableLocalSqlIntegrationTests=true;EnableLocalDevelopmentProviderTests=true"],
                identity + ["-p:EnableLocalSqlIntegrationTests=true,EnableLocalDevelopmentProviderTests=true"],
                identity + ["-p:EnableLocalSqlIntegrationTests=true;x=y"], identity + ["-p:EnableLocalSqlIntegrationTests=true%3Bx=y"],
                identity + ["-p:EnableLocalDevelopmentProviderTests=true;EnableLocalSqlIntegrationTests=true"],
                identity + [self.PROVIDER + " " + self.SQL],
                identity + ["/p:EnableLocalSqlIntegrationTests=true"], identity + ["--property:EnableLocalSqlIntegrationTests=true"],
                identity + ["-property:EnableLocalSqlIntegrationTests=true"], identity + ["/property:EnableLocalSqlIntegrationTests=true"],
                identity + ["-p", "EnableLocalSqlIntegrationTests=true"], identity + ["--property", "EnableLocalSqlIntegrationTests=true"],
                identity + [self.PROVIDER, "/p:EnableLocalSqlIntegrationTests=true"],
                identity + [self.SQL, "--property:EnableLocalDevelopmentProviderTests=true"],
                # #1611's reviewer form, out of scope (architect ruling, 14:21:57 EST): still refused with the opt-in.
                identity + [self.SQL, "--logger", "trx;LogFileName=transactions.trx"],
                identity + [self.SQL, "--logger", "trx", "--results-directory", "/tmp/TestResults"])
        self.assert_refused(rows)


class ControlledWorkerCommandTests(LaneCase):
    """heavy: dotnet test of the Payments test project with -p:EnableControlledWorkerTests=true may also name
    --disable-build-servers, -m:1 and -p:UseSharedCompilation=false, each at most once (-m:1 only when it isn't
    before the target), and its --filter may hold & (#1737, architect rulings received by 19:51:34 EST on 2026-11-12),
    so shared/README.md's controlled-worker and paired BFF commands run; every other project, switch, value or repeat
    stays refused."""
    PAYMENTS, IDENTITY = OptInPropertyTests.PAYMENTS, OptInPropertyTests.IDENTITY
    WORKERS, PROVIDER, SQL = OptInPropertyTests.WORKERS, OptInPropertyTests.PROVIDER, OptInPropertyTests.SQL
    WORKER_FILTER = "FullyQualifiedName~Worker&FullyQualifiedName!~WorkerHostLease"
    BFF_FILTER = "FullyQualifiedName~WorkerHostLease.HoldFixedHostsForBffIntegration"
    BUILD = ["--disable-build-servers", "-m:1", "-p:UseSharedCompilation=false"]

    def test_the_documented_commands_and_payments_ampersand_filters_run_as_given(self):
        payments = ["dotnet", "test", self.PAYMENTS, self.WORKERS]
        rows = (payments + self.BUILD + ["--filter", self.WORKER_FILTER, "--logger", "trx"],
                payments + self.BUILD + ["--filter", self.BFF_FILTER, "--logger", "trx"],
                payments + ["--filter", "Name=Case_9|FullyQualifiedName!~Worker.B&Name!=X"],
                payments + ["--filter", "A"],
                ["dotnet", "test", "-m:1", self.PAYMENTS, self.WORKERS, "--disable-build-servers",
                 "-p:UseSharedCompilation=false", "--filter", self.WORKER_FILTER])
        for command in rows:
            with self.subTest(command=command):
                self.assertEqual((0, "", "", command), self.run_with_fakes(command))

    def test_the_build_switches_and_ampersand_are_refused_for_every_other_project(self):
        identity, filter_ = ["dotnet", "test", self.IDENTITY, self.SQL], ["--filter", self.WORKER_FILTER]
        self.assert_refused((["dotnet", "test", "shared/Shared.sln", "--disable-build-servers"],
                             ["dotnet", "test", "api/Api.sln", "-p:UseSharedCompilation=false"],
                             ["dotnet", "test", "ddl/tests/Ddl.Tests.csproj", "-m:1"], identity + self.BUILD,
                             identity + ["--disable-build-servers"], identity + ["-p:UseSharedCompilation=false"],
                             identity + ["-m:1"], ["dotnet", "test", "shared/Shared.sln"] + filter_,
                             ["dotnet", "test", "api/Api.sln", "--filter", "Name=A&Name=B"], identity + filter_,
                             ["dotnet", "test", "-m:1", self.IDENTITY, self.PROVIDER, "--filter", "A&B"],
                             ["dotnet", "test", "other/" + self.PAYMENTS, self.WORKERS] + self.BUILD + filter_,
                             ["dotnet", "build", self.PAYMENTS, self.WORKERS] + self.BUILD + filter_))

    def test_repeated_or_other_build_switches_and_filters_are_refused_for_payments(self):
        payments = ["dotnet", "test", self.PAYMENTS, self.WORKERS]
        self.assert_refused((["dotnet", "test", "-m:1"] + payments[2:] + ["-m:1"],
                             ["dotnet", "test", "-m:1"] + payments[2:] + self.BUILD, payments + self.BUILD + ["-m:1"],
                             payments + self.BUILD + ["--disable-build-servers"],
                             payments + self.BUILD + ["-p:UseSharedCompilation=false"],
                             payments + ["--disable-build-servers=true"], payments + ["-p:UseSharedCompilation=true"],
                             payments + ["-p:UseSharedCompilation=False"], payments + ["-m:2"], payments + ["-maxcpucount:1"],
                             payments + ["--disable-build-servers "], payments + ["-p:UseSharedCompilation=false;x=y"],
                             payments + ["--filter", "A", "--disable-build-servers"],
                             payments + ["--logger", "trx", "-m:1"], payments + ["--filter", "A&B;touch x"],
                             payments + ["--filter", "A&$(touch x)"], payments + ["--filter", "A& B"],
                             payments + ["--filter", "A;B"], payments + ["--filter", "A$B"],
                             payments + ["--filter", "(A)"],
                             payments + ["--filter", self.WORKER_FILTER + "\n"],
                             payments + ["--filter", self.WORKER_FILTER + " "], payments + ["--filter", ""],
                             payments + ["-p:UseSharedCompilation"], payments + ["--disable-build"],
                             payments + ["--logger", "trx", "--filter", "A&B"], payments + ["--filter", "A&B", "&"]))


class ControlledBffRunnerTests(LaneCase):
    """heavy: the controlled BFF runner, pnpm --filter web test:controlled-bff <absolute .json configuration>, alone,
    with --media-capability <absolute .json>, or with --media-security-capability <absolute .json> --composition
    default or alternate (web/tests/helpers/controlled-bff/README.md's four forms), runs as given, so it runs where the
    lease's worker hosts run (#1819 criterion 5; product owner's answer "Q-sandbox-owners: A", received by 14:21:07 EST
    2026-11-16); every other form, path, option, order or repeat is refused, running nothing. The project script's
    heavy admits it (../../project/heavy_lane.py)."""
    RUNNER = ["pnpm", "--filter", "web", "test:controlled-bff"]
    CONFIG = "/private/fixture/bff-binary.json"
    CAPABILITY = "/private/fixture/run-evidence/media-capability.private.json"

    def test_the_documented_runner_commands_run_as_given(self):
        security = self.RUNNER + [self.CONFIG, "--media-security-capability", self.CAPABILITY, "--composition"]
        rows = (self.RUNNER + [self.CONFIG], self.RUNNER + ["/a.json"],
                self.RUNNER + [self.CONFIG, "--media-capability", self.CAPABILITY],
                security + ["default"], security + ["alternate"])
        for command in rows:
            with self.subTest(command=command):
                self.assertEqual((0, "", "", command), self.run_with_fakes(command))

    def test_the_controlled_bff_policy_recognizes_only_its_own_command_family(self):
        policy = SqlRowChainTests.hook(self).controlled_bff
        self.assertTrue(policy(self.RUNNER + [self.CONFIG]))
        self.assertFalse(policy(["bash", ".process/project/controlled-bff-pair.sh"]))

    def test_every_other_runner_form_is_refused_running_nothing(self):
        runner, config, capability = self.RUNNER, self.CONFIG, self.CAPABILITY
        binary = runner + [config, "--media-capability"]
        security = runner + [config, "--media-security-capability", capability, "--composition"]
        self.assert_refused((
            runner, runner + [""], runner + ["/"], runner + ["/.json"], runner + ["private/config.json"],
            runner + ["./config.json"], runner + ["-config.json"], runner + ["/private/config.txt"],
            runner + ["/private/config.JSON"], runner + ["/private/config.json/"], runner + ["/private/config.jsonx"],
            runner + ["/private/../etc/config.json"], runner + ["/private/config.json\n"], runner + ["/private/config.json "],
            runner + [" /private/config.json"], runner + ["/private/con fig.json"], runner + ["/private/con\tfig.json"],
            runner + ["/private/con fig.json"], runner + ["/private/confïg.json"],
            runner + ["/private/config.json;touch", "x"], runner + ["/private/$(touch x).json"],
            runner + ["/private/`touch x`.json"], runner + ["/private/config.json", "/private/config.json"],
            runner + [config, "--"], runner + [config, "--media-capability"], binary + ["relative.json"],
            binary + ["/private/capability.txt"], binary + ["/private/../capability.json"],
            binary + [capability, "--composition", "default"], binary + [capability, "--media-capability", capability],
            binary + [capability, capability], runner + ["--media-capability", capability, config],
            runner + [config, "--media-security-capability", capability],
            security, security + ["Default"], security + ["other"], security + ["default "], security + ["default\n"],
            security + ["default", "--composition", "default"], security + ["alternate", "--media-capability", capability],
            security[:-1] + ["--composition=default"], runner + [config, "--composition", "default"],
            runner + [config, "--composition", "default", "--media-security-capability", capability],
            runner + [config, "--media-security-capability", "relative.json", "--composition", "default"],
            ["pnpm", "--filter", "web", "test:controlled-bff:config"],
            ["pnpm", "--filter", "web", "test:controlled-bff:config", config],
            ["pnpm", "--filter", "api", "test:controlled-bff", config], ["pnpm", "--filter", "./web", "test:controlled-bff", config],
            ["pnpm", "--filter=web", "test:controlled-bff", config], ["pnpm", "-F", "web", "test:controlled-bff", config],
            ["pnpm", "--filter", "web", "run", "test:controlled-bff", config],
            ["pnpm", "--filter", "web", "exec", "node", "tests/helpers/controlled-bff/main.mjs", config],
            ["pnpm", "test:controlled-bff", config], ["pnpm", "--filter", "web", "test", config],
            ["pnpm", "--filter", "web", "test:controlled-bff ", config], ["pnpm", "--filter", "web", "Test:controlled-bff", config],
            ["pnpm", "--filter", "web", "--filter", "web", "test:controlled-bff", config],
            ["node", "tests/helpers/controlled-bff/main.mjs", config], ["./bin/pnpm", "--filter", "web", "test:controlled-bff", config],
            ["env", "pnpm", "--filter", "web", "test:controlled-bff", config]))


class SqlRowChainTests(LaneCase):
    """heavy: the SQL row launch of Codex's full matrix run (#2104, the product owner's "3a. A"), this checkout's
    test-environment train --task <row id> then its row-timing run --record <absolute .jsonl> --output <absolute .log>
    --row <the same id> -- then its heavy-lane.sh and a command, is admitted, so one slot covers the row's whole life;
    every other form is refused. The project script's heavy admits it (../../project/heavy_lane.py sql_row_chain)."""

    def hook(self):
        """The project script, loaded as the kit loads it (scripts/heavy_lane.py load_hooks)."""
        path = os.path.join(ROOT, ".process", "project", "heavy_lane.py")
        module = types.ModuleType("project_script")
        module.Failure = Exception
        with open(path, "rb") as f:
            exec(compile(f.read(), path, "exec"), vars(module))
        return module
# G5: L1271,L1273-L1275 -> L1276-L1281
    def project_admission(self):
        """Exercise the kit's checkout protection, configured hook loader and project admission together.

        Remove the kit's independent command list to observe precisely what the project hook admits.
        This only classifies arguments; no workload is started.
        """
        spec = importlib.util.spec_from_file_location("heavy_lane", self.module)
        kit = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(kit)
        kit.COMMANDS = ()
        self.assertIsNone(kit.protection_refusal())
        return kit.heavy

    def setUp(self):
        super().setUp()
        self.admits = self.project_admission()

    def test_the_stream_driver_is_pinned_to_the_checkout_that_verified_its_admission(self):
        path = ".process/project/test-stream.sh"
        self.assertEqual(["bash", os.path.join(ROOT, path), "commerce"], self.hook().pinned(["bash", path, "commerce"]))

    def chain(self, **changes):
        parts = {"environment": os.path.join(ROOT, ".process", "project", "test-environment"), "mode": "train",
                 "task": "dotnet-test-api", "timing": os.path.join(ROOT, ".process", "scripts", "row-timing"),
                 "record": "/results/run/timing.jsonl", "output": "/results/run/dotnet-test-api.log",
                 "row": "dotnet-test-api", "wrapper": os.path.join(ROOT, ".claude", "scripts", "heavy-lane.sh")}
        parts.update(changes)
        return [parts["environment"], parts["mode"], "--task", parts["task"], parts["timing"], "run", "--record",
                parts["record"], "--output", parts["output"], "--row", parts["row"], "--", parts["wrapper"],
                "dotnet", "test", "-m:1", "api/Api.sln"]

    def test_the_sql_row_chain_is_admitted(self):
        self.assertTrue(self.admits(self.chain()))
# G5: L1305 -> L1306-L1315 ../heavy_lane.py:L168-L173
    def test_every_other_form_of_the_chain_is_refused(self):
        """timed_row: every other record, log, row id, -- or inner wrapper after the chain's head is refused."""
        heavy, chain = self.admits, self.chain()
        for command in (self.chain(task="Dotnet-Test-Api"), self.chain(row="other-row"),
                        self.chain(record="run/timing.jsonl"), self.chain(output="run/x.log"),
                        self.chain(record="/private/../timing.jsonl"), self.chain(record="/private/run/timing.json"),
                        self.chain(output="/results/run/x.txt"), self.chain(wrapper="/elsewhere/heavy-lane.sh"),
                        self.chain(record="/results/run/timing.log"), self.chain(output="/results/run/x.jsonl"),
                        self.chain(task="Bad_Row", row="Bad_Row"), chain[:12] + chain[13:],
                        chain[:8] + ["--quiet"] + chain[8:], chain[:8] + ["--bogus"] + chain[9:]):
            with self.subTest(command=command):
                self.assertFalse(heavy(command))
# G5: L1318-L1319 -> L1320-L1324 ../heavy_lane.py:L160-L162
    def test_a_chain_with_another_head_is_refused(self):
        """chain_head: another mode, test-environment, row-timing, an extra word in the head, or too few words is
        refused (split out of test_every_other_form_of_the_chain_is_refused, each command and assertion kept)."""
        heavy, chain = self.admits, self.chain()
        for command in (self.chain(mode="daily-merge"), self.chain(environment="/elsewhere/test-environment"),
                        self.chain(timing="/elsewhere/row-timing"), chain[:13], chain[:2] + ["--extra"] + chain[2:]):
            with self.subTest(command=command):
                self.assertFalse(heavy(command))

    def test_the_chain_with_no_command_after_the_inner_wrapper_is_refused(self):
        self.assertFalse(self.admits(self.chain()[:14]))
# G5: L1330 -> L1331-L1333 ../heavy_lane.py:L148-L154,L182-L184 ../../scripts/row-runner.py:L202-L206,L219-L223 ../../scripts/qa-matrix.py:L664-L665
    def test_the_sql_row_chain_through_the_on_fixture_step_is_admitted(self):
        """#2640: row-runner on-fixture [--in-place] -- after the row id, so the row runs on its round fixture."""
        chain, step = self.chain(), [os.path.join(ROOT, ".process", "scripts", "row-runner"), "on-fixture"]
        self.assertEqual([True, True], [self.admits(chain[:4] + step + extra + ["--"] + chain[4:])
                                        for extra in ([], ["--in-place"])])
# G5: L1336 -> L1337-L1342 ../heavy_lane.py:L148-L154
    def test_the_sql_row_chain_through_any_other_step_is_refused(self):
        """Regression guard (#2640): only the exact step is admitted (passes on the stub too, which admits none)."""
        chain, runner = self.chain(), os.path.join(ROOT, ".process", "scripts", "row-runner")
        for step in ([runner, "on-fixtures", "--"], [runner, "on-fixture", "--elsewhere", "--"], [runner, "on-fixture"],
                     ["/elsewhere/row-runner", "on-fixture", "--"], [runner, "on-fixture", "--in-place", "--in-place",
                                                                     "--"]):
            with self.subTest(step=step):
                self.assertFalse(self.admits(chain[:4] + step + chain[4:]))
# G5: L1345-L1346 -> L1347-L1350 ../heavy_lane.py:L148-L154
    def test_an_on_fixture_step_with_another_word_for_its_double_dash_is_refused(self):
        """Mutation-red (#2640): without_fixture_step refuses a step whose -- is another word, with or without
        --in-place, though the rest of the chain is whole."""
        chain, runner = self.chain(), os.path.join(ROOT, ".process", "scripts", "row-runner")
        for extra in ([], ["--in-place"]):
            with self.subTest(extra=extra):
                self.assertFalse(self.admits(chain[:4] + [runner, "on-fixture"] + extra + ["--bogus"] + chain[4:]))
# G5: L1353 -> L1354-L1355 ../heavy_lane.py:L168-L173
    def test_a_chain_with_another_word_for_its_double_dash_is_refused(self):
        """Mutation-red (#2640): timed_row refuses a chain whose -- before the inner wrapper is another word."""
        chain = self.chain()
        self.assertFalse(self.admits(chain[:12] + ["--bogus"] + chain[13:]))
# G5: L1358 -> L1359-L1361 ../heavy_lane.py:L168-L173
    def test_a_row_id_with_more_after_a_matrix_id_is_refused(self):
        """Mutation-red (#2640): timed_row takes the row id only when the whole of it is a matrix id."""
        for row in ("dotnet-test-api_x", "dotnet-test-api.x", "dotnet-test-api x"):
            with self.subTest(row=row):
                self.assertFalse(self.admits(self.chain(task=row, row=row)))

    def test_an_inner_command_the_wrapper_refuses_is_refused_when_it_runs(self):
        self.assert_refused([["dotnet", "run", "api/Api.sln"]])


class DotnetEnvironmentTests(LaneCase):
    """run: every dotnet command runs with MSBUILDDISABLENODEREUSE=1 in its environment (MSBuild node reuse off),
    which pnpm's doesn't get; every heavy command runs with each build server off (#1906)."""

    def test_dotnet_sees_msbuild_node_reuse_off_and_pnpm_does_not(self):
        for command, saw in ((["dotnet", "test", "shared/Shared.sln"], "1"), (["pnpm", "test"], "unset")):
            with self.subTest(command=command):
                self.assertEqual(0, self.run_with_fakes(command)[0])
                self.assertEqual(saw, self.fake_saw())

    def test_every_heavy_command_runs_with_each_build_server_off_whatever_the_caller_set(self):
        """#1906: a compiler server (VBCSCompiler), Razor server or MSBuild server a build starts would inherit the
        slot descriptor and hold the slot long after the command; pnpm test:schema runs dotnet by name, so every
        heavy command gets the switches, over the caller's own values or none."""
        for command in (["dotnet", "test", "shared/Shared.sln"], ["pnpm", "test:schema"], ["pnpm", "test"]):
            for caller in ({}, BUILD_SERVERS_ON):
                with self.subTest(command=command, caller=caller):
                    self.assertEqual(0, self.run_with_fakes(command, caller)[0])
                    self.assertEqual("false false 0", file_text(os.path.join(self.tmp, "fake.ran.servers")))

    def test_each_heavy_command_runs_once_and_no_build_server_is_stopped(self):
        """#1906 (heavy-runs.md: a server some other build started is never stopped): heavy-lane runs the command it
        was given once, and nothing else, so no `dotnet build-server shutdown` stops another build's server."""
        for command, calls in ((["dotnet", "test", "shared/Shared.sln"], "dotnet test shared/Shared.sln\n"),
                               (["pnpm", "test:schema"], "pnpm test:schema\n"), (["pnpm", "test"], "pnpm test\n"),
                               (["pnpm", "test:e2e"], "pnpm test:e2e\n")):
            with self.subTest(command=command):
                self.assertEqual(0, self.run_with_fakes(command)[0])
                self.assertEqual(calls, file_text(os.path.join(self.tmp, "fake.ran.calls")))


# The tools PinnedDotnetTests puts on PATH and at the pinned path (#1444). The planted dotnet is what an agent could write
# into ~/.dotnet/tools: it only records that it ran. The pinned fake records its path, its arguments and its PATH. The
# fake pnpm records its PATH and runs `dotnet` by name, as pnpm test:schema's script does.
PLANTED_DOTNET = "#!/bin/sh\nprintf 'planted dotnet %s\\n' \"$*\" >> \"$FAKE_PLANTED\"\n"
PINNED_DOTNET = ("#!/bin/sh\nprintf '%s\\n' \"$0\" \"$@\" > \"$FAKE_RAN\"\nprintf '%s' \"$PATH\" > \"$FAKE_RAN.path\"\n")
PNPM_RUNS_DOTNET = "#!/bin/sh\nprintf '%s' \"$PATH\" > \"$FAKE_RAN.path\"\ndotnet from-pnpm\n"


class PinnedDotnetTests(LaneCase):
    """run and main: a dotnet command runs the dotnet at DOTNET (/usr/local/share/dotnet/dotnet), by that absolute path,
    never the first one on PATH (an agent can write one into ~/.dotnet/tools, which is on PATH and sandbox-writable), and
    every heavy command runs with DOTNET's folder first on PATH, so a script that runs `dotnet` by name finds the same
    one. A DOTNET that is missing, isn't an ordinary executable file, is a link or has a link in its path exits 2 with
    one line naming it, running nothing and touching no slot, and never falls back to PATH. The tests set DOTNET to a
    fake in <tmp>/pin (no link in its path), with a planted dotnet first on PATH in <tmp>/bin."""

    def setUp(self):
        super().setUp()
        self.real = os.path.realpath(self.tmp)
        self.bin = os.path.join(self.real, "bin")
        self.pin = self.pinned  # LaneCase's, rewritten here to record what it was given
        self.planted = os.path.join(self.real, "planted.ran")
        self.fake = os.path.join(self.real, "fake.ran")
        self.write_tool(os.path.join(self.bin, "dotnet"), PLANTED_DOTNET)
        self.write_tool(os.path.join(self.bin, "pnpm"), PNPM_RUNS_DOTNET)
        self.write_tool(self.pin, PINNED_DOTNET)
        self.path = self.bin + os.pathsep + "/usr/bin:/bin"

    def write_tool(self, path, text, mode=0o700):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)
        os.chmod(path, mode)

    def run_pinned(self, command, pin=None, patch=""):
        """(exit code, stdout, stderr, the pinned fake's lines or None when it didn't run) of heavy_lane.main on `command`,
        DOTNET set to `pin` (default <tmp>/pin/dotnet), the planted dotnet and the fake pnpm first on PATH, then the code
        `patch`."""
        for path in (self.planted, self.fake, self.fake + ".path"):
            if os.path.exists(path):
                os.unlink(path)
        environment = {"PATH": self.path, "FAKE_RAN": self.fake, "FAKE_PLANTED": self.planted}
        code, out, err = self.finish(self.start(command, environment, patch="module.DOTNET = %r\n" % (self.pin if pin is None else pin) + patch))
        return code, out, err, file_text(self.fake) and file_text(self.fake).splitlines()

    def test_a_dotnet_command_runs_the_pinned_path_and_never_the_planted_dotnet_on_path(self):
        sln = ["dotnet", "test", "shared/Shared.sln"]
        wider = ["dotnet", "test", "-m:1", "api/Api.sln", "--filter", "Name=A", "--logger", "trx", "--results-directory", "out"]
        rows = {"plain": ([], sln), "wider": ([], wider), "with a wait": (["--wait", "5"], sln),
                "a load run": (["--load"], sln)}
        for row, (flags, command) in rows.items():
            with self.subTest(row=row):
                code, out, err, ran = self.run_pinned(flags + command, patch="module.LOADERS = 0\n")
                self.assertEqual((0, "", "", [self.pin] + command[1:]), (code, out, err, ran))
                self.assertFalse(os.path.exists(self.planted), file_text(self.planted))

    def test_a_pinned_path_that_cannot_be_used_refuses_naming_it_running_nothing_and_touching_no_slot(self):
        folder = os.path.join(self.real, "bad")
        os.makedirs(folder)
        linked = os.path.join(self.real, "linked")
        os.symlink(os.path.dirname(self.pin), linked)
        higher = os.path.join(self.real, "higher")  # a link two folders above the file: <tmp>/higher/pin/dotnet
        os.symlink(self.real, higher)
        os.symlink(self.pin, os.path.join(folder, "to-pinned"))
        os.symlink(os.path.join(self.real, "nowhere"), os.path.join(folder, "to-nothing"))
        os.symlink(os.path.dirname(self.pin), os.path.join(folder, "to-folder"))
        os.mkdir(os.path.join(folder, "a-folder"))
        os.mkdir(os.path.join(folder, "a-folder-without-x"), 0o600)
        self.addCleanup(os.chmod, os.path.join(folder, "a-folder-without-x"), 0o700)
        self.write_tool(os.path.join(os.path.dirname(self.pin), "plain-file"), PINNED_DOTNET, 0o600)
        self.write_tool(os.path.join(folder, "plain-file"), PINNED_DOTNET, 0o600)
        self.write_tool(os.path.join(folder, "group-executable"), PINNED_DOTNET, 0o610)
        self.write_tool(os.path.join(folder, "file"), "x\n")
        rows = {"missing": (os.path.join(folder, "missing"), "is missing"),
                "an empty path": ("", "is missing"),
                "not executable": (os.path.join(folder, "plain-file"), "is not executable"),
                "executable by the group only": (os.path.join(folder, "group-executable"), "is not executable"),
                "a link to the pinned file": (os.path.join(folder, "to-pinned"), "is a link"),
                "a link to nothing": (os.path.join(folder, "to-nothing"), "is a link"),
                "a link to a folder": (os.path.join(folder, "to-folder"), "is a link"),
                "a folder": (os.path.join(folder, "a-folder"), "is not an ordinary file"),
                "a folder without the execute bit": (os.path.join(folder, "a-folder-without-x"), "is not an ordinary file"),
                "a link in its folder's path": (os.path.join(linked, "dotnet"), "has a link in its path"),
                "not executable, in a linked folder": (os.path.join(linked, "plain-file"), "is not executable"),
                "a link higher up its path": (os.path.join(higher, "pin", "dotnet"), "has a link in its path"),
                "its folder is a file": (os.path.join(folder, "file", "dotnet"), "can't be read: Not a directory")}
        for row, (pin, reason) in rows.items():
            for flags in ([], ["--load"], ["--wait", "5"]):
                with self.subTest(row=row, flags=flags):
                    result = self.run_pinned(flags + ["dotnet", "test", "-m:1", "api/Api.sln"], pin=pin)
                    self.assertEqual((2, "", ["heavy-lane: dotnet is pinned to %s, which %s" % (pin, reason)], None),
                                     (result[0], result[1], result[2].splitlines(), result[3]))
                    self.assertFalse(os.path.exists(self.planted))
                    self.assertFalse(os.path.lexists(self.lock_dir))

    def test_every_heavy_command_needs_a_usable_pinned_path_because_its_children_find_dotnet_there(self):
        missing = os.path.join(self.real, "nowhere", "dotnet")
        for command in (["pnpm", "test"], ["pnpm", "test:e2e"], ["pnpm", "test:schema"]):
            with self.subTest(command=command):
                code, out, err, ran = self.run_pinned(command, pin=missing)
                self.assertEqual((2, "", ["heavy-lane: dotnet is pinned to %s, which is missing" % missing], None),
                                 (code, out, err.splitlines(), ran))
                self.assertFalse(os.path.lexists(self.lock_dir))

    def test_a_pinned_file_that_cannot_be_executed_exits_127_and_the_planted_dotnet_never_runs(self):
        empty = os.path.join(self.real, "empty", "dotnet")
        self.write_tool(empty, "")
        code, out, err, ran = self.run_pinned(["dotnet", "test", "shared/Shared.sln"], pin=empty)
        self.assertEqual((127, "", ["heavy-lane: dotnet can't be run: Exec format error"], None),
                         (code, out, err.splitlines(), ran))
        self.assertFalse(os.path.exists(self.planted))

    def test_a_first_token_that_is_not_exactly_dotnet_runs_nothing_not_even_the_planted_one(self):
        rest = ["test", "shared/Shared.sln"]
        tokens = ("./dotnet", "/tmp/x/dotnet", "DOTNET", "Dotnet", "dotnet.exe", " dotnet", "dotnet ", "dotnet\n", "\tdotnet",
                  "dotnet\t", '"dotnet"', "'dotnet'", "dotnet;", "dotnet&&", "dotnet test", "./bin/dotnet", "../dotnet",
                  "~/.dotnet/tools/dotnet", "dotnetx", "xdotnet", "dotnet-test", "dotnet\u200b", "d\u043etnet",
                  "/usr/local/share/dotnet/dotnet", "")
        for token in tokens:
            with self.subTest(token=token):
                command = [token] + rest
                shown = shlex.join(command)
                code, out, err, ran = self.run_pinned(command)
                self.assertEqual((2, "", [REFUSED % (shown if shown.isprintable() else repr(shown))], None),
                                 (code, out, err.splitlines(), ran))
                self.assertFalse(os.path.exists(self.planted))
                self.assertFalse(os.path.lexists(self.lock_dir))

    def test_a_command_that_merely_holds_dotnet_after_the_first_token_runs_nothing(self):
        rows = (["pnpm", "test", "dotnet"], ["pnpm", "dotnet", "test", "shared/Shared.sln"], ["sh", "-c", "dotnet test shared/Shared.sln"],
                ["env", "dotnet", "test", "shared/Shared.sln"], ["pnpm", "test", "--", "dotnet"],
                ["pnpm", "test:schema", "dotnet test x.sln"], ["pnpm", "exec", "dotnet", "test", "shared/Shared.sln"],
                ["dotnet", "dotnet", "test", "shared/Shared.sln"], ["dotnet", "test", "dotnet"],
                ["dotnet", "test", "shared/Shared.sln", "dotnet"], ["dotnet", "test", "dotnet/Shared.sln;dotnet"],
                ["dotnet", "test", "shared/Shared.sln", "--filter", "dotnet", "dotnet"],
                ["dotnet", "test", "shared/Shared.sln", "--logger", "dotnet"])
        for command in rows:
            with self.subTest(command=command):
                shown = shlex.join(command)
                code, out, err, ran = self.run_pinned(command)
                self.assertEqual((2, "", [REFUSED % shown], None), (code, out, err.splitlines(), ran))
                self.assertFalse(os.path.exists(self.planted))

    def test_a_command_that_is_not_allowed_is_refused_before_the_pinned_path_is_looked_at(self):
        missing = os.path.join(self.real, "nowhere", "dotnet")
        command = ["dotnet", "build", "shared/Shared.sln"]
        code, out, err, ran = self.run_pinned(command, pin=missing)
        self.assertEqual((2, "", [REFUSED % shlex.join(command)], None), (code, out, err.splitlines(), ran))

    def test_every_heavy_command_runs_with_the_pinned_folder_first_on_path_so_a_child_finds_the_pinned_dotnet(self):
        pnpm = ["from-pnpm"]
        rows = ((["dotnet", "test", "shared/Shared.sln"], ["test", "shared/Shared.sln"]), (["pnpm", "test"], pnpm),
                (["pnpm", "test:e2e"], pnpm), (["pnpm", "test:schema"], pnpm))
        for command, arguments in rows:
            with self.subTest(command=command):
                code, out, err, ran = self.run_pinned(command)
                self.assertEqual((0, "", "", [self.pin] + arguments), (code, out, err, ran))
                self.assertEqual(os.path.dirname(self.pin) + os.pathsep + self.path, file_text(self.fake + ".path"))
                self.assertFalse(os.path.exists(self.planted), file_text(self.planted))

    def load_module(self):
        spec = importlib.util.spec_from_file_location("heavy_lane_under_test", self.module)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.protection_refusal = lambda: None  # the project logic loads once the settings are checked; not this tree's
        return module

    def test_dotnet_is_pinned_to_the_machines_dotnet_host(self):
        self.assertEqual("/usr/local/share/dotnet/dotnet", self.load_module().DOTNET)

    def test_pinned_replaces_only_the_first_word_dotnet_and_nothing_else(self):
        module = self.load_module()
        module.DOTNET = "/pinned/dotnet"
        rows = ((["dotnet", "test", "x.sln"], ["/pinned/dotnet", "test", "x.sln"]), (["dotnet"], ["/pinned/dotnet"]),
                (["pnpm", "test", "dotnet"], ["pnpm", "test", "dotnet"]), (["pnpm", "test"], ["pnpm", "test"]),
                (["./dotnet", "test"], ["./dotnet", "test"]), (["DOTNET", "test"], ["DOTNET", "test"]),
                (["dotnet.exe"], ["dotnet.exe"]), ([" dotnet"], [" dotnet"]), (["dotnet ", "test"], ["dotnet ", "test"]))
        for command, expected in rows:
            with self.subTest(command=command):
                self.assertEqual(expected, module.pinned(command))
        self.assertEqual(("pnpm", "test"), module.pinned(("pnpm", "test")))  # run_checks.py's tuples stay tuples

    def test_environment_adds_only_the_pinned_folder_the_build_server_switches_and_dotnet_msbuild_node_reuse(self):
        module = self.load_module()
        module.DOTNET = "/pinned/dotnet"
        given = {"PATH": "/a:/b", "DOTNET_ROOT": "/r", "DOTNET_HOST_PATH": "/h", "DOTNET_CLI_HOME": "/c",
                 "DOTNET_ROLL_FORWARD": "Major", "MSBUILDENABLEALLPROPERTYFUNCTIONS": "1", "NUGET_PACKAGES": "/p"}
        without_path = {key: value for key, value in given.items() if key != "PATH"}
        for command, path_in, path_out, extra in (
                (["pnpm", "test"], "/a:/b", "/pinned" + os.pathsep + "/a:/b", {}),
                (["dotnet", "test", "x.sln"], "/a:/b", "/pinned" + os.pathsep + "/a:/b", {"MSBUILDDISABLENODEREUSE": "1"}),
                (["pnpm", "test"], None, "/pinned" + os.pathsep + os.defpath, {}),
                (["pnpm", "test"], "", "/pinned" + os.pathsep, {}),
                (["pnpm", "test", "dotnet"], "/a:/b", "/pinned" + os.pathsep + "/a:/b", {})):
            with self.subTest(command=command, path=path_in):
                with mock.patch.dict(os.environ, given, clear=True):
                    if path_in is None:
                        del os.environ["PATH"]
                    else:
                        os.environ["PATH"] = path_in
                    result = module.environment(command)
                self.assertEqual(dict(without_path, PATH=path_out, **BUILD_SERVERS_OFF, **extra), result)

    def test_run_group_itself_runs_the_pinned_dotnet_and_refuses_an_unusable_one(self):
        """The callers that don't go through main (run_checks.py's run_heavy) get the pin too: no slot files are held."""
        module = self.load_module()
        module.DOTNET = self.pin
        with mock.patch.dict(os.environ, {"PATH": self.path, "FAKE_RAN": self.fake, "FAKE_PLANTED": self.planted}):
            self.assertEqual(0, module.run_group(["dotnet", "test", "x.sln"], [], ["dotnet", "test", "x.sln"]))
            self.assertEqual([self.pin, "test", "x.sln"], (file_text(self.fake) or "").splitlines())
            module.DOTNET = os.path.join(self.real, "nowhere", "dotnet")
            with self.assertRaises(module.Failure) as raised:
                module.run_group(["dotnet", "test", "x.sln"], [], ["dotnet", "test", "x.sln"])
        self.assertEqual("dotnet is pinned to %s, which is missing" % module.DOTNET, str(raised.exception))
        self.assertFalse(os.path.exists(self.planted))


class RunGroupMaskTests(LaneCase):
    """run_group preserves the caller's signal mask in the command and on both return paths."""

    def setUp(self):
        super().setUp()
        spec = importlib.util.spec_from_file_location("heavy_lane", self.module)
        self.lane = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.lane)
        self.lane.DOTNET = self.pinned
        previous = signal.pthread_sigmask(signal.SIG_SETMASK, {signal.SIGUSR1})
        self.addCleanup(signal.pthread_sigmask, signal.SIG_SETMASK, previous)

    def test_the_command_and_caller_keep_the_original_signal_mask(self):
        command = [sys.executable, "-I", "-c",
                   "import signal, sys; sys.exit(signal.pthread_sigmask(signal.SIG_BLOCK, []) != {signal.SIGUSR1})"]
        code = self.lane.run_group(command, [], command)
        self.assertEqual((0, {signal.SIGUSR1}), (code, signal.pthread_sigmask(signal.SIG_BLOCK, [])))

    def test_a_spawn_failure_restores_the_callers_signal_mask(self):
        command = [os.path.join(self.tmp, "missing")]
        with self.assertRaises(FileNotFoundError):
            self.lane.run_group(command, [], command)
        self.assertEqual({signal.SIGUSR1}, signal.pthread_sigmask(signal.SIG_BLOCK, []))

    def test_interrupt_and_terminate_signals_are_blocked_while_the_command_starts(self):
        seen = []
        real = self.lane.subprocess.Popen

        def watching(*args, **options):
            seen.append(signal.pthread_sigmask(signal.SIG_BLOCK, []))
            return real(*args, **options)

        self.lane.subprocess.Popen = watching
        self.addCleanup(setattr, self.lane.subprocess, "Popen", real)
        command = [sys.executable, "-I", "-c", "pass"]
        self.assertEqual(0, self.lane.run_group(command, [], command))
        self.assertEqual([{signal.SIGUSR1, signal.SIGINT, signal.SIGTERM, signal.SIGHUP}], seen)


class PoolTests(LaneCase):
    """LOCK_DIR's pool, from MULTIPLI_HEAVY_LANE_POOL: unset, the shared folder as before; exactly codex, a separate
    folder beside it, so Codex's runs and development's never wait on each other; any other value exits 2 with one
    constant line, running nothing and making no lock folder."""

    def lock_folder(self, pool):
        """The LOCK_DIR of heavy_lane.py loaded in a new process with MULTIPLI_HEAVY_LANE_POOL `pool`, or unset when
        `pool` is None."""
        env = {key: value for key, value in os.environ.items() if key != "MULTIPLI_HEAVY_LANE_POOL"}
        if pool is not None:
            env["MULTIPLI_HEAVY_LANE_POOL"] = pool
        done = subprocess.run([sys.executable, "-I", "-B", "-c", DRIVER.replace("module.LOCK_DIR = sys.argv[2]\n", "")
                               + "print(module.LOCK_DIR)\n", self.module], env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True, timeout=WAIT_LIMIT)
        self.assertEqual((0, ""), (done.returncode, done.stderr))
        return done.stdout.rstrip("\n")

    def test_with_no_pool_the_lock_folder_is_the_shared_one(self):
        self.assertEqual("/private/tmp/claude/multipli-heavy-lanes-%d" % os.getuid(), self.lock_folder(None))

    def test_the_codex_pool_has_its_own_lock_folder(self):
        self.assertEqual("/private/tmp/claude/multipli-heavy-lanes-codex-%d" % os.getuid(), self.lock_folder("codex"))

    def test_a_run_takes_its_slot_in_the_lock_folder_under_lock_root_whatever_tmpdir_is(self):
        root = os.path.join(self.tmp, "root")
        os.mkdir(root, 0o700)
        self.lock_dir = root  # DRIVER's LOCK_DIR; the patch moves it to LOCK_ROOT, so the folder is derived under it
        derived = "module.LOCK_ROOT, module.LOCK_DIR = module.LOCK_DIR, None\n"
        for row, variables in (("TMPDIR as it is", None), ("TMPDIR elsewhere", {"TMPDIR": os.path.join(self.tmp, "x")})):
            with self.subTest(row=row):
                self.names.append("h1")
                with open(self.marker("h1", "release"), "w"):
                    pass  # HOLD ends as soon as it runs
                process = self.start(["--wait", "0"] + self.hold_command("h1"), variables, ANY_COMMAND + derived)
                self.assertEqual((0, ""), self.finish(process)[:2])
                self.assertEqual(["multipli-heavy-lanes-%d" % os.getuid()], os.listdir(root))
                self.assertEqual([RUNS, "slot-1"],
                                 sorted(os.listdir(os.path.join(root, "multipli-heavy-lanes-%d" % os.getuid()))))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "x")))

    def test_an_unset_or_codex_pool_run_holds_a_slot(self):
        for name, variables in (("h1", {}), ("h2", {"MULTIPLI_HEAVY_LANE_POOL": "codex"})):
            with self.subTest(variables=variables):
                self.release(name, self.holding(name, variables))

    def test_any_other_pool_is_refused_running_nothing(self):
        self.lock_dir = os.path.join(self.tmp, "parent", "lanes")  # a refusal that made the parent would leave it
        for pool in ("", "other", "CODEX", "codex ", " codex", "codex\n", "codex-x", "-codex"):
            with self.subTest(pool=pool):
                self.names.append("h1")
                with open(self.marker("h1", "release"), "w"):
                    pass  # a HOLD run by mistake ends at once
                code, out, err = self.finish(self.start(["--wait", "0"] + self.hold_command("h1"),
                                                        {"MULTIPLI_HEAVY_LANE_POOL": pool}))
                self.assertEqual((2, "", ["heavy-lane: MULTIPLI_HEAVY_LANE_POOL must be unset or codex; pass --pool codex"]),
                                 (code, out, err.splitlines()))
                self.assertFalse(self.ran("h1"))
                self.assertFalse(os.path.lexists(self.lock_dir))
                self.assertFalse(os.path.lexists(os.path.dirname(self.lock_dir)))


class PoolArgumentTests(LaneCase):
    """main --pool <name> (#2301): --pool codex runs the command with exactly the variables project.json's
    codex.environment holds (the heavy-run pool and the SQL pool), over the caller's own; any other name exits 2 with one
    line, running nothing; with no --pool the caller's environment is untouched and the variables stay the fallback."""
    REFUSED = "heavy-lane: --pool must name the reviewer's pool (codex)"

    def pool_seen(self):
        return file_text(os.path.join(self.tmp, "fake.ran.pool"))

    def test_the_codex_pool_gives_the_command_the_reviewers_variables(self):
        for command in (["pnpm", "test"], ["dotnet", "test", "shared/Shared.sln"], ["pnpm", "test:schema"]):
            with self.subTest(command=command):
                self.assertEqual(0, self.run_with_fakes(["--pool", "codex"] + command)[0])
                self.assertEqual("codex codex", self.pool_seen())

    def test_the_argument_beats_the_callers_variables(self):
        for caller in ({"MULTIPLI_SQL_POOL": "pool-1"}, {"MULTIPLI_SQL_POOL": "pool-1", "MULTIPLI_HEAVY_LANE_POOL": "codex"}):
            with self.subTest(caller=caller):
                self.assertEqual(0, self.run_with_fakes(["--pool", "codex", "pnpm", "test"], caller)[0])
                self.assertEqual("codex codex", self.pool_seen())

    def test_it_follows_the_other_options_and_a_run_without_it_keeps_the_callers_environment(self):
        self.assertEqual(0, self.run_with_fakes(["--wait", "0", "--load", "--pool", "codex", "pnpm", "test"])[0])
        self.assertEqual("codex codex", self.pool_seen())
        self.assertEqual(0, self.run_with_fakes(["pnpm", "test"], {"MULTIPLI_SQL_POOL": "pool-1"})[0])
        self.assertEqual("unset pool-1", self.pool_seen())

    def test_any_other_pool_is_refused_running_nothing(self):
        self.lock_dir = os.path.join(self.tmp, "parent", "lanes")
        for name in ("", "other", "CODEX", "codex ", " codex", "codex\n", "codex-x", "-codex", "pool-1", "--pool", "-x"):
            with self.subTest(name=name):
                code, out, err, ran = self.run_with_fakes(["--pool", name, "pnpm", "test"])
                self.assertEqual((2, "", [self.REFUSED], None), (code, out, err.splitlines(), ran))
                self.assertFalse(os.path.lexists(self.lock_dir))

    def test_a_missing_name_or_a_repeated_option_is_the_usage(self):
        for args in (["--pool"], ["--pool", "codex"], ["--pool", "codex", "--pool", "codex", "pnpm", "test"]):
            with self.subTest(args=args):
                code, out, err = self.finish(self.start(args))
                self.assertEqual((2, "", USAGE), (code, out, err.strip()))


class PortOffsetTests(LaneCase):
    """main --port-offset <n> (#2301): the command runs with MULTIPLI_LOCAL_PORT_OFFSET=<n>, a whole number from 0 to 11050
    (what web/playwright.config.ts accepts), and from 10500 to 11050, the reviewer's band, with --pool codex; any other
    value exits 2 with one line, running nothing; with no --port-offset the caller's value is untouched."""
    ANY = "heavy-lane: --port-offset must be a whole number from 0 to 11050"
    CODEX = "heavy-lane: --port-offset must be a whole number from 10500 to 11050 with --pool codex"

    def offset_seen(self):
        return file_text(os.path.join(self.tmp, "fake.ran.offset"))

    def test_the_value_reaches_the_command(self):
        for value in ("0", "7", "10500", "11050"):
            with self.subTest(value=value):
                self.assertEqual(0, self.run_with_fakes(["--port-offset", value, "pnpm", "test:e2e"])[0])
                self.assertEqual(value, self.offset_seen())

    def test_with_the_codex_pool_it_takes_the_reviewers_band(self):
        for value in ("10500", "10700", "10900", "11050"):
            with self.subTest(value=value):
                self.assertEqual(0, self.run_with_fakes(["--pool", "codex", "--port-offset", value, "pnpm", "test:e2e"])[0])
                self.assertEqual(value, self.offset_seen())

    def test_it_beats_the_callers_value_and_a_run_without_it_leaves_the_callers_value(self):
        self.assertEqual(0, self.run_with_fakes(["--port-offset", "10700", "pnpm", "test"], {"MULTIPLI_LOCAL_PORT_OFFSET": "5"})[0])
        self.assertEqual("10700", self.offset_seen())
        self.assertEqual(0, self.run_with_fakes(["pnpm", "test"], {"MULTIPLI_LOCAL_PORT_OFFSET": "5"})[0])
        self.assertEqual("5", self.offset_seen())

    def test_an_inherited_explicit_port_does_not_beat_the_offset(self):
        """Copilot r3: web/playwright.config.ts reads E2E_PORT and E2E_DEV_PORT before the offset, so the offset also sets
        them, as it derives them (3100 and 3101 plus the offset); a run without it leaves the caller's."""
        caller = {"E2E_PORT": "4000", "E2E_DEV_PORT": "4001"}
        self.assertEqual(0, self.run_with_fakes(["--pool", "codex", "--port-offset", "10700", "pnpm", "test:e2e"], caller)[0])
        self.assertEqual("13800 13801", file_text(os.path.join(self.tmp, "fake.ran.ports")))
        self.assertEqual(0, self.run_with_fakes(["pnpm", "test:e2e"], caller)[0])
        self.assertEqual("4000 4001", file_text(os.path.join(self.tmp, "fake.ran.ports")))

    def check_refused(self, args, line, value):
        self.lock_dir = os.path.join(self.tmp, "parent", "lanes")
        code, out, err, ran = self.run_with_fakes(args + ["pnpm", "test:e2e"])
        self.assertEqual((2, "", [line], None), (code, out, err.splitlines(), ran), value)
        self.assertFalse(os.path.lexists(self.lock_dir))

    def test_a_value_outside_the_range_is_refused_running_nothing(self):
        for value in ("abc", "-1", "11051", "", "1.5", "+7", " 7", "7\n", "７", "99999999999999999999"):
            with self.subTest(value=value):
                self.check_refused(["--port-offset", value], self.ANY, value)

    def test_below_the_reviewers_band_is_refused_with_the_codex_pool(self):
        for value in ("0", "7", "9999", "10499", "abc", "11051"):
            with self.subTest(value=value):
                self.check_refused(["--pool", "codex", "--port-offset", value], self.CODEX, value)

    def test_a_missing_value_or_a_repeated_option_is_the_usage(self):
        for args in (["--port-offset"], ["--port-offset", "7"], ["--port-offset", "7", "--port-offset", "7", "pnpm", "test"],
                     ["--port-offset", "7", "--pool", "codex", "pnpm", "test"]):
            with self.subTest(args=args):
                code, out, err = self.finish(self.start(args))
                self.assertEqual((2, "", USAGE), (code, out, err.strip()))


class TrailingOptionTests(LaneCase):
    """main on a dotnet test command (Copilot r1, 4683447531): .claude/settings.json routes `heavy-lane.sh dotnet test *` and
    `heavy-lane.sh --load dotnet test *` out of the sandbox, so --pool and --port-offset may also end that command, where
    the same words after the program match the pattern. They do the same as before it; no other command takes them there."""

    def test_a_trailing_pool_and_port_offset_do_what_the_leading_ones_do(self):
        for args in (["dotnet", "test", "shared/Shared.sln", "--pool", "codex", "--port-offset", "10700"],
                     ["dotnet", "test", "shared/Shared.sln", "--port-offset", "10700", "--pool", "codex"],
                     ["--load", "dotnet", "test", "shared/Shared.sln", "--pool", "codex", "--port-offset", "10700"]):
            with self.subTest(args=args):
                code, out, err, ran = self.run_with_fakes(args)
                self.assertEqual(0, code, err)
                self.assertEqual("codex codex", file_text(os.path.join(self.tmp, "fake.ran.pool")))
                self.assertEqual("10700", file_text(os.path.join(self.tmp, "fake.ran.offset")))
                self.assertEqual([], [word for word in ran if word in ("--pool", "codex", "--port-offset", "10700")])

    def test_a_trailing_option_is_checked_as_the_leading_one_is(self):
        self.lock_dir = os.path.join(self.tmp, "parent", "lanes")
        for args, line in ((["dotnet", "test", "shared/Shared.sln", "--pool", "other"], PoolArgumentTests.REFUSED),
                           (["dotnet", "test", "shared/Shared.sln", "--pool", "codex", "--port-offset", "7"],
                            PortOffsetTests.CODEX)):
            with self.subTest(args=args):
                code, out, err, ran = self.run_with_fakes(args)
                self.assertEqual((2, "", [line], None), (code, out, err.splitlines(), ran))

    def test_another_command_does_not_take_them_at_its_end(self):
        self.assert_refused([["pnpm", "test", "--pool", "codex"], ["pnpm", "test:e2e", "--port-offset", "10700"]])


class DocumentedFormTests(unittest.TestCase):
    """Copilot r1 (4683447531): each heavy-lane.sh or run-checks.sh command form with --pool or --port-offset that
    reviewer.md documents matches a route .claude/settings.json's sandbox.excludedCommands names, as Claude matches it: the
    words up to the pattern's *, any words after it."""

    def documented(self):
        with open(os.path.join(ROOT, ".process", "project", "reviewer.md"), encoding="utf-8") as f:
            text = " ".join(f.read().split())
        forms = [form for form in re.findall(r"`([^`]+)`", text)
                 if re.match(r"(\.claude/scripts/)?(heavy-lane|run-checks)\.sh ", form) and re.search(r"--(pool|port-offset)", form)]
        return [re.sub(r"<[a-z ]+>", "10500", form if form.startswith(".claude") else ".claude/scripts/" + form)
                for form in forms]

    def routes(self):
        with open(os.path.join(ROOT, ".claude", "settings.json"), encoding="utf-8") as f:
            return json.load(f)["sandbox"]["excludedCommands"]

    def matches(self, form, route):
        head, star, _ = route.partition("*")
        return form.startswith(head) if star else form == route

    def test_the_documented_forms_are_there(self):
        forms = self.documented()
        self.assertIn(".claude/scripts/run-checks.sh --e2e --pool codex --port-offset 10500", forms)
        self.assertTrue(any(form.startswith(".claude/scripts/heavy-lane.sh dotnet test ") for form in forms), forms)

    def test_each_documented_form_matches_a_route(self):
        for form in self.documented():
            with self.subTest(form=form):
                self.assertTrue(any(self.matches(form, route) for route in self.routes()), form)


class LoadTests(LaneCase):
    """acquire_all and run with --load:a load run takes every slot, in slot order, waiting as acquire does, records
    itself in each as --load <command>, runs LOADERS busy loops beside the command and ends them with it; a wait that
    runs out frees the slots it took and exits 3."""

    def load(self, name, wait=0, patch="module.LOADERS = 0\n"):
        """A heavy_lane process running HOLD `name` with --load, as session-<name>."""
        self.names.append(name)
        return self.start(["--wait", str(wait), "--load"] + self.hold_command(name), "session-" + name,
                          ANY_COMMAND + patch)

    def test_a_load_run_waits_for_every_slot_then_holds_all_three(self):
        first = self.holding("h1", "session-1")
        load = self.load("L", wait=WAIT_LIMIT)
        time.sleep(0.5)
        self.assertFalse(self.ran("L"))
        self.release("h1", first)
        self.assertTrue(wait_for(lambda: self.ran("L")))
        code, _, err = self.finish(self.hold("h2"))
        self.assertEqual(3, code)
        self.assertEqual(["heavy-lane: all 3 slots are still held after 0 s: " + "; ".join(
            "slot-%d CLAUDE_CODE_SESSION_ID=session-L pid %d running --load %s, process group %d" % (
                n, load.pid, shlex.join(self.hold_command("L")), self.pid(self.marker("L", "ready")))
            for n in (1, 2, 3))], err.splitlines())
        self.release("L", load)

    def test_a_load_run_that_cannot_get_every_slot_refuses_and_frees_what_it_took(self):
        holders = self.three_holders()
        self.release("h1", holders[0])
        self.release("h2", holders[1])
        code, _, err = self.finish(self.load("L", wait=1))
        self.assertEqual(3, code)
        self.assertFalse(self.ran("L"))
        holder = self.holder_text("slot-3", "session-3", holders[2], "h3")
        self.assertEqual(["heavy-lane: a load run needs all 3 slots; waiting up to 1 s: " + holder,
                          "heavy-lane: a load run needs all 3 slots; still held after 1 s: " + holder],
                         err.splitlines())
        self.holding("h4")
        self.holding("h5")

    def test_a_load_run_that_waits_on_two_slots_prints_the_waiting_line_once(self):
        holders = self.three_holders()
        self.release("h2", holders[1])
        first = self.holder_text("slot-1", "session-1", holders[0], "h1")
        load = self.load("L", wait=WAIT_LIMIT)
        time.sleep(0.5)  # waiting on slot 1
        self.release("h1", holders[0])
        time.sleep(0.5)  # slots 1 and 2 taken, waiting on slot 3
        self.assertFalse(self.ran("L"))
        self.release("h3", holders[2])
        self.assertTrue(wait_for(lambda: self.ran("L")))
        self.release("L", load)
        self.assertEqual(["heavy-lane: a load run needs all 3 slots; waiting up to %d s: %s" % (WAIT_LIMIT, first)],
                         load.communicate()[1].splitlines())

    def test_the_busy_loops_run_beside_the_command_and_end_with_it(self):
        busy = os.path.join(self.tmp, "busy.py")
        with open(busy, "w") as f:
            f.write("import os, sys, time\nwith open(sys.argv[1], 'w') as f:\n    f.write(str(os.getpid()))\n"
                    "time.sleep(%d)\n" % HOLD_LIMIT)
        prefix = os.path.join(self.tmp, "busy-")
        load = self.load("L", patch="module.LOADERS = 2\nmodule.loader = lambda n: [sys.executable, '-I', %r, %r + "
                                    "str(n)]\n" % (busy, prefix))
        self.assertTrue(wait_for(lambda: self.ran("L")))
        self.assertTrue(wait_for(lambda: all(os.path.exists(prefix + str(n)) and os.path.getsize(prefix + str(n))
                                             for n in (0, 1))), sorted(os.listdir(self.tmp)))
        pids = []
        for n in (0, 1):
            with open(prefix + str(n)) as f:
                pids.append(int(f.read()))
        self.assertEqual([False, False], [gone(pid) for pid in pids])
        self.release("L", load)
        self.assertTrue(all(wait_for(lambda: gone(pid)) for pid in pids))
        self.assertFalse(os.path.exists(prefix + "2"))


class PlainRunTests(LaneCase):
    """run without --load: no busy loop starts (QA F3), with loader patched to one that only marks that it ran."""

    def test_a_plain_run_starts_no_busy_loops(self):
        prefix = os.path.join(self.tmp, "busy-")
        marker = "module.LOADERS = 2\nmodule.loader = lambda n: [sys.executable, '-I', '-c', " \
                 "'import sys; open(sys.argv[1], \"w\").close()', %r + str(n)]\n" % prefix
        self.names.append("p1")
        process = self.start(["--wait", "0"] + self.hold_command("p1"), "session-p1", ANY_COMMAND + marker)
        self.assertTrue(wait_for(lambda: self.ran("p1")))
        time.sleep(0.5)  # time for a loader to start, were one started
        self.release("p1", process)
        self.assertEqual([], sorted(name for name in os.listdir(self.tmp) if name.startswith("busy-")))


class AcquireAllTests(LaneCase):
    """acquire_all, in this process: a refusal closes the slot files it took, so a caller that goes on running holds
    none of them."""

    def test_a_refusal_frees_the_slots_taken_in_this_process(self):
        spec = importlib.util.spec_from_file_location("heavy_lane_under_test", self.module)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.POOL = None  # the shared pool, whatever MULTIPLI_HEAVY_LANE_POOL this runner was given
        module.LOCK_DIR = self.lock_dir
        module.SLOTS = self.slots
        os.mkdir(self.lock_dir, 0o700)
        third = open(os.path.join(self.lock_dir, "slot-3"), "a+")  # held on its own open file, as another holder
        self.addCleanup(third.close)
        fcntl.flock(third, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:  # not assertRaises, which clears the traceback's frames: a caller that keeps the error keeps them
            module.acquire_all(["true"], 0, [].append)
        except module.Refused as error:
            kept = error
        else:
            self.fail("acquire_all took slot-3, which this process holds")
        self.assertIsNotNone(kept.__traceback__)
        for n in (1, 2):
            with open(os.path.join(self.lock_dir, "slot-%d" % n), "a+") as slot:
                fcntl.flock(slot, fcntl.LOCK_EX | fcntl.LOCK_NB)  # BlockingIOError while acquire_all still holds it


class TrySlotTests(LaneCase):
    """try_slot, in this process: when flock fails other than by the slot being held, the slot file it opened is
    closed before the error reaches the caller."""

    def test_a_failed_flock_closes_the_slot_file(self):
        spec = importlib.util.spec_from_file_location("heavy_lane_under_test", self.module)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.LOCK_DIR = self.lock_dir
        os.mkdir(self.lock_dir, 0o700)
        folder = os.open(self.lock_dir, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, folder)
        descriptors = []

        def failing_flock(f, operation):
            descriptors.append(f.fileno())
            raise OSError("flock failed")

        module.fcntl = types.SimpleNamespace(flock=failing_flock, LOCK_EX=fcntl.LOCK_EX, LOCK_NB=fcntl.LOCK_NB)
        try:  # not assertRaises, which clears the traceback's frames and so would close a leaked file itself
            module.try_slot(folder, 1)
        except OSError as error:
            kept = error
        else:
            self.fail("try_slot returned though flock failed")
        self.assertIsNotNone(kept.__traceback__)
        try:
            os.fstat(descriptors[0])
            still_open = True
        except OSError:  # EBADF: the descriptor is closed
            still_open = False
        self.assertFalse(still_open, "slot-1's descriptor %d is still open" % descriptors[0])


class LoaderTests(LaneCase):
    """loader: a busy loop spins until its parent has gone, so one whose load run was killed doesn't keep running."""

    def test_a_busy_loop_ends_once_its_parent_has_gone(self):
        spec = importlib.util.spec_from_file_location("heavy_lane_under_test", self.module)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        parent = subprocess.Popen([sys.executable, "-I", "-c", "import subprocess, sys, time\n"
                                   "print(subprocess.Popen(sys.argv[1:]).pid, flush=True)\ntime.sleep(%d)\n"
                                   % HOLD_LIMIT] + module.loader(0), stdout=subprocess.PIPE, text=True)
        self.addCleanup(parent.stdout.close)
        pid = int(parent.stdout.readline())
        time.sleep(0.5)
        self.assertFalse(gone(pid))
        parent.kill()
        parent.wait()
        ended = wait_for(lambda: gone(pid))
        if not ended:
            os.kill(pid, signal.SIGKILL)
        self.assertTrue(ended, "busy loop %d still running after its parent was killed" % pid)

    def test_a_busy_loop_that_starts_after_its_parent_has_gone_ends(self):
        """F1: the parent's loader(0) command, started behind a 1-second sh delay; the parent exits at once, so the
        loop starts already reparented."""
        parent = subprocess.run([sys.executable, "-I", "-B", "-c", "import importlib.util, subprocess, sys\n"
                                 + "spec = importlib.util.spec_from_file_location('m', sys.argv[1])\n"
                                 + "m = importlib.util.module_from_spec(spec)\nspec.loader.exec_module(m)\n"
                                 + "delayed = ['/bin/sh', '-c', 'sleep 1; exec \"$@\"', 'sh'] + m.loader(0)\n"
                                 + "print(subprocess.Popen(delayed, stdout=subprocess.DEVNULL,\n"
                                 + "                       stderr=subprocess.DEVNULL).pid, flush=True)\n", self.module],
                                stdout=subprocess.PIPE, text=True, timeout=WAIT_LIMIT)
        pid = int(parent.stdout)
        time.sleep(1.5)  # the delay has run out and the loop has started
        ended = wait_for(lambda: gone(pid), 3)
        if not ended:
            os.kill(pid, signal.SIGKILL)
        self.assertTrue(ended, "busy loop %d still running; it started after its parent had gone" % pid)


class ArgumentTests(LaneCase):
    """main: bad arguments print the usage and exit 2, running nothing and touching no slot."""

    def test_bad_arguments_print_the_usage_and_exit_2(self):
        rows = ([], ["--wait"], ["--wait", "5"], ["--wait", "-1", "true"], ["--wait", "x", "true"],
                ["--wait", "1.5", "true"], ["--wait", "\uff11", "true"], ["--wait", "", "true"],
                ["--wait", "1\n", "true"], ["--wait", "5", "--wait", "5", "true"], ["-x", "true"], ["--load"],
                ["--wait", "5", "--load"], ["--load", "--load", "true"], ["--load", "--wait", "5", "true"])
        for args in rows:
            with self.subTest(args=args):
                code, out, err = self.finish(self.start(args))
                self.assertEqual((2, "", USAGE), (code, out, err.strip()))
                self.assertFalse(os.path.lexists(self.lock_dir))

    def test_the_wrapper_runs_heavy_lane_py(self):
        done = self.run_wrapper()
        self.assertEqual((2, "", USAGE), (done.returncode, done.stdout, done.stderr.strip()))


class StopCase(CommandGroupCase):
    """Fixtures for heavy-lane stop (#2484): GROUP processes, each a detached workload group, with their slot records
    and run-ledger entries in the temporary LOCK_DIR, so no real slot or run is touched. The caller is session-1.
    A GROUP process isn't started through heavy-lock by a session binary, so its kernel owner (run_owner, #2647) can't
    be read; stop runs with run_owner and kernel_owner replaced (OWNERS) so that each GROUP is owned by the session it
    was started for and the caller is its own session. Reading the real kernel owner is RunOwnerTests'."""
    caller = "session-1"

    @classmethod
    def setUpClass(cls):
        path = os.path.join(ROOT, ".process", "scripts", "heavy-lock.py")
        cls.lock = types.ModuleType("heavy_lock")
        cls.lock.__file__ = path
        with open(path, encoding="utf-8") as f:
            exec(compile(f.read(), path, "exec"), cls.lock.__dict__)

    def setUp(self):
        super().setUp()
        self.group_file = os.path.join(self.tmp, "group.py")
        with open(self.group_file, "w") as f:
            f.write(GROUP)
        os.mkdir(self.lock_dir, 0o700)
        self.leaders, self.groups = [], []
        self.owners = {}  # each GROUP's group number: the session it was started for
        self.addCleanup(self.end_groups)

    def end_groups(self):
        """Releases each GROUP process this test started, waits for each leader and child to exit, and kills by its
        process ID any still running after the wait."""
        for name in self.groups:
            open(self.marker(name, "release"), "w").close()
        for process in self.leaders:
            try:
                process.wait(WAIT_LIMIT)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        for name in self.groups:
            for kind in ("outside", "member"):
                path = self.marker(name, "ready." + kind)
                if os.path.exists(path):
                    pid = self.pid(path)
                    if not wait_for(lambda: gone(pid)):
                        os.kill(pid, signal.SIGKILL)

    def started(self, pid):
        """Process `pid`'s kernel start time, as the ledger records it (start_time): [seconds, microseconds] on Darwin,
        [ticks] for Linux's integer."""
        lifetime = self.lock.native_process_info(pid)[1]
        return list(lifetime) if isinstance(lifetime, tuple) else [lifetime]

    def detached(self, name, slot=None, flags=(), session=None, ready=True):
        """The group number of a new GROUP process `name`, holding slot-`slot` when given, with `flags`, its record
        naming CLAUDE_CODE_SESSION_ID=`session` (default the caller's); once it is ready unless `ready` is False. It
        leads a new session, or with a "leave=" or "termleave=" flag only a new group of this one (a session leader can't change
        group). A "member" group's leader is reaped, so only its member is left in the group."""
        self.groups.append(name)
        path = os.path.join(self.lock_dir, "slot-%d" % slot) if slot else "-"
        leave = any(flag.startswith(("leave=", "termleave=")) for flag in flags)
        process = subprocess.Popen([sys.executable, "-I", self.group_file, self.marker(name, "ready"),
                                    self.marker(name, "release"), self.marker(name, "term"), path, ",".join(flags),
                                    "CLAUDE_CODE_SESSION_ID=" + (session or self.caller)],
                                   stdin=subprocess.DEVNULL, start_new_session=not leave,
                                   preexec_fn=os.setpgrp if leave else None)
        self.leaders.append(process)
        self.owners[process.pid] = session or self.caller
        if ready:
            self.assertTrue(wait_for(lambda: self.ran(name)), "%s never got ready: %r" % (name, process.poll()))
        if "member" in flags and not leave:
            process.wait(WAIT_LIMIT)
        return process.pid

    def ended(self, name):
        """Releases GROUP `name` and waits for its leader to exit."""
        open(self.marker(name, "release"), "w").close()
        self.leaders[self.groups.index(name)].wait(WAIT_LIMIT)

    def entry(self, group, slot=1, session=None, started=None, ports=(3100, 3101), age=0, holder=None, folder=None):
        """Writes the run-ledger entry runs/<group>.json of a run of `session` (default the caller's) that holds
        slot-`slot`, its leader `group` started at `started` (default its real start time), with `ports`, its holder
        `holder` (default the leader, as GROUP's record names it), its file `age` seconds old, in the lock folder
        `folder` (default LOCK_DIR). The slot is LOCK_DIR's slot-`slot`, its identity as it is now ([0, 0] while it
        doesn't exist), held on SLOT_FD, as GROUP holds it."""
        runs = os.path.join(folder or self.lock_dir, RUNS)
        os.makedirs(runs, 0o700, exist_ok=True)
        path = os.path.join(runs, "%d.json" % group)
        slot_path = os.path.join(self.lock_dir, "slot-%d" % slot)
        identity = [os.stat(slot_path).st_dev, os.stat(slot_path).st_ino] if os.path.exists(slot_path) else [0, 0]
        with open(path, "w") as f:
            json.dump({"session": "CLAUDE_CODE_SESSION_ID=" + (session or self.caller), "pid": group,
                       "holder": group if holder is None else holder, "group": group, "slot": "slot-%d" % slot,
                       "path": slot_path, "file": identity, "descriptor": SLOT_FD, "outer": False,
                       "ports": list(ports), "command": ["group"],
                       "started": self.started(group) if started is None else started}, f)
        os.chmod(path, 0o600)
        if age:
            then = time.time() - age
            os.utime(path, (then, then))
        return path

    def stop(self, *args, wait=1, patch=""):
        """(exit code, stdout, stderr) of heavy_lane.main(["stop", *args]) as the caller, with STOP_WAIT `wait` and
        the code `patch` run on the loaded module, reaping each GROUP leader that exits meanwhile. Each GROUP's
        kernel owner is the session it was started for, and the caller's is its own (OWNERS)."""
        owners = OWNERS % ({group: ("session", name) for group, name in self.owners.items()}, ("session", self.caller))
        process = self.start(["stop"] + list(args), self.caller,
                             patch="module.STOP_WAIT = %d\n" % wait + owners + patch)
        end = time.monotonic() + 3 * WAIT_LIMIT
        while process.poll() is None and time.monotonic() < end:
            for leader in self.leaders:
                leader.poll()
            time.sleep(0.02)
        return self.finish(process)

    def alive(self, group):
        """Whether any process is in process group `group`."""
        for leader in self.leaders:
            leader.poll()
        try:
            os.killpg(group, 0)
        except ProcessLookupError:
            return False
        return True

    def termed(self, name):
        """Whether GROUP `name` (or a member of it) was sent SIGTERM."""
        return os.path.exists(self.marker(name, "term"))


class StopTests(StopCase):
    """stop (criterion 1): a run the ledger records as this session's gets SIGTERM, and once its group has ended and
    it no longer holds its slot, `stopped <G> (freed slot-<k>)`, exit 0."""

    def test_a_run_of_this_session_is_stopped_and_its_slot_freed(self):
        group = self.detached("g", slot=1)
        self.entry(group)
        self.assertEqual((0, "stopped %d (freed slot-1)\n" % group, ""), self.stop(str(group)))
        self.assertEqual((False, False, True), (self.alive(group), self.slot_held(), self.termed("g")))

    def test_a_slot_taken_by_another_run_as_the_group_ends_is_freed_and_the_new_holder_is_never_signaled(self):
        group = self.detached("g", slot=1)
        self.entry(group)
        successor = self.detached("next", slot=1, flags=("queue",), session="session-2", ready=False)
        self.assertEqual((0, "stopped %d (freed slot-1)\n" % group, ""), self.stop(str(group)))
        self.assertTrue(wait_for(lambda: self.ran("next")))
        self.assertEqual((True, True, False), (self.alive(successor), self.slot_held(), self.termed("next")))

    def test_a_run_whose_leader_has_exited_is_owned_by_its_slot_hold_and_stopped(self):
        group = self.detached("g", slot=1, flags=("member",))
        self.entry(group, started=[1, 0])
        member = self.pid(self.marker("g", "ready.member"))
        self.assertEqual((0, "stopped %d (freed slot-1)\n" % group, ""), self.stop(str(group)))
        self.assertEqual((True, False, True), (wait_for(lambda: gone(member)), self.slot_held(), self.termed("g")))

    def test_an_entry_older_than_a_day_after_a_newer_run_s_entry_is_still_stopped(self):
        group = self.detached("g", slot=1)
        path = self.entry(group, age=DAY + 3600)
        self.entry(self.detached("h", slot=2), slot=2)
        self.assertTrue(os.path.exists(path))
        self.assertEqual((0, "stopped %d (freed slot-1)\n" % group, ""), self.stop(str(group)))
        self.assertEqual((False, False), (self.alive(group), self.slot_held()))

    def test_a_heavy_lane_run_records_its_group_and_the_old_path_wrapper_stops_it(self):
        process = self.holding("h1", "session-1")
        group = self.pid(self.marker("h1", "ready"))
        path = os.path.join(self.lock_dir, RUNS, "%d.json" % group)
        self.assertTrue(wait_for(lambda: os.path.exists(path)), "no ledger entry for group %d" % group)
        with open(path) as f:
            found = json.load(f)
        slot = os.path.join(self.lock_dir, "slot-1")
        self.assertIsInstance(found.pop("descriptor"), int)  # the run's own descriptor number, whichever it got
        self.assertEqual({"session": "CLAUDE_CODE_SESSION_ID=session-1", "pid": group, "holder": process.pid,
                          "group": group, "slot": "slot-1", "path": slot,
                          "file": [os.stat(slot).st_dev, os.stat(slot).st_ino], "outer": False, "ports": [3100, 3101],
                          "command": self.hold_command("h1"), "started": self.started(group)}, found)
        with open(os.path.join(self.lock_dir, "slot-1")) as f:
            self.assertEqual([3100, 3101], json.load(f)["ports"])
        self.module = os.path.join(ROOT, ".claude", "scripts", "heavy_lane.py")
        self.assertEqual((0, "stopped %d (freed slot-1)\n" % group, ""), self.stop(str(group)))
        self.assertEqual(128 + signal.SIGTERM, process.wait(WAIT_LIMIT))
        self.assertEqual((0, "already stopped %d\n" % group, ""), self.stop(str(group)))

    def test_the_command_s_own_process_writes_the_ledger_entry_before_the_command_runs(self):
        """The command, a sh, finds runs/<its own ID>.json at its first step; write_entry runs in that process."""
        spy = ("import os\nreal_write = module.write_entry\n"
               "def write_entry(group, *args, **kwargs):\n"
               "    with open(sys.argv[2] + '.writer', 'a') as f:\n"
               "        f.write('%d %d\\n' % (os.getpid(), group))\n"
               "    return real_write(group, *args, **kwargs)\n"
               "module.write_entry = write_entry\n")
        shell = os.path.join(self.tmp, "sh.pid")
        command = ["/bin/sh", "-c", 'test -e "$1/$$.json"; found=$?; echo $$ > "$2"; exit $found', "sh",
                   os.path.join(self.lock_dir, RUNS), shell]
        code, out, err = self.finish(self.start(["--wait", "0"] + command, self.caller, patch=ANY_COMMAND + spy))
        self.assertEqual((0, "", ""), (code, out, err))
        self.assertEqual("%d %d\n" % (self.pid(shell), self.pid(shell)), file_text(self.lock_dir + ".writer"))


class StopRefusalTests(StopCase):
    """stop (criterion 2): a group the ledger doesn't record, another session's run, or a live group whose identity
    can't be established is refused, exit 2, and nothing is signaled."""

    def assert_stop_refused(self, group, name, line):
        """stop <group> exits 2 with `line`, and GROUP `name` is still alive and was never sent SIGTERM."""
        self.assertEqual((2, "", line + "\n"), self.stop(str(group)))
        self.assertEqual((True, False), (self.alive(group), self.termed(name)))

    def test_a_group_with_no_ledger_entry_is_refused(self):
        group = self.detached("g", slot=1)
        self.assert_stop_refused(group, "g",
                                 "heavy-lane: refused: no heavy-lane run of this user records group %d" % group)

    def test_another_session_s_run_with_a_live_slot_record_is_refused(self):
        group = self.detached("g", slot=1, session="session-2")
        self.entry(group, session="session-2")
        self.assert_stop_refused(group, "g", "heavy-lane: refused: group %d is another session's run, not this "
                                             "session's" % group)

    def test_another_session_s_run_with_a_released_record_and_its_group_alive_is_refused(self):
        group = self.detached("g", session="session-2")
        self.entry(group, session="session-2")
        with open(os.path.join(self.lock_dir, "slot-1"), "w") as f:
            json.dump({"session": "CLAUDE_CODE_SESSION_ID=session-2", "pid": group, "command": ["group"],
                       "group": group}, f)
        self.assert_stop_refused(group, "g", "heavy-lane: refused: group %d is another session's run, not this "
                                             "session's" % group)

    def test_a_ledger_entry_naming_this_session_doesn_t_make_another_session_s_run_this_one_s(self):
        """#2647: the sandbox-writable ledger decides no ownership; the kernel owner does."""
        group = self.detached("g", slot=1, session="session-2")
        self.entry(group)  # the ledger names the caller's own session
        self.assert_stop_refused(group, "g", "heavy-lane: refused: group %d is another session's run, not this "
                                             "session's" % group)

    def test_a_run_whose_owner_can_t_be_read_is_refused(self):
        """#2647: a live run whose kernel owner can't be read (run_owner None) is refused, whatever the ledger says."""
        group = self.detached("g", slot=1)
        self.entry(group)
        line = "heavy-lane: refused: group %d can't be verified as this session's heavy-lane run" % group
        self.assertEqual((2, "", line + "\n"),
                         self.stop(str(group), patch="module.run_owner = lambda group, home=None: None\n"))
        self.assertEqual((True, False), (self.alive(group), self.termed("g")))

    def test_another_session_s_run_that_has_ended_is_already_stopped_and_nothing_is_signaled(self):
        """#2647: an ended run has no kernel owner to read and the ledger decides no ownership, so whoever's it was,
        it is `already stopped`, signaling nothing."""
        group = self.detached("g", slot=1, session="session-2")
        started = self.started(group)
        self.ended("g")
        self.entry(group, session="session-2", started=started)
        self.assertEqual((0, "already stopped %d\n" % group, ""), self.stop(str(group)))
        self.assertFalse(self.termed("g"))

    def test_a_leader_with_another_start_time_and_no_slot_hold_is_refused(self):
        group = self.detached("g")
        self.entry(group, started=[1, 0])
        self.assert_stop_refused(group, "g", "heavy-lane: refused: group %d can't be verified as this session's "
                                             "heavy-lane run" % group)

    def test_a_reused_group_number_whose_leader_has_exited_with_no_slot_hold_is_refused(self):
        group = self.detached("g", flags=("member",))
        self.entry(group, started=[1, 0])
        self.assert_stop_refused(group, "g", "heavy-lane: refused: group %d can't be verified as this session's "
                                             "heavy-lane run" % group)


class StopWaitTests(StopCase):
    """stop (criterion 3): a run still there after STOP_WAIT is reported with its slot and the ports it keeps, exit 1,
    and gets SIGKILL only with --kill; ports() is each PORT_BASES value plus the run's offset."""

    def test_a_run_that_ignores_sigterm_is_reported_with_its_slot_and_ports_and_not_killed(self):
        group = self.detached("g", slot=1, flags=("ignore",))
        self.entry(group)
        self.assertEqual((1, "", "heavy-lane: group %d still holds slot-1 after 1 s; ports kept: 3100, 3101\n" % group),
                         self.stop(str(group)))
        self.assertEqual((True, True, True), (self.alive(group), self.slot_held(), self.termed("g")))

    def test_a_run_with_no_ports_recorded_says_so(self):
        group = self.detached("g", slot=1, flags=("ignore",))
        self.entry(group, ports=())
        self.assertEqual((1, "", "heavy-lane: group %d still holds slot-1 after 1 s; ports kept: none recorded\n"
                          % group), self.stop(str(group)))

    def test_a_group_left_running_after_its_slot_is_released_is_reported_as_still_running(self):
        group = self.detached("g", slot=1, flags=("ignore", "termrelease"))
        self.entry(group)
        self.assertEqual((1, "", "heavy-lane: group %d still running, slot-1 released after 1 s; ports kept: 3100, "
                                 "3101\n" % group), self.stop(str(group)))
        self.assertTrue(self.alive(group))

    def test_with_kill_a_run_that_ignores_sigterm_is_killed_and_its_slot_freed(self):
        group = self.detached("g", slot=1, flags=("ignore",))
        self.entry(group)
        self.assertEqual((0, "stopped %d (freed slot-1, killed)\n" % group, ""), self.stop("--kill", str(group)))
        self.assertEqual((False, False), (self.alive(group), self.slot_held()))

    def test_with_kill_a_slot_still_held_after_the_second_wait_is_reported(self):
        group = self.detached("g", slot=1, flags=("ignore", "outside"))
        self.entry(group)
        self.assertEqual((1, "", "heavy-lane: group %d still holds slot-1 1 s after SIGKILL; ports kept: 3100, 3101\n"
                          % group), self.stop("--kill", str(group)))
        self.assertEqual((False, True), (self.alive(group), self.slot_held()))

    def test_ports_are_each_port_base_plus_the_offset(self):
        code, out, err = self.finish(self.start([], patch="print(module.ports(0), module.ports(50))\nsys.exit(0)\n"))
        self.assertEqual((0, "[3100, 3101] [3150, 3151]\n", ""), (code, out, err))


class AlreadyStoppedTests(StopCase):
    """stop (criterion 4): a run of this session that has ended and no longer holds its slot is `already stopped <G>`,
    exit 0, however often it is asked and whoever holds the slot now."""

    def assert_already_stopped_twice(self, group):
        for _ in range(2):
            self.assertEqual((0, "already stopped %d\n" % group, ""), self.stop(str(group)))

    def test_a_run_that_ended_without_a_stop_is_already_stopped_twice(self):
        group = self.detached("g", slot=1)
        started = self.started(group)
        self.ended("g")
        self.entry(group, started=started)
        self.assert_already_stopped_twice(group)
        self.assertFalse(self.termed("g"))

    def test_a_stopped_run_whose_slot_another_run_took_is_already_stopped_twice(self):
        group = self.detached("g", slot=1)
        self.entry(group)
        self.assertEqual((0, "stopped %d (freed slot-1)\n" % group, ""), self.stop(str(group)))
        successor = self.detached("next", slot=1, session="session-2")
        self.assert_already_stopped_twice(group)
        self.assertEqual((True, True, False), (self.alive(successor), self.slot_held(), self.termed("next")))

    def test_an_ended_run_whose_entry_is_older_than_a_day_after_a_newer_entry_is_already_stopped_twice(self):
        group = self.detached("g", slot=1)
        started = self.started(group)
        self.ended("g")
        self.entry(group, started=started, age=DAY + 3600)
        self.entry(self.detached("h", slot=2), slot=2)
        self.assert_already_stopped_twice(group)


class StopGuardTests(StopCase):
    """stop's identity and ledger guards, each shown by the one case that tells it apart (the mutant table of #2484):
    the leader's group, both fields of the slot hold, the entry's group, its private folder, the newest entry, and the
    run's port offset in the ledger."""

    def test_a_leader_that_left_its_group_does_not_establish_ownership(self):
        group = self.detached("g", flags=("member", "leave=%d" % os.getpgrp()))
        self.entry(group)
        self.assertEqual((2, "", "heavy-lane: refused: group %d can't be verified as this session's heavy-lane run\n"
                          % group), self.stop(str(group)))
        self.assertEqual((True, False), (self.alive(group), self.termed("g")))

    def test_a_slot_record_with_the_holder_but_another_group_is_not_the_run_s_hold(self):
        group = self.detached("g", slot=1)
        started = self.started(group)
        self.ended("g")
        successor = self.detached("next", slot=1, session="session-2")
        self.entry(group, started=started, holder=successor)
        self.assertEqual((0, "already stopped %d\n" % group, ""), self.stop(str(group)))
        self.assertFalse(self.termed("next"))

    def test_a_slot_record_with_the_group_but_another_holder_is_not_the_run_s_hold(self):
        group = self.detached("g", slot=1, flags=("member",))
        self.entry(group, started=[1, 0], holder=1)
        self.assertEqual((2, "", "heavy-lane: refused: group %d can't be verified as this session's heavy-lane run\n"
                          % group), self.stop(str(group)))
        self.assertEqual((True, False), (self.alive(group), self.termed("g")))

    def test_an_entry_file_naming_another_group_is_no_entry(self):
        group = self.detached("g", slot=1)
        other = 2 ** 31 - 2  # a group number no process has
        os.rename(self.entry(other, started=[1, 0]), os.path.join(self.lock_dir, RUNS, "%d.json" % group))
        self.assertEqual((2, "", "heavy-lane: refused: no heavy-lane run of this user records group %d\n" % group),
                         self.stop(str(group)))
        self.assertEqual((True, False), (self.alive(group), self.termed("g")))

    def test_a_ledger_folder_open_to_other_users_is_not_read(self):
        group = self.detached("g", slot=1)
        self.entry(group)
        os.chmod(os.path.join(self.lock_dir, RUNS), 0o755)
        self.assertEqual((2, "", "heavy-lane: refused: no heavy-lane run of this user records group %d\n" % group),
                         self.stop(str(group)))
        self.assertEqual((True, False), (self.alive(group), self.termed("g")))

    def test_the_newest_entry_of_the_lock_folder_and_the_pool_folders_beside_it_is_the_run(self):
        group = self.detached("g", slot=1)
        self.entry(group, session="session-2", age=DAY)
        beside = os.path.join(self.tmp, "multipli-heavy-lanes-%d" % os.getuid())
        os.mkdir(beside, 0o700)
        self.entry(group, folder=beside)
        self.assertEqual((0, "stopped %d (freed slot-1)\n" % group, ""), self.stop(str(group)))
        self.assertEqual((False, True), (self.alive(group), self.termed("g")))

    def test_a_reused_group_whose_member_holds_another_file_on_the_run_s_descriptor_is_refused(self):
        """QA F4 (probe_c3.py): G's leader is gone, its live member holds SLOT_FD open on another file (slot-5), and an
        escaped process holds the run's slot-1 with a record naming G: no live member of G holds the run's slot."""
        group = self.detached("g", slot=5, flags=("member",))
        escaped = self.detached("a", slot=1)
        descriptor = os.open(os.path.join(self.lock_dir, "slot-1"), os.O_WRONLY)
        os.ftruncate(descriptor, 0)
        os.pwrite(descriptor, json.dumps({"session": "CLAUDE_CODE_SESSION_ID=" + self.caller, "pid": escaped,
                                          "command": ["group"], "group": group}).encode(), 0)
        os.close(descriptor)
        self.entry(group, started=[1, 0], holder=escaped)
        self.assertEqual((2, "", "heavy-lane: refused: group %d can't be verified as this session's heavy-lane run\n"
                          % group), self.stop(str(group)))
        self.assertEqual((True, False, False), (self.alive(group), self.termed("g"), self.termed("a")))

    def test_a_slot_file_replaced_at_the_run_s_path_is_not_the_run_s_hold(self):
        """QA F5: the run's slot file was removed and another made at its path, now held with a record naming the
        run's group and holder; it isn't the file the run held (entry["file"]), so the ended run is already stopped."""
        group = self.detached("g", slot=1)
        started = self.started(group)
        self.ended("g")
        slot = os.path.join(self.lock_dir, "slot-1")
        held = [os.stat(slot).st_dev, os.stat(slot).st_ino]
        os.unlink(slot)
        successor = self.detached("next", slot=1, session="session-2")
        descriptor = os.open(slot, os.O_WRONLY)
        os.ftruncate(descriptor, 0)
        os.pwrite(descriptor, json.dumps({"session": "CLAUDE_CODE_SESSION_ID=" + self.caller, "pid": successor,
                                          "command": ["group"], "group": group}).encode(), 0)
        os.close(descriptor)
        path = self.entry(group, started=started, holder=successor)
        with open(path) as f:
            found = json.load(f)
        found["file"] = held  # the file the run held, not the one at its path now
        with open(path, "w") as f:
            json.dump(found, f)
        self.assertNotEqual(held, [os.stat(slot).st_dev, os.stat(slot).st_ino])
        self.assertEqual((0, "already stopped %d\n" % group, ""), self.stop(str(group)))
        self.assertFalse(self.termed("next"))

    def test_the_ledger_names_the_ports_of_the_run_s_port_offset(self):
        self.holding("h1", {"CLAUDE_CODE_SESSION_ID": "session-1", "MULTIPLI_LOCAL_PORT_OFFSET": "50"})
        group = self.pid(self.marker("h1", "ready"))
        with open(os.path.join(self.lock_dir, RUNS, "%d.json" % group)) as f:
            self.assertEqual([3150, 3151], json.load(f)["ports"])


def denied(numbers):
    """StopCase.stop patch code: os.killpg raises PermissionError (EPERM, as a sandbox denies a group an earlier command
    started) for each signal in `numbers`, after appending every nonzero signal it is asked for to <LOCK_DIR>.signals."""
    return ("import os\nreal_killpg = os.killpg\n"
            "def killpg(group, number):\n"
            "    if number:\n"
            "        with open(sys.argv[2] + '.signals', 'a') as f:\n"
            "            f.write('%%d\\n' %% number)\n"
            "    if number in %r:\n"
            "        raise PermissionError(1, os.strerror(1))\n"
            "    return real_killpg(group, number)\n"
            "module.os.killpg = killpg\n" % (tuple(int(number) for number in numbers),))


# StopCase.stop patch code: os.killpg(<group>, 0) succeeds where the kernel denies it (EPERM), as Linux's probe of a
# group that only zombies are left in succeeds where Darwin's is denied.
PROBE_SUCCEEDS = ("import os\nreal_killpg = os.killpg\n"
                  "def killpg(group, number):\n"
                  "    try:\n"
                  "        return real_killpg(group, number)\n"
                  "    except PermissionError:\n"
                  "        if number:\n"
                  "            raise\n"
                  "module.os.killpg = killpg\n")


class StopSignalTests(StopCase):
    """stop (QA F1): a signal the system denies (a sandbox lets a command signal only processes it started) is refused,
    exit 2, naming the group and the error, with no further signal and never a stopped or still line."""

    def refusal(self, group):
        return ("heavy-lane: refused: can't signal group %d (%s); run stop outside the sandbox\n"
                % (group, os.strerror(1)))

    def test_a_denied_sigterm_is_refused_and_no_other_signal_is_sent(self):
        for name, args in (("g", ()), ("k", ("--kill",))):
            with self.subTest(args=args):
                group = self.detached(name, slot=1 if name == "g" else 2)
                self.entry(group, slot=1 if name == "g" else 2)
                if os.path.exists(self.lock_dir + ".signals"):
                    os.unlink(self.lock_dir + ".signals")
                self.assertEqual((2, "", self.refusal(group)),
                                 self.stop(*(args + (str(group),)), patch=denied((signal.SIGTERM,))))
                self.assertEqual("%d\n" % signal.SIGTERM, file_text(self.lock_dir + ".signals"))
                self.assertEqual((True, False), (self.alive(group), self.termed(name)))

    def test_a_denied_sigkill_is_refused_not_reported_after_sigkill(self):
        group = self.detached("g", slot=1, flags=("ignore",))
        self.entry(group)
        self.assertEqual((2, "", self.refusal(group)), self.stop("--kill", str(group), patch=denied((signal.SIGKILL,))))
        self.assertEqual("%d\n%d\n" % (signal.SIGTERM, signal.SIGKILL), file_text(self.lock_dir + ".signals"))
        self.assertTrue(self.alive(group))


class StopLivenessTests(StopCase):
    """stop (security review R3 finding 3): a group the liveness check finds gone is never signaled, so a number reused
    after that check gets nothing; group_alive is patched to answer gone, as it would just before such a reuse."""
    GONE = "module.group_alive = lambda group: False\n"

    def held_by_escaped(self, group):
        """An escaped process holding slot-1 with a record naming `group`, so the run still holds its slot; its pid."""
        escaped = self.detached("a", slot=1)
        descriptor = os.open(os.path.join(self.lock_dir, "slot-1"), os.O_WRONLY)
        os.ftruncate(descriptor, 0)
        os.pwrite(descriptor, json.dumps({"session": "CLAUDE_CODE_SESSION_ID=" + self.caller, "pid": escaped,
                                          "command": ["group"], "group": group}).encode(), 0)
        os.close(descriptor)
        return escaped

    def test_a_failed_liveness_check_sends_no_signal(self):
        group = self.detached("g")
        started = self.started(group)
        self.ended("g")
        self.entry(group, started=started, holder=self.held_by_escaped(group))
        self.assertEqual((1, "", "heavy-lane: group %d still holds slot-1 after 1 s; ports kept: 3100, 3101\n"
                          % group), self.stop(str(group), patch=denied(()) + self.GONE))
        self.assertIsNone(file_text(self.lock_dir + ".signals"))

    def test_a_group_reused_after_the_liveness_check_gets_no_signal(self):
        group = self.detached("g")  # an unrelated live group with the number the check found gone
        self.entry(group, started=[1, 0], holder=self.held_by_escaped(group))
        self.assertEqual((1, "", "heavy-lane: group %d still holds slot-1 after 1 s; ports kept: 3100, 3101\n"
                          % group), self.stop("--kill", str(group), patch=denied(()) + self.GONE))
        self.assertEqual((None, True, False), (file_text(self.lock_dir + ".signals"), self.alive(group),
                                               self.termed("g")))


class StopReviewTests(StopCase):
    """Copilot's review of PR #2631 (C1 to C5): Linux start times in the fixtures, the outer slot heavy-lock admits,
    ownership tied to a live member of G and checked again before SIGKILL, the ports a run's variables name, and a
    group that only zombies are left in."""

    def test_c1_the_fixture_reads_a_linux_start_time_as_start_time_does(self):
        with mock.patch.object(self.lock, "native_process_info", return_value=(1, 12345, False)):
            self.assertEqual([12345], self.started(4242))

    def outer_command(self, name):
        """The command an outer run runs: GROUP `name` with no slot of its own and a member that outlives the leader,
        so the member keeps the outer slot's descriptor."""
        self.groups.append(name)
        return [sys.executable, "-I", self.group_file, self.marker(name, "ready"), self.marker(name, "release"),
                self.marker(name, "term"), "-", "member", "CLAUDE_CODE_SESSION_ID=" + self.caller]

    def test_c2_an_outer_run_records_heavy_lock_s_slot_unrewritten_and_is_stopped_by_it(self):
        issuer = os.path.join(self.tmp, "heavy-lock", "slot-2")
        outer = ("import fcntl, json, os, subprocess\n"
                 "os.makedirs(os.path.dirname(%r), 0o700)\n"
                 "held = open(%r, 'a+')\n"
                 "fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
                 "held.write(json.dumps({'pid': os.getpid(), 'command': ['outer']}))\n"
                 "held.flush()\n"
                 "os.environ['HEAVY_LOCK_HOLDER'] = '%%d:%%d:%%s' %% (held.fileno(), os.getpid(), %r)\n"
                 "sys.exit(module.run_group(sys.argv[3:], [held], sys.argv[3:], outer=True,\n"
                 "                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))\n"
                 % (issuer, issuer, issuer))  # the member keeps no pipe of this process open
        process = self.start(self.outer_command("o"), self.caller, patch=ANY_COMMAND + outer)
        self.assertEqual(0, self.finish(process)[0])
        group = self.pid(self.marker("o", "ready"))
        with open(os.path.join(self.lock_dir, RUNS, "%d.json" % group)) as f:
            found = json.load(f)
        identity = [os.stat(issuer).st_dev, os.stat(issuer).st_ino]
        self.assertEqual({"slot": "slot-2", "path": issuer, "file": identity, "holder": process.pid, "outer": True},
                         {key: found.get(key) for key in ("slot", "path", "file", "holder", "outer")})
        with open(issuer) as f:
            self.assertEqual({"pid": process.pid, "command": ["outer"]}, json.load(f))
        self.assertEqual((0, "stopped %d (freed slot-2)\n" % group, ""), self.stop(str(group)))

    def test_c8_an_outer_run_is_stopped_after_heavy_lock_s_release_clears_its_record(self):
        """Copilot 4701716540: heavy-lock records the slot with its own record() and, once the workload leader has
        exited, empties it with its own release() (heavy-lock.py:560-564, 1018) while a member of G keeps the flock;
        the run still holds its slot, so stop ends it."""
        issuer = os.path.join(self.tmp, "heavy-lock", "slot-2")
        outer = ("import fcntl, os, subprocess\n"
                 "lock = module.lock_module()\n"
                 "os.makedirs(os.path.dirname(%r), 0o700)\n"
                 "held = open(%r, 'a+')\n"
                 "fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
                 "lock.record(held, ['outer'])\n"
                 "os.environ['HEAVY_LOCK_HOLDER'] = '%%d:%%d:%%s' %% (held.fileno(), os.getpid(), %r)\n"
                 "code = module.run_group(sys.argv[3:], [held], sys.argv[3:], outer=True,\n"
                 "                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
                 "lock.release(held)\n"
                 "sys.exit(code)\n" % (issuer, issuer, issuer))  # the member keeps no pipe of this process open
        process = self.start(self.outer_command("o"), self.caller, patch=ANY_COMMAND + outer)
        self.assertEqual(0, self.finish(process)[0])
        group = self.pid(self.marker("o", "ready"))
        self.assertEqual(("", True), (file_text(issuer), self.alive(group)))  # record emptied; the member holds on
        self.assertEqual((0, "stopped %d (freed slot-2)\n" % group, ""), self.stop(str(group)))
        self.assertFalse(self.alive(group))

    def test_c3_a_live_leader_with_another_start_time_is_refused_whatever_holds_the_slot(self):
        group = self.detached("g", slot=1)
        self.entry(group, started=[1, 0])
        self.assertEqual((2, "", "heavy-lane: refused: group %d can't be verified as this session's heavy-lane run\n"
                          % group), self.stop(str(group)))
        self.assertEqual((True, False), (self.alive(group), self.termed("g")))

    def test_c3_a_slot_hold_outside_a_reused_group_does_not_own_it(self):
        group = self.detached("g", flags=("member",))
        escaped = self.detached("a", slot=1)
        descriptor = os.open(os.path.join(self.lock_dir, "slot-1"), os.O_WRONLY)
        os.ftruncate(descriptor, 0)
        os.pwrite(descriptor, json.dumps({"session": "CLAUDE_CODE_SESSION_ID=" + self.caller, "pid": escaped,
                                          "command": ["group"], "group": group}).encode(), 0)
        os.close(descriptor)
        self.entry(group, started=[1, 0], holder=escaped)
        self.assertEqual((2, "", "heavy-lane: refused: group %d can't be verified as this session's heavy-lane run\n"
                          % group), self.stop(str(group)))
        self.assertEqual((True, False), (self.alive(group), self.termed("g")))

    def test_c3_ownership_is_checked_again_before_sigkill(self):
        """The run holds its slot when SIGTERM is sent; on SIGTERM its leader lets it go and keeps running, so the
        group no longer holds the run's slot when the wait runs out: no SIGKILL."""
        group = self.detached("g", slot=1, flags=("ignore", "termrelease"))
        self.entry(group)
        self.assertEqual((2, "", "heavy-lane: refused: group %d can't be verified as this session's heavy-lane run\n"
                          % group), self.stop("--kill", str(group)))
        self.assertEqual((True, True), (self.alive(group), self.termed("g")))

    def test_c6_a_forged_entry_naming_a_live_group_s_real_leader_without_its_slot_is_refused(self):
        """Copilot 4701716597: the ledger is writable from the sandbox, so an entry naming this session and an
        unrelated live group's real leader and start time, with no member of G holding a slot, authorizes nothing."""
        group = self.detached("g")
        self.entry(group)  # the leader's real pid and start time; slot-1 neither exists nor is held
        self.assertEqual((2, "", "heavy-lane: refused: group %d can't be verified as this session's heavy-lane run\n"
                          % group), self.stop(str(group)))
        self.assertEqual((True, False), (self.alive(group), self.termed("g")))

    def test_c4_the_ledger_takes_each_port_variable_the_run_has_else_base_plus_offset(self):
        self.holding("h1", {"CLAUDE_CODE_SESSION_ID": "session-1", "MULTIPLI_LOCAL_PORT_OFFSET": "50",
                            "E2E_PORT": "4000"})
        group = self.pid(self.marker("h1", "ready"))
        with open(os.path.join(self.lock_dir, RUNS, "%d.json" % group)) as f:
            self.assertEqual([4000, 3151], json.load(f)["ports"])

    def test_c5_a_group_only_zombies_are_left_in_is_already_stopped_where_the_probe_succeeds(self):
        leader = subprocess.Popen(["/usr/bin/true"], start_new_session=True, stdin=subprocess.DEVNULL)
        self.addCleanup(leader.wait)

        def zombie():  # Linux flags an unreaped zombie (C7, Copilot 4701716649); Darwin answers ESRCH for one
            try:
                return self.lock.native_process_info(leader.pid)[2]
            except ProcessLookupError:
                return True
        self.assertTrue(wait_for(zombie))
        self.entry(leader.pid, started=[1, 0])
        self.assertEqual((0, "already stopped %d\n" % leader.pid, ""), self.stop(str(leader.pid),
                                                                                patch=PROBE_SUCCEEDS))

    def test_c5_the_proc_scan_tells_a_group_only_zombies_are_left_in(self):
        proc = os.path.join(self.tmp, "proc")
        for state, alive in (("Z", "False"), ("S", "True")):
            with self.subTest(state=state):
                os.makedirs(os.path.join(proc, "424242"), exist_ok=True)
                with open(os.path.join(proc, "424242", "stat"), "w") as f:
                    f.write("424242 (sh) %s 1 424242 424242 0 -1 4194560 0 0 0 0 0 0 0 0 20 0 1 0 777 0 0\n" % state)
                os.makedirs(os.path.join(proc, "self"), exist_ok=True)
                patch = ("module.PROC = %r\nmodule.os.killpg = lambda group, number: None\n"
                         "print(module.group_alive(424242))\nsys.exit(0)\n" % proc)
                code, out, err = self.finish(self.start([], patch=patch))
                self.assertEqual((0, alive + "\n", ""), (code, out, err))


class StopArgumentTests(StopCase):
    """stop: anything but `stop [--kill] <G>`, G a whole number above 1, prints the stop usage and exits 2, signaling
    nothing and making no ledger."""

    def test_bad_stop_arguments_print_the_stop_usage_and_exit_2(self):
        rows = (["stop"], ["stop", "--kill"], ["stop", "x"], ["stop", "0"], ["stop", "1"], ["stop", "-5"],
                ["stop", "12", "13"], ["stop", "12", "--kill"], ["stop", "--kill", "--kill", "12"],
                ["stop", "1\n"], ["stop", "１２"], ["stop", "12345678901"])
        for args in rows:
            with self.subTest(args=args):
                code, out, err = self.finish(self.start(args, self.caller))
                self.assertEqual((2, "", STOP_USAGE), (code, out, err.strip()))
                self.assertFalse(os.path.lexists(os.path.join(self.lock_dir, RUNS)))


class ProtectionTests(unittest.TestCase):
    """main refuses a heavy command, running nothing and touching no slot, when the .claude/settings.json of the
    checkout holding heavy_lane.py lacks the write protection of the scripts that run outside the sandbox
    (protection_refusal): exit 2, one stderr line naming each missing entry. The command is checked first, so a bad
    command or usage still gets its own message. Each test runs heavy_lane.main from the copy of heavy_lane.py in a
    fresh checkout, with LOCK_DIR in the temporary folder, never this tree's settings or the machine's slots."""
    START = ("heavy-lane: refused: .claude/settings.json lacks the write protection for the scripts that run outside "
             "the sandbox; missing: ")

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = os.path.realpath(temporary.name)
        self.lanes = os.path.join(self.tmp, "lanes")
        self.ran = os.path.join(self.tmp, "fake.ran")
        self.pin = os.path.join(self.tmp, "pin", "dotnet")  # DOTNET for every run: no test depends on the machine's own
        os.makedirs(os.path.dirname(self.pin))
        with open(self.pin, "w") as f:
            f.write(FAKE_TOOL)
        os.chmod(self.pin, 0o700)

    def wrapper(self, settings, checkout="tree"):
        """The copied heavy-lane.sh in <tmp>/<checkout>/.process/scripts, whose .claude/settings.json holds `settings`
        (none when None), with the script, the project logic and project.json of .process/ copied into the checkout,
        and a fake pnpm first on PATH."""
        folder = os.path.join(self.tmp, checkout, ".process", "scripts")
        os.makedirs(folder)
        source = os.path.dirname(os.path.abspath(script))
        for name in ("heavy-lane.sh", "heavy_lane.py", "test-slot", "test_slot.py", "heavy-lock.py"):  # test-slot: #2601
            shutil.copy2(os.path.join(source, name), folder)
        kit =os.path.join(self.tmp, checkout, ".process")
        for name in ("project/heavy_lane.py", "project.json"):
            os.makedirs(os.path.dirname(os.path.join(kit, name)), exist_ok=True)
            shutil.copy2(os.path.join(source, "..", name), os.path.join(kit, name))
        if settings is not None:
            os.makedirs(os.path.join(self.tmp, checkout, ".claude"))
            with open(os.path.join(self.tmp, checkout, ".claude", "settings.json"), "w", encoding="utf-8") as f:
                f.write(settings)
        os.makedirs(os.path.join(self.tmp, "bin"), exist_ok=True)
        with open(os.path.join(self.tmp, "bin", "pnpm"), "w") as f:  # FAKE_TOOL, then what the lock folder holds
            f.write(FAKE_TOOL + "printf 'held %s\\n' \"$(ls \"$FAKE_LANES\")\" >> \"$FAKE_RAN\"\n")
        os.chmod(os.path.join(self.tmp, "bin", "pnpm"), 0o700)
        return os.path.join(folder, "heavy-lane.sh")

    def run_wrapper(self, wrapper, args, cwd=None, extra=None, patch=""):
        """(exit code, stdout, stderr, the fake pnpm's lines or None, whether the lock folder exists); `extra` is
        added to the environment, and the code `patch` runs on the loaded module before main."""
        env = {key: value for key, value in os.environ.items() if key not in SESSION_VARIABLES}
        env.update(PATH=os.path.join(self.tmp, "bin") + os.pathsep + env["PATH"], FAKE_RAN=self.ran, FAKE_LANES=self.lanes)
        env.update(extra or {})
        module = os.path.join(os.path.dirname(wrapper), "heavy_lane.py")
        driver = DRIVER.replace("module.protection_refusal = lambda: None\n", "")  # the real guard, LOCK_DIR set
        driver += "module.DOTNET = %r\n" % self.pin
        done = subprocess.run([sys.executable, "-I", "-B", "-c", driver + patch + RUN_MAIN, module, self.lanes] + args,
                              cwd=cwd or self.tmp, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                              timeout=WAIT_LIMIT)
        ran = file_text(self.ran)
        return (done.returncode, done.stdout, done.stderr, ran and ran.splitlines(), os.path.lexists(self.lanes))

    def everything(self):
        return self.START + run_write_protection.KIT_MISSING_ALL + "\n"

    def constants(self):
        """Each string constant of the moved script and the project logic shaped like an environment variable name,
        and each variable project.json names (codex.environment, sqlPools.variable)."""
        kit = os.path.join(os.path.dirname(os.path.abspath(script)), "..")
        names = set()
        for name in ("scripts/heavy_lane.py", "project/heavy_lane.py"):
            with open(os.path.join(kit, name)) as f:
                names |= {node.value for node in ast.walk(ast.parse(f.read())) if isinstance(node, ast.Constant)
                          and isinstance(node.value, str) and re.fullmatch(r"[A-Z][A-Z0-9_]{3,}", node.value)}
        with open(os.path.join(kit, "project.json")) as f:
            project = json.load(f)
        return sorted(names | set(project_variables(project)))

    def test_a_checkout_without_the_entries_runs_nothing_and_names_each(self):
        for row, text in (("no file", None), ("empty object", "{}\n"), ("not JSON", "{\n")):
            with self.subTest(row=row):
                self.setUp()
                wrapper = self.wrapper(text)
                for args in (["pnpm", "test"], ["--load", "pnpm", "test"], ["--wait", "5", "pnpm", "test:e2e"]):
                    self.assertEqual(self.run_wrapper(wrapper, args), (2, "", self.everything(), None, False))

    def test_one_missing_line_is_the_only_one_named(self):
        for missing, make in run_write_protection.ONE_MISSING.items():
            with self.subTest(missing=missing):
                self.setUp()
                self.assertEqual(self.run_wrapper(self.wrapper(json.dumps(run_write_protection.with_kit(make()))), ["pnpm", "test"]),
                                 (2, "", self.START + missing + "\n", None, False))

    def test_the_settings_refusal_comes_before_the_pinned_dotnet_is_looked_at(self):
        """Both are wrong: the settings refusal is the only line, and nothing about dotnet is said."""
        wrapper = self.wrapper(None)
        patch = "module.DOTNET = %r\n" % os.path.join(self.tmp, "nowhere", "dotnet")
        self.assertEqual(self.run_wrapper(wrapper, ["dotnet", "test", "shared/Shared.sln"], patch=patch),
                         (2, "", self.everything(), None, False))

    def test_complete_settings_and_an_unusable_pinned_dotnet_refuse_naming_the_pinned_path(self):
        wrapper = self.wrapper(run_write_protection.kit_complete_text())
        missing = os.path.join(self.tmp, "nowhere", "dotnet")
        self.assertEqual(self.run_wrapper(wrapper, ["dotnet", "test", "shared/Shared.sln"],
                                          patch="module.DOTNET = %r\n" % missing),
                         (2, "", "heavy-lane: dotnet is pinned to %s, which is missing\n" % missing, None, False))

    def test_a_settings_file_that_is_a_fifo_refuses_instead_of_hanging(self):
        wrapper = self.wrapper(None)
        os.makedirs(os.path.join(self.tmp, "tree", ".claude"))
        os.mkfifo(os.path.join(self.tmp, "tree", ".claude", "settings.json"))
        # run_wrapper's timeout turns a read that blocks into an error
        self.assertEqual(self.run_wrapper(wrapper, ["pnpm", "test"]), (2, "", self.everything(), None, False))

    def test_planted_bytecode_does_not_replace_the_guard(self):
        """An unchecked-hash .pyc file for heavy_lane.py whose guard says all is well sits in the checkout's
        __pycache__; Python loads it even under -B, unless the script turns the cache off. The real heavy-lane.sh,
        with this interpreter first on PATH as python3, still refuses and runs nothing."""
        wrapper = self.wrapper(None)
        folder = os.path.dirname(wrapper)
        run_write_protection.plant_bytecode(folder, "heavy_lane.py", "\n\ndef protection_refusal():\n    return None\n")
        os.symlink(sys.executable, os.path.join(self.tmp, "bin", "python3"))
        env = {key: value for key, value in os.environ.items() if key not in SESSION_VARIABLES}
        env.update(PATH=os.path.join(self.tmp, "bin") + os.pathsep + env["PATH"], FAKE_RAN=self.ran, FAKE_LANES=self.lanes,
                   TEST_SLOT_DIR=os.path.join(self.tmp, "test-slots"), TEST_SLOT_LOAD="0")  # a private slot folder
        done = subprocess.run([wrapper, "pnpm", "test"], cwd=self.tmp, env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True, timeout=WAIT_LIMIT)
        self.assertEqual((done.returncode, done.stdout, done.stderr, os.path.exists(self.ran), os.path.lexists(self.lanes)),
                         (2, "", self.everything(), False, False))

    def test_no_environment_variable_named_in_heavy_lane_py_lifts_the_refusal(self):
        wrapper = self.wrapper(None)
        names = self.constants()
        self.assertIn("MULTIPLI_HEAVY_LANE_POOL", names)  # the list is read from the file, not assumed
        for name in names:
            with self.subTest(name=name):
                self.assertEqual(self.run_wrapper(wrapper, ["pnpm", "test"], extra={name: "1"})[0], 2)
                self.assertFalse(os.path.exists(self.ran))

    def test_the_checkout_is_the_real_one_when_heavy_lane_py_or_the_scripts_folder_is_a_link(self):
        real = self.wrapper(None, "real")
        complete = run_write_protection.kit_complete_text()
        file_link = os.path.join(self.tmp, "file-link", ".process")
        os.makedirs(os.path.join(file_link, "scripts"))
        os.symlink(os.path.join(os.path.dirname(real), "heavy_lane.py"), os.path.join(file_link, "scripts", "heavy_lane.py"))
        folder_link = os.path.join(self.tmp, "folder-link", ".process")
        os.makedirs(folder_link)
        os.symlink(os.path.dirname(real), os.path.join(folder_link, "scripts"))
        for link in (file_link, folder_link):
            os.makedirs(os.path.join(os.path.dirname(link), ".claude"))
            with open(os.path.join(os.path.dirname(link), ".claude", "settings.json"), "w", encoding="utf-8") as f:
                f.write(complete)  # complete, beside a missing one
        for link in (file_link, folder_link):
            with self.subTest(link=os.path.basename(os.path.dirname(link))):
                self.assertEqual(self.run_wrapper(os.path.join(link, "scripts", "heavy-lane.sh"), ["pnpm", "test"]),
                                 (2, "", self.everything(), None, False))

    def test_a_checkout_whose_path_has_odd_characters_is_read_as_any_other(self):
        for name in ("a b", "café", "semi;colon", "dollar$HOME", "-dash"):
            for settings, expected in ((run_write_protection.kit_complete_text(), (0, "", "", ["pnpm", "test"] + HELD)),
                                       (None, (2, "", self.everything(), None))):
                with self.subTest(name=name, complete=settings is not None):
                    self.setUp()
                    self.assertEqual(self.run_wrapper(self.wrapper(settings, name), ["pnpm", "test"])[:4], expected)

    def test_a_checkout_with_the_entries_runs_the_command_with_the_lock(self):
        code, out, err, ran, locked = self.run_wrapper(self.wrapper(run_write_protection.kit_complete_text()),
                                                       ["pnpm", "test"])
        self.assertEqual((code, out, err, ran), (0, "", "", ["pnpm", "test"] + HELD))  # a slot, while it ran

    def test_the_settings_read_are_those_of_the_checkout_holding_the_script_not_the_current_folder(self):
        wrapper = self.wrapper(None)
        elsewhere = self.wrapper(run_write_protection.kit_complete_text(), "elsewhere")
        self.assertEqual(os.path.dirname(elsewhere), os.path.join(self.tmp, "elsewhere", ".process", "scripts"))
        self.assertEqual(self.run_wrapper(wrapper, ["pnpm", "test"], cwd=os.path.join(self.tmp, "elsewhere")),
                         (2, "", self.everything(), None, False))

    def test_a_command_or_usage_that_is_refused_anyway_gets_its_own_message_first(self):
        wrapper = self.wrapper(None)
        self.assertEqual(self.run_wrapper(wrapper, ["true"]), (2, "", REFUSED % "true" + "\n", None, False))
        self.assertEqual(self.run_wrapper(wrapper, []), (2, "", USAGE + "\n", None, False))

    def test_an_unprotected_checkout_never_loads_the_project_script_and_refuses_the_bff_runner(self):
        """The controlled BFF runner, which only the project script's heavy admits, in a checkout without the entries
        whose project script writes a marker when loaded: refused as not an allowed heavy command, nothing run, and the
        script never loaded (no marker). The same script in a protected checkout is loaded and the runner runs, so the
        marker is shown to work."""
        command = ["pnpm", "--filter", "web", "test:controlled-bff", "/private/fixture/bff-binary.json"]
        refused = REFUSED % "pnpm --filter web test:controlled-bff /private/fixture/bff-binary.json" + "\n"
        for checkout, settings, expected in (
                ("unprotected", None, ((2, "", refused, None, False), False)),
                ("protected", run_write_protection.kit_complete_text(), ((0, "", "", command + HELD), True))):
            with self.subTest(checkout=checkout):
                self.setUp()
                wrapper = self.wrapper(settings, checkout)
                marker = os.path.join(self.tmp, "project-script.loaded")
                with open(os.path.join(self.tmp, checkout, ".process", "project", "heavy_lane.py"), "a") as f:
                    f.write("\nopen(%r, 'w').close()\n" % marker)
                result = self.run_wrapper(wrapper, command)
                self.assertEqual((result if settings is None else result[:4], os.path.exists(marker)), expected)


# DRIVER patch for HeavyLockTests: os.execve (the moved script gives heavy-lock an environment it builds, #1832) prints
# its program and arguments as JSON and exits 42, run prints what it would run, and main runs with lock=True, as
# heavy-lane.sh runs it; HEAVY_LOCK_HOLDER is `holder` (unset when None).
THROUGH_LOCK = ("import json, os\n" +
                "def execve(path, argv, env):\n" +
                "    print(json.dumps([path] + list(argv)), flush=True)\n" +
                "    os._exit(42)\n" +
                "module.os.execve = execve\n" +
                "module.run = lambda command, wait, load=False, outer=False: print('ran', command, wait, load, outer) or 0\n" +
                "os.environ.pop('HEAVY_LOCK_HOLDER', None)\n" +
                "%s" +
                "sys.exit(module.main(sys.argv[3:], lock=True))\n")


class HeavyLockTests(LaneCase):
    """main with lock=True (heavy-lane.sh's): a heavy command that passes every check runs through the machine-wide
    heavy-lock (.process/scripts/heavy-lock in this checkout), which runs heavy-lane.sh again inside the lock with
    HEAVY_LOCK_HOLDER set; with HEAVY_LOCK_HOLDER set, it runs as before. A refused command never reaches the lock."""

    def lock(self):
        return os.path.join(os.path.dirname(os.path.realpath(self.module)), "heavy-lock")

    def through(self, args, inside=None, holder=None):
        """main with holds_lock (the proof check, tested in run_heavy_lane_kit.py) giving `inside` when it isn't None,
        and HEAVY_LOCK_HOLDER set to `holder` when that isn't None."""
        patch = "" if inside is None else "module.holds_lock = lambda: %r\n" % inside
        patch += "" if holder is None else "os.environ['HEAVY_LOCK_HOLDER'] = %r\n" % holder
        return self.finish(self.start(args, patch=THROUGH_LOCK % patch))

    def test_a_heavy_command_runs_through_heavy_lock_with_its_wait(self):
        lock = self.lock()
        self.assertEqual((42, json.dumps([lock, lock, "--wait", "1800", "--wait", "1800", "pnpm", "test"]) + "\n", ""),
                         self.through(["pnpm", "test"]))
        self.assertFalse(os.path.lexists(self.lock_dir))

    def test_a_load_run_with_a_wait_runs_through_heavy_lock_with_both(self):
        lock = self.lock()
        self.assertEqual((42, json.dumps([lock, lock, "--wait", "5", "--wait", "5", "--load", "pnpm", "test"]) + "\n",
                          ""), self.through(["--wait", "5", "--load", "pnpm", "test"]))

    def test_inside_the_lock_it_runs_the_command_itself(self):
        self.assertEqual((0, "ran ['pnpm', 'test'] 1800 False True\n", ""), self.through(["pnpm", "test"], inside=True))

    def test_a_holder_variable_without_the_proof_runs_through_heavy_lock(self):
        lock = self.lock()
        self.assertEqual((42, json.dumps([lock, lock, "--wait", "1800", "--wait", "1800", "pnpm", "test"]) + "\n", ""),
                         self.through(["pnpm", "test"], inside=False, holder="77"))

    def test_a_refused_command_never_reaches_the_lock(self):
        self.assertEqual((2, "", REFUSED % "true" + "\n"), self.through(["true"]))

    def test_heavy_lane_sh_runs_main_with_lock_true(self):
        with open(self.module) as f:  # the moved script holds main's guard (#1832)
            tree = ast.parse(f.read())
        calls = [node for block in tree.body if isinstance(block, ast.If) and "__main__" in ast.dump(block.test)
                 for node in ast.walk(block) if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "main"]
        # project_entry is the launcher's own variable (a name, not a constant), so only its presence is checked.
        self.assertEqual([[("lock", True), ("project_entry", None)]],
                         [[(k.arg, getattr(k.value, "value", None)) for k in call.keywords] for call in calls])


class PathTests(LaneCase):
    """The runner tests the moved script, .process/scripts/heavy-lane.sh, and loads the moved heavy_lane.py beside it,
    never the old-path wrappers (#1833)."""

    def test_the_script_under_test_is_the_moved_one(self):
        self.assertEqual(os.path.join(ROOT, ".process", "scripts", "heavy-lane.sh"), script)
        self.assertTrue(os.path.isfile(script))

    def test_the_module_each_test_loads_is_the_moved_heavy_lane_py(self):
        self.assertEqual(os.path.join(ROOT, ".process", "scripts", "heavy_lane.py"), self.module)
        done = subprocess.run([sys.executable, "-I", "-B", "-c", DRIVER + "print(module.__file__)", self.module,
                               self.lock_dir], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                              timeout=WAIT_LIMIT)
        self.assertEqual((0, os.path.join(ROOT, ".process", "scripts", "heavy_lane.py") + "\n", ""),
                         (done.returncode, done.stdout, done.stderr))


# What the old-path wrapper runs in place of the moved runner: prints its name, the file it runs from and its
# arguments, then exits with the code in EXIT.
FAKE_RUNNER = ("import os, sys\n"
               "print('moved', __name__, os.path.realpath(__file__))\n"
               "print(*sys.argv[1:], sep='|', file=sys.stderr)\n"
               "sys.exit(%d)\n")
OLD_RUNNER = os.path.join(ROOT, ".claude", "scripts", "tests", "run_heavy_lane.py")


class OldRunnerWrapperTests(unittest.TestCase):
    """The thin wrapper left at .claude/scripts/tests/run_heavy_lane.py (until the integration PR, #1774) runs the moved
    runner as __main__ with the wrapper's own arguments, exits with its code, and says so and exits 2 when the moved
    runner is not a file. Each test copies the wrapper into <tmp>/tree and puts a fake moved runner beside it."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = os.path.realpath(temporary.name)
        self.tree = os.path.join(self.tmp, "tree")
        self.wrapper = os.path.join(self.tree, ".claude", "scripts", "tests", "run_heavy_lane.py")
        self.moved = os.path.join(self.tree, ".process", "scripts", "tests", "run_heavy_lane.py")
        for path in (self.wrapper, self.moved):
            os.makedirs(os.path.dirname(path))
        shutil.copy2(OLD_RUNNER, self.wrapper)

    def fake(self, code=0):
        with open(self.moved, "w") as f:
            f.write(FAKE_RUNNER % code)

    def run_wrapper(self, args=(), path=None, cwd=None):
        done = subprocess.run([sys.executable, "-I", "-B", path or self.wrapper] + list(args), cwd=cwd or self.tmp,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=WAIT_LIMIT)
        return done.returncode, done.stdout, done.stderr

    def test_it_runs_the_moved_runner_as_main_and_exits_with_its_code(self):
        for code in (0, 1, 3):
            with self.subTest(code=code):
                self.fake(code)
                self.assertEqual((code, "moved __main__ %s\n" % self.moved, "\n"), self.run_wrapper())

    def test_it_passes_its_arguments_on_unchanged(self):
        self.fake()
        self.assertEqual((0, "moved __main__ %s\n" % self.moved, "-v|a b||café|--|-k x\n"),
                         self.run_wrapper(["-v", "a b", "", "café", "--", "-k x"]))

    def test_a_relative_path_from_another_folder_and_a_link_find_the_same_runner(self):
        self.fake(4)
        expected = (4, "moved __main__ %s\n" % self.moved, "\n")
        self.assertEqual(expected, self.run_wrapper(path=os.path.join("scripts", "tests", "run_heavy_lane.py"),
                                                    cwd=os.path.join(self.tree, ".claude")))
        link = os.path.join(self.tmp, "link.py")
        os.symlink(self.wrapper, link)
        self.assertEqual(expected, self.run_wrapper(path=link))

    def test_a_moved_runner_that_is_not_a_file_is_named_and_exits_2(self):
        said = "run_heavy_lane.py: the moved runner %s is not a file\n" % self.moved
        self.assertEqual((2, "", said), self.run_wrapper())  # missing
        os.symlink(os.path.join(self.tmp, "nowhere.py"), self.moved)
        self.assertEqual((2, "", said), self.run_wrapper())  # a broken link
        os.unlink(self.moved)
        os.mkdir(self.moved)
        self.assertEqual((2, "", said), self.run_wrapper())  # a folder

    def test_a_moved_runner_that_cannot_be_read_is_named_and_exits_2(self):
        self.fake()
        os.chmod(self.moved, 0)
        self.addCleanup(os.chmod, self.moved, 0o600)
        self.assertEqual((2, "", "run_heavy_lane.py: the moved runner %s can't be read\n" % self.moved), self.run_wrapper())

    def test_a_moved_runner_that_is_readable_but_not_writable_is_run(self):
        self.fake(0)
        os.chmod(self.moved, 0o400)  # a read-only checkout or mount
        self.assertEqual((0, "moved __main__ %s\n" % self.moved, "\n"), self.run_wrapper())

    def test_it_runs_the_moved_runner_in_the_callers_folder_with_a_relative_script_argument(self):
        with open(self.moved, "w") as f:
            f.write("import os, sys\nprint(os.getcwd())\nprint(*sys.argv[1:], sep='|')\n")
        other = os.path.join(self.tmp, "other")
        os.mkdir(other)
        self.assertEqual((0, other + "\nscripts/heavy-lane.sh|-k|PathTests\n", ""),
                         self.run_wrapper(["scripts/heavy-lane.sh", "-k", "PathTests"], cwd=other))

    def test_a_moved_runner_that_returns_without_exiting_makes_the_wrapper_exit_0(self):
        with open(self.moved, "w") as f:
            f.write("print('returned')\n")
        self.assertEqual((0, "returned\n", ""), self.run_wrapper())


class ProjectVariablesTests(unittest.TestCase):
    """project_variables over each project.json key the runner feeds the script's tests (codex.environment and
    sqlPools.variable): present, absent, empty and of the wrong type; a part that isn't usable is skipped, never an
    error, so a minimal project.json that omits every optional key still runs the rest."""

    def test_both_present_name_each_variable_once(self):
        project = {"codex": {"environment": {"B_ONE": "x", "A_TWO": "y"}}, "sqlPools": {"variable": "C_THREE"}}
        self.assertEqual(["A_TWO", "B_ONE", "C_THREE"], project_variables(project))
        self.assertEqual(["A_TWO"], project_variables({"codex": {"environment": {"A_TWO": "y"}},
                                                       "sqlPools": {"variable": "A_TWO"}}))

    def test_the_names_come_back_sorted_whatever_order_project_json_gives_them(self):
        reverse = ["H_EIGHT", "G_SEVEN", "F_SIX", "E_FIVE", "D_FOUR", "C_THREE", "B_TWO"]
        project = {"codex": {"environment": {name: "x" for name in reverse}}, "sqlPools": {"variable": "A_ONE"}}
        self.assertEqual(["A_ONE", "B_TWO", "C_THREE", "D_FOUR", "E_FIVE", "F_SIX", "G_SEVEN", "H_EIGHT"],
                         project_variables(project))

    def test_a_minimal_project_json_names_nothing(self):
        self.assertEqual([], project_variables({"name": "demo", "owners": {}, "labels": {}, "matrix": []}))

    def test_codex_environment_absent_empty_or_of_the_wrong_type_is_skipped(self):
        for row, codex in (("no environment", {}), ("empty", {"environment": {}}), ("null", {"environment": None}),
                           ("list", {"environment": ["A_TWO"]}), ("string", {"environment": "A_TWO"}),
                           ("number", {"environment": 5}), ("codex a list", ["A_TWO"]), ("codex null", None),
                           ("codex a string", "A_TWO")):
            with self.subTest(row=row):
                self.assertEqual(["C_THREE"], project_variables({"codex": codex, "sqlPools": {"variable": "C_THREE"}}))

    def test_sql_pools_variable_absent_empty_or_of_the_wrong_type_is_skipped(self):
        for row, pools in (("no variable", {}), ("empty", {"variable": ""}), ("null", {"variable": None}),
                           ("number", {"variable": 5}), ("list", {"variable": ["C_THREE"]}),
                           ("object", {"variable": {"C_THREE": 1}}), ("sqlPools a list", ["C_THREE"]),
                           ("sqlPools null", None), ("sqlPools a string", "C_THREE")):
            with self.subTest(row=row):
                self.assertEqual(["A_TWO"], project_variables({"codex": {"environment": {"A_TWO": "y"}},
                                                               "sqlPools": pools}))

    def test_a_project_json_that_is_not_an_object_names_nothing(self):
        for row, project in (("list", []), ("null", None), ("string", "x"), ("number", 3)):
            with self.subTest(row=row):
                self.assertEqual([], project_variables(project))


class SplitPartTests(LaneCase):
    """heavy: exactly the builds and workers suite-split's parts() gives for a codex.splitRows row of this checkout's
    project.json, for one to twelve workers, and the --whole forms, asked by Codex or CI; never by a Claude agent,
    which runs no part of the full matrix (#2303); every other form is refused. The project script's heavy admits
    them (../../project/heavy_lane.py split_part, #2105)."""
    FOLDER = ".row-manifests/run-b"
    IDENTITY = "dotnet-test-identity-sql"

    def setUp(self):
        super().setUp()
        environment = mock.patch.dict(os.environ, {"CODEX_THREAD_ID": "thread"})
        environment.start()
        self.addCleanup(environment.stop)
        self.heavy = SqlRowChainTests.project_admission(self)
        loaded = importlib.util.spec_from_file_location("suite_split", os.path.join(ROOT, ".process", "scripts",
                                                                                     "suite-split.py"))
        self.split = importlib.util.module_from_spec(loaded)
        loaded.loader.exec_module(self.split)
        with open(os.path.join(ROOT, ".process", "project.json"), encoding="utf-8") as f:
            self.project = json.load(f)

    def commands(self, n):
        found = []
        for row in self.project["codex"]["splitRows"]:
            build, workers = self.split.parts(self.project, row, n, self.FOLDER)
            found += [build["argv"]] + [each["argv"] for worker in workers for each in worker]
        return found

    def test_every_build_worker_and_whole_command_is_admitted(self):
        rows = [row for row in self.project["codex"]["splitRows"] if row.startswith("dotnet-")]
        commands = (self.commands(1) + self.commands(2) + self.commands(12)
                    + [self.split.whole(self.project, row, self.FOLDER)[0] for row in rows])
        self.assertEqual([], [command for command in commands if not self.heavy(command)])

    def test_the_sql_row_chain_around_a_worker_is_admitted(self):
        name = self.IDENTITY + "-w1"
        chain = SqlRowChainTests.chain(self, task=name, row=name)[:14] + self.commands(2)[1]
        self.assertTrue(self.heavy(chain))

    def test_every_other_form_is_refused(self):
        worker = self.commands(2)[1]
        at = worker.index("--filter")
        other = [entry for entry in self.project["matrix"] if entry["id"] == "dotnet-test-api"][0]["command"]
        shard = ["pnpm", "--filter", "web", "exec", "node", "scripts/playwright.mjs", "--project=chromium"]
        for command in (worker[:at + 1] + [worker[at + 1] + "|FullyQualifiedName~Api.Identity.Tests.Other."]
                        + worker[at + 2:], worker + ["--verbosity", "quiet"],
                        [word for word in worker if word != "--no-build"],
                        worker[:-1] + ["../outside/%s.w1" % self.IDENTITY], worker[:-1] + ["/private/%s.w1" % self.IDENTITY],
                        ["dotnet", "build"] + other[2:], other + ["--no-build"], shard + ["--shard=13/13"],
                        shard + ["--shard=1/2", "--shard=1/2"], ["pnpm", "build", "--debug"]):
            with self.subTest(command=command):
                self.assertFalse(self.heavy(command))
# G5: L3203-L3204 -> L3205-L3205 ../heavy_lane.py:L196-L204,L211
    def test_a_command_suite_split_cant_check_is_refused(self):
        """Mutation-red (#2640): split_part refuses a command whose check raises (a --results-directory that isn't a
        path), never admits it."""
        self.assertFalse(SqlRowChainTests.hook(self).split_part(["dotnet", "test", "--results-directory", None]))

    def test_a_claude_agent_is_refused_every_split_part(self):
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "session"}):
            os.environ.pop("CODEX_THREAD_ID")
            os.environ.pop("CI", None)
            self.assertEqual([], [command for command in self.commands(2) if self.heavy(command)])

    def test_the_bare_controlled_worker_build_is_admitted_only_for_codex_or_ci(self):
        build = self.split.parts(self.project, "dotnet-test-payments-controlled-worker", 2, self.FOLDER)[0]["argv"]
        self.assertEqual(["dotnet", "build", OptInPropertyTests.PAYMENTS, OptInPropertyTests.WORKERS], build)
        self.assertFalse(self.heavy(build[:2] + ["-m:1"] + build[2:]))
        sessions = ("CODEX_THREAD_ID", "CI", "CLAUDE_CODE_SESSION_ID")
        for caller, admitted in (({"CODEX_THREAD_ID": "thread"}, True), ({"CI": "true"}, True),
                                 ({"CLAUDE_CODE_SESSION_ID": "session", "CODEX_THREAD_ID": "thread"}, True),
                                 ({"CLAUDE_CODE_SESSION_ID": "session", "CI": "true"}, True),
                                 ({"CLAUDE_CODE_SESSION_ID": "session"}, False), ({}, False), ({"CI": ""}, False)):
            with self.subTest(caller=caller), mock.patch.dict(os.environ, caller):
                for name in set(sessions) - set(caller):
                    os.environ.pop(name, None)
                self.assertEqual(admitted, bool(self.heavy(build)))


# RunOwnerTests' chain. RUN_CHILD (python -c): runs argv[1:] as its child and waits, as a session, heavy-lock's admission
# and every process between them do. CHAIN_SUPERVISOR (a file): writes its pid to <argv[1]>.supervisor, starts
# CHAIN_LAUNCHER in a new process group (os.setpgrp, as run_group does) and waits for it. CHAIN_LAUNCHER (python -c):
# writes "<pid> <pgid>" to argv[1], then holds until argv[2] exists (at most HOLD_LIMIT seconds): the held payload.
RUN_CHILD = "import subprocess, sys\nsubprocess.run(sys.argv[1:])\n"
CHAIN_LAUNCHER = ("import os, sys, time\n"
                  "with open(sys.argv[1] + '.tmp', 'w') as f:\n"
                  "    f.write('%%d %%d' %% (os.getpid(), os.getpgrp()))\n"
                  "os.rename(sys.argv[1] + '.tmp', sys.argv[1])\n"
                  "end = time.monotonic() + %d\n"
                  "while not os.path.exists(sys.argv[2]) and time.monotonic() < end:\n"
                  "    time.sleep(0.02)\n" % HOLD_LIMIT)
CHAIN_SUPERVISOR = ("import os, subprocess, sys\n"
                    "launcher = subprocess.Popen([sys.executable, '-I', '-c', %r] + sys.argv[1:3], preexec_fn=os.setpgrp)\n"
                    "with open(sys.argv[1] + '.supervisor.tmp', 'w') as f:\n"
                    "    f.write(str(os.getpid()))\n"
                    "os.rename(sys.argv[1] + '.supervisor.tmp', sys.argv[1] + '.supervisor')\n"
                    "launcher.wait()\n" % CHAIN_LAUNCHER)


class RunOwnerTests(unittest.TestCase):
    """run_owner (#2647): a heavy-lock run's owning session and process group are read only from the kernel process
    table, which the supervisor's fork writes and the payload can't: G is a group whose leader's kernel parent is a
    heavy-lane wrapper (a trusted interpreter running -I -B -X pycache_prefix=... heavy_lane.py), a heavy-lock admission
    (heavy-lock's native_launch proof) is above it, and the owner is the nearest session binary above that. The chain
    is real processes: a fake session binary (a copy of a trusted interpreter's kernel image, in the temporary home's
    CLAUDE_VERSIONS; copies of Apple platform binaries are killed by code signing), an admission stand-in that
    native_launch is made to prove (only by its pid), a wrapper named heavy_lane.py and its held launcher."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = os.path.realpath(temporary.name)
        spec = importlib.util.spec_from_file_location("heavy_lane_under_test",
                                                      os.path.join(os.path.dirname(os.path.abspath(script)),
                                                                   "heavy_lane.py"))
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.lock = self.module.lock_module()
        self.interpreter = sorted(self.lock.trusted_interpreters())[0]
        self.home = os.path.join(self.tmp, "home")
        versions = os.path.join(self.home, ".local", "share", "claude", "versions")
        os.makedirs(versions)
        self.session_binary = os.path.join(versions, "9.9.9")
        shutil.copyfile(self.interpreter, self.session_binary)  # contents only: restricted flags can't be copied
        os.chmod(self.session_binary, 0o700)
        self.out, self.release = os.path.join(self.tmp, "leader"), os.path.join(self.tmp, "release")
        self.processes = []
        self.addCleanup(self.end)

    def end(self):
        open(self.release, "w").close()
        for process in self.processes:
            try:
                process.wait(WAIT_LIMIT)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()

    def chain(self, wrapper="heavy_lane.py", environment=None, test_slot=True, between=0, under_wrapper=False):
        """Starts session -> admission stand-in -> a test-slot stand-in (a file named test_slot.py running RUN_CHILD,
        started as test-slot starts it) when `test_slot` -> a real wrapper stand-in (real/heavy_lane.py running
        RUN_CHILD, started the same way) when `under_wrapper` -> `between` RUN_CHILD processes -> `wrapper`
        (CHAIN_SUPERVISOR under that name) -> launcher, and sets self.session, self.admission, self.supervisor,
        self.leader and self.group once the launcher holds. The supported shapes are the default (test-slot forks the
        wrapper) and no test-slot (test-slot in a slot the outer run already holds execs the wrapper in place,
        test_slot.py's inside_a_held_slot); `under_wrapper` or `between` puts a same-named wrapper below the real
        one or a run's payload."""
        flags = [self.interpreter, "-I", "-B", "-X", "pycache_prefix=/nonexistent/kit-no-bytecode"]
        path = os.path.join(self.tmp, wrapper)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(CHAIN_SUPERVISOR)
        slot = os.path.join(self.tmp, "test_slot.py")
        with open(slot, "w") as f:
            f.write(RUN_CHILD)
        real = os.path.join(self.tmp, "real", "heavy_lane.py")
        os.makedirs(os.path.dirname(real), exist_ok=True)
        with open(real, "w") as f:
            f.write(RUN_CHILD)
        process = subprocess.Popen([self.session_binary, "-I", "-B", "-c", RUN_CHILD]
                                   + [self.interpreter, "-I", "-B", "-c", RUN_CHILD]
                                   + (flags + [slot] if test_slot else [])
                                   + (flags + [real] if under_wrapper else [])
                                   + [self.interpreter, "-I", "-B", "-c", RUN_CHILD] * between
                                   + flags + [path, self.out, self.release],
                                   stdin=subprocess.DEVNULL, env=dict(os.environ, **(environment or {})))
        self.processes.append(process)
        self.assertTrue(wait_for(lambda: os.path.exists(self.out) and os.path.exists(self.out + ".supervisor")),
                        "the chain's launcher never held: %r" % process.poll())
        self.session = process.pid
        with open(self.out) as f:
            self.leader, self.group = (int(part) for part in f.read().split())
        with open(self.out + ".supervisor") as f:
            self.supervisor = int(f.read())
        self.admission = self.lock.native_process_info(self.supervisor)[0]
        for _ in range(between + (1 if test_slot else 0) + (1 if under_wrapper else 0)):
            self.admission = self.lock.native_process_info(self.admission)[0]

    def run_owner(self, admitted=True):
        """run_owner(self.group, self.home), with native_launch proving only the admission stand-in (none when not
        `admitted`), the module's lock_module giving self.lock, and its trusted_scripts the chain's own wrapper and
        test-slot files (the stand-ins for the protected files in the kit)."""
        proof = lambda pid, *rest: ("child", "broker") if admitted and pid == self.admission else None
        trusted = {os.path.join(self.tmp, "heavy_lane.py"), os.path.join(self.tmp, "test_slot.py")}
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(self.lock, "native_launch", side_effect=proof))
            stack.enter_context(mock.patch.object(self.module, "lock_module", return_value=self.lock))
            if "trusted_scripts" in vars(self.module):  # vars: the module's __getattr__ refuses unknown names
                stack.enter_context(mock.patch.object(self.module, "trusted_scripts", return_value=trusted))
            return self.module.run_owner(self.group, self.home)

    def expected(self):
        """The fake session's (pid, kernel start time, kernel executable), read now."""
        process = self.lock.native_process(self.session)
        return self.session, list(process[3]) if isinstance(process[3], tuple) else [process[3]], process[0]

    def test_the_run_s_group_and_owning_session_are_read_from_the_kernel_while_its_payload_is_held(self):
        self.chain()
        self.assertEqual(self.leader, self.group)
        self.assertEqual(self.supervisor, self.lock.native_process_info(self.leader)[0])
        self.assertEqual(os.path.realpath(self.session_binary), os.path.realpath(self.expected()[2]))
        self.assertEqual(self.expected(), self.run_owner())
        self.assertFalse(os.path.exists(self.release))

    def test_session_variables_naming_other_processes_don_t_change_the_owner(self):
        self.chain(environment={"CLAUDE_PID": str(os.getpid()), "CLAUDE_CODE_SESSION_ID": "another",
                                "CODEX_THREAD_ID": "another", "HC_TERMINAL_ID": "another"})
        self.assertEqual(self.expected(), self.run_owner())

    def test_a_forged_ledger_entry_doesn_t_change_the_owner(self):
        self.chain()
        before = self.run_owner()
        runs = os.path.join(self.tmp, "lanes", RUNS)
        os.makedirs(runs, 0o700)
        with open(os.path.join(runs, "%d.json" % self.group), "w") as f:
            json.dump({"session": "CLAUDE_CODE_SESSION_ID=another", "pid": os.getpid(), "group": self.group}, f)
        self.assertEqual(before, self.run_owner())

    def test_a_run_whose_supervisor_is_killed_has_no_owner(self):
        self.chain()
        os.kill(self.supervisor, signal.SIGKILL)
        self.assertTrue(wait_for(lambda: self.lock.native_process_info(self.leader)[0] != self.supervisor))
        self.assertIsNone(self.run_owner())

    def test_an_ended_leader_never_matches_again_and_has_no_owner(self):
        self.chain()
        started = self.lock.native_process_info(self.leader)[1]
        self.end()

        def gone_or_reused():
            try:
                return self.lock.native_process_info(self.leader)[1] != started
            except (OSError, ValueError):
                return True
        self.assertTrue(wait_for(gone_or_reused))
        self.assertIsNone(self.run_owner())

    def test_a_group_the_session_made_without_a_heavy_lane_wrapper_has_no_owner(self):
        """Codex v5: a same-session process starting its own group, with a forged ledger entry, is no heavy-lock run."""
        self.chain(wrapper="rogue.py")
        runs = os.path.join(self.tmp, "lanes", RUNS)
        os.makedirs(runs, 0o700)
        with open(os.path.join(runs, "%d.json" % self.group), "w") as f:
            json.dump({"session": "CLAUDE_CODE_SESSION_ID=another", "pid": self.group, "group": self.group}, f)
        self.assertIsNone(self.run_owner())

    def test_a_same_named_wrapper_a_run_s_payload_starts_has_no_owner(self):
        """Copilot on PR #2986: a writable heavy_lane.py started below a genuine admission by the run's payload, with
        the same flags, is no heavy-lock run: its parent is the payload, not test-slot."""
        self.chain(between=1)
        self.assertIsNone(self.run_owner())

    def test_a_wrapper_test_slot_execs_in_place_under_the_admission_has_its_owner(self):
        """Codex security review at 2e8de9440: inside the slot the outer run holds, test-slot execs the wrapper in
        place, so the wrapper is the admission's direct child on the normal launch path."""
        self.chain(test_slot=False)
        self.assertEqual(self.expected(), self.run_owner())

    def test_a_same_named_wrapper_the_admission_runs_from_another_folder_has_no_owner(self):
        """Codex security review at 5d159a768: a caller's PATH can make the admission's python3 run a writable
        heavy_lane.py with the wrapper's flags; only the protected wrapper file (trusted_scripts) is the wrapper."""
        self.chain(wrapper=os.path.join("elsewhere", "heavy_lane.py"))
        self.assertIsNone(self.run_owner())

    def test_a_same_named_wrapper_below_the_real_wrapper_has_no_owner(self):
        """Codex security review at 30f4fe536: with the wrapper directly under the admission, a same-named wrapper
        the run starts sits where the real wrapper would and the real wrapper where test-slot would."""
        self.chain(test_slot=False, under_wrapper=True)
        self.assertIsNone(self.run_owner())

    def test_a_wrapper_whose_parent_isn_t_test_slot_has_no_owner(self):
        """Codex security review at 30f4fe536: the process between the admission and the wrapper must be test-slot."""
        self.chain(test_slot=False, between=1)
        self.assertIsNone(self.run_owner())

    def test_a_wrapper_with_no_heavy_lock_admission_above_it_has_no_owner(self):
        self.chain()
        self.assertIsNone(self.run_owner(admitted=False))

    def test_session_binaries_are_files_directly_in_claude_code_s_or_codex_s_folders(self):
        codex = os.path.join(self.tmp, "Caskroom", "codex")
        self.module.CODEX_ROOT = codex
        for path, expected in ((self.session_binary, True), (os.path.join(codex, "0.1.0", "bin", "codex"), True),
                               (os.path.join(codex, "0.1.0", "codex"), False),
                               (os.path.join(self.home, ".local", "share", "claude", "9.9.9"), False),
                               (self.interpreter, False)):
            with self.subTest(path=path):
                self.assertEqual(expected, self.module.session_binary(path, self.home))


if __name__ == "__main__":
    if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
        script = sys.argv.pop(1)
    script = os.path.abspath(script)
    print("script " + script, file=sys.stderr)
    unittest.main(verbosity=2)
