"""Tests for the kit's heavy-lane.sh and heavy_lane.py: the rules every project gets, whatever its project.json says (slots,
waiting, sessions, the lock folder, groups, stop). Each test runs heavy_lane.main, from the heavy_lane.py beside the script
under test, in its own process (python3 -I -B -c DRIVER), with LOCK_DIR set to a folder in a fresh temporary folder, so no
test takes or reads the machine's real slots. The commands held are HOLD processes, each of which writes its process ID to
its ready file and then runs until its release file appears (or HOLD_LIMIT seconds pass); every test ends by releasing
each HOLD it started and waiting for it to exit, so none is left running. Sessions are synthetic: a holder runs with
CLAUDE_CODE_SESSION_ID=session-<n>, or none, and no other session variable. Each TestCase class covers one rule of
heavy_lane.py, named in its docstring. LimitTests runs heavy_lane.py's own SLOTS; every other class sets SLOTS to
RULE_SLOTS (3) first, so its rule is shown with three holders whatever the limit.

Usage: python3 -I -B run_heavy_lane.py
"""
import ast
import contextlib
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import pwd
import re
import runpy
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
KIT = os.path.realpath(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(here)))), "kit"))  # the staged kit
script = os.path.join(KIT, "scripts", "heavy-lane.sh")
USAGE = "usage: heavy-lane.sh [--wait <seconds>] [--load] [--pool <name>] [--port-offset <n>] <command> [<argument>...]"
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
# run is recorded and not only the last, then exits 0.
FAKE_TOOL = ("#!/bin/sh\nprintf '%s\\n' \"$(basename \"$0\")\" \"$@\" > \"$FAKE_RAN\"\n"
             "printf '%s %s\\n' \"$(basename \"$0\")\" \"$*\" >> \"$FAKE_RAN.calls\"\n"
             "printf '%s' \"${MSBUILDDISABLENODEREUSE-unset}\" > \"$FAKE_RAN.env\"\n"
             "printf '%s %s %s' \"${UseSharedCompilation-unset}\" \"${UseRazorBuildServer-unset}\" "
             "\"${DOTNET_CLI_USE_MSBUILD_SERVER-unset}\" > \"$FAKE_RAN.servers\"\n"
             "printf '%s %s' \"${DEMO_HEAVY_LANE_POOL-unset}\" \"${DEMO_SQL_POOL-unset}\" > \"$FAKE_RAN.pool\"\n"
             "printf '%s' \"${DEMO_LOCAL_PORT_OFFSET-unset}\" > \"$FAKE_RAN.offset\"\n"
             "printf '%s %s' \"${E2E_PORT-unset}\" \"${E2E_DEV_PORT-unset}\" > \"$FAKE_RAN.ports\"\n")
# The build-server switches heavy-lane sets for every heavy command, as a caller might set them the other way.
BUILD_SERVERS_ON = {"UseSharedCompilation": "true", "UseRazorBuildServer": "true", "DOTNET_CLI_USE_MSBUILD_SERVER": "1"}
# The values heavy-lane sets them to, each build server off.
BUILD_SERVERS_OFF = {"UseSharedCompilation": "false", "UseRazorBuildServer": "false",
                     "DOTNET_CLI_USE_MSBUILD_SERVER": "0"}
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
# A detached workload group for the stop tests, written to group.py in the temporary folder and started with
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
DAY = 24 * 3600  # seconds in a day: a ledger entry is never expired, however old
RUNS = "runs"  # the run ledger's folder, beside the slot files in the lock folder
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
        environment = dict(os.environ, TEST_SLOT_DIR=os.path.join(self.tmp, "test-slots"), TEST_SLOT_LOAD="0",
                           PROCESS_PROJECT_ROOT=self.project_root)
        return subprocess.run([script, *args], capture_output=True, text=True, timeout=WAIT_LIMIT, env=environment)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = temporary.name
        self.project_root = os.path.join(self.tmp, "project")  # a synthetic project: its project.json names no project script
        os.makedirs(os.path.join(self.project_root, ".process"))
        os.makedirs(os.path.join(self.project_root, "tools"))
        with open(os.path.join(self.project_root, "tools", "hooks.py"), "w") as f:
            f.write("PORT_OFFSET = ('DEMO_LOCAL_PORT_OFFSET', 11050, 10500)\n"
                    "PORT_BASES = {'E2E_PORT': 3100, 'E2E_DEV_PORT': 3101}\n"
                    "def heavy(command):\n    return False\n")
        with open(os.path.join(self.project_root, ".process", "project.json"), "w") as f:
            json.dump({"repository": {"slug": "example/demo"},
                       "heavyRuns": {"slots": 3, "waitSeconds": 5, "optInProperties": {}, "projectScript": "tools/hooks.py",
                                     "commands": [["demo-tool", "run", "<path>"]]},
                       "codex": {"environment": {"DEMO_HEAVY_LANE_POOL": "codex"}}}, f)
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
                                                  "DEMO_HEAVY_LANE_POOL",
                                                  "CI") + tuple(BUILD_SERVERS_ON)}  # CI admits split parts
        env["PROCESS_PROJECT_ROOT"] = self.project_root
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
        module.POOL = None  # the shared pool, whatever DEMO_HEAVY_LANE_POOL this runner was given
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
        module.POOL = None  # the shared pool, whatever DEMO_HEAVY_LANE_POOL this runner was given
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


class PublicRefusalCleanupTests(CommandGroupCase):
    """run: a command that can't be started (exec fails) is refused, exit 127, and its slot is freed at once; a command
    that meets such a failure itself and then waits on a child it started keeps its slot, and heavy-lane keeps running,
    until that child ends, and only then exits with the command's own code and frees the slot."""

    def test_a_command_whose_interpreter_is_missing_is_refused_and_frees_its_slot(self):
        broken = os.path.join(self.tmp, "broken-tool")
        with open(broken, "w") as f:
            f.write("#!/missing-refusal-test-interpreter\n")
        os.chmod(broken, 0o700)
        code, _, err = self.finish(self.start(["--wait", "0", broken]))
        self.assertEqual((127, ["heavy-lane: %s can't be run: No such file or directory" % broken]),
                         (code, err.splitlines()))
        self.assertTrue(os.path.isfile(os.path.join(self.lock_dir, "slot-1")))
        self.assertFalse(self.slot_held())

    def test_a_command_waiting_on_a_child_after_its_own_refusal_keeps_the_slot_until_the_child_ends(self):
        self.names.append("child")
        fixture = os.path.join(self.tmp, "refusing.py")
        with open(fixture, "w") as f:
            f.write("import subprocess, sys\n"
                    "try:\n"
                    "    subprocess.run([sys.argv[1]], check=True)\n"
                    "except FileNotFoundError:\n"
                    "    subprocess.run(sys.argv[2:], check=True)\n"
                    "    raise SystemExit(127)\n"
                    "raise SystemExit('the fixture was expected to be refused')\n")
        process = self.start(["--wait", "0", sys.executable, "-I", fixture, os.path.join(self.tmp, "absent")]
                             + self.hold_command("child"))
        self.assertTrue(wait_for(lambda: self.ran("child")), "the child never ran: %r" % process.poll())
        self.assertEqual((None, True), (process.poll(), self.slot_held()))
        open(self.marker("child", "release"), "w").close()
        code, _, _ = self.finish(process)
        self.assertEqual(127, code)
        self.assertFalse(self.slot_held())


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


PLANTED_DOTNET = "#!/bin/sh\nprintf 'planted dotnet %s\\n' \"$*\" >> \"$FAKE_PLANTED\"\n"
PINNED_DOTNET = ("#!/bin/sh\nprintf '%s\\n' \"$0\" \"$@\" > \"$FAKE_RAN\"\nprintf '%s' \"$PATH\" > \"$FAKE_RAN.path\"\n")
PNPM_RUNS_DOTNET = "#!/bin/sh\nprintf '%s' \"$PATH\" > \"$FAKE_RAN.path\"\ndotnet from-pnpm\n"


class RunGroupMaskTests(LaneCase):
    """run_group preserves the caller's signal mask in the command and on both return paths."""

    def setUp(self):
        super().setUp()
        spec = importlib.util.spec_from_file_location("heavy_lane", self.module)
        self.lane = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.lane)
        self.lane.protection_refusal = lambda: None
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
        module.POOL = None  # the shared pool, whatever DEMO_HEAVY_LANE_POOL this runner was given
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
    """Fixtures for heavy-lane stop: GROUP processes, each a detached workload group, with their slot records
    and run-ledger entries in the temporary LOCK_DIR, so no real slot or run is touched. The caller is session-1.
    A GROUP process isn't started through heavy-lock by a session binary, so its kernel owner (run_owner, #2647) can't
    be read; stop runs with run_owner and kernel_owner replaced (OWNERS) so that each GROUP is owned by the session it
    was started for and the caller is its own session. Reading the real kernel owner is RunOwnerTests'."""
    caller = "session-1"

    @classmethod
    def setUpClass(cls):
        path = os.path.join(KIT, "scripts", "heavy-lock.py")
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


class LedgerPredicateTests(unittest.TestCase):
    """The ledger's predicates, each with its dependencies replaced in the loaded module: owns, member_holds,
    signal_run, members (Linux's proc and Darwin's libproc) and ports."""

    def setUp(self):
        self.api = runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(script)), "heavy_lane.py"))
        self.patch = self.api["owns"].__globals__

    def test_ownership_requires_both_slot_evidence_and_the_matching_live_leader(self):
        for leader in (False, True):
            for birth in (False, True):
                for held in (False, True):
                    for member in (False, True):
                        with self.subTest(leader=leader, birth=birth, held=held, member=member), mock.patch.dict(
                                self.patch, leader_in_group=lambda e: leader, leads=lambda e: birth,
                                holds_slot=lambda e: held, member_holds=lambda e: member):
                            self.assertIs(self.api["owns"]({}), (not leader or birth) and held and member)

    def test_only_live_processes_with_the_expected_descriptor_identity_hold_the_slot(self):
        entry = dict(group=8, descriptor=6, file=[5, 7])
        lock = mock.Mock(Failure=RuntimeError)
        for records, replies, expected, checked in (
            (None, [], False, []), ([(2, False)], [], False, []),
            ([(1, True)], [(0, 0, 0, 0, None)], False, [1]),
            ([(1, True)], [(0, 0, 0, 0, (5, 8))], False, [1]),
            ([(1, True), (2, True)], [OSError(), (0, 0, 0, 0, (5, 7))], True, [1, 2]),
        ):
            with self.subTest(records=records, replies=replies), mock.patch.dict(
                    self.patch, lock_module=lambda: lock, members=lambda group: records):
                lock.native_process = mock.Mock(side_effect=replies)
                self.assertIs(self.api["member_holds"](entry), expected)
                self.assertEqual(lock.native_process.call_args_list, [mock.call(pid, 6) for pid in checked])
        with mock.patch.dict(self.patch, lock_module=lambda: None, members=mock.Mock()) as dependencies:
            self.assertFalse(self.api["member_holds"](entry))
            dependencies["members"].assert_not_called()

    def test_signal_requires_verified_ownership_and_rechecks_permission_denial(self):
        for live, owned, fault, sent, refusal, calls in (
            ([False], False, None, False, False, 0), ([True], False, None, False, True, 0),
            ([True], True, None, True, False, 1), ([True], True, ProcessLookupError(), True, False, 1),
            ([True, True], True, PermissionError(1, "denied"), False, True, 1),
            ([True, False], True, PermissionError(1, "denied"), True, False, 1),
        ):
            with self.subTest(live=live, owned=owned, fault=fault), mock.patch.dict(
                    self.patch, group_alive=mock.Mock(side_effect=live), owns=lambda e: owned), \
                    mock.patch.object(os, "killpg", side_effect=fault) as signal_group:
                actual, message = self.api["signal_run"]({"group": 117}, signal.SIGTERM)
                self.assertEqual((actual, bool(message)), (sent, refusal))
                self.assertEqual(signal_group.call_args_list, [mock.call(117, signal.SIGTERM)] * calls)

    def test_synthetic_proc_distinguishes_other_groups_invalid_records_and_zombies(self):
        with tempfile.TemporaryDirectory() as temp, mock.patch.dict(self.patch, PROC=temp):
            for pid, text in (("1", "1 (strange) name) Z 9 8"), ("2", "2 (app) S 9 8"),
                              ("3", "3 (other) S 9 88"), ("4", "bad"), ("+5", "5 (not a pid entry) S 9 8")):
                target = Path(temp) / pid
                target.mkdir()
                (target / "stat").write_text(text)
            self.assertEqual(sorted(self.api["members"](8)), [(1, False), (2, True)])
            with mock.patch.object(os, "listdir", side_effect=PermissionError()):
                self.assertIsNone(self.api["members"](8))

    def test_darwin_enumeration_distinguishes_failed_queries_empty_slots_and_process_states(self):
        import ctypes
        processes = [0, -1, 11, 12, 13, 14]
        lock = mock.Mock(Failure=RuntimeError)
        lock.native_process_info.side_effect = [(0, 0, False), (0, 0, True), ProcessLookupError(), PermissionError()]

        def list_group(kind, group, target, size):
            self.assertEqual((kind, group), (2, 8))
            if target is not None:
                for i, pid in enumerate(processes):
                    target[i] = pid
            return ctypes.sizeof(ctypes.c_int) * len(processes)
        api = self.api["members"]
        with mock.patch.dict(self.patch, PROC="/dev/null", lock_module=lambda: lock), \
                mock.patch.object(sys, "platform", "darwin"), mock.patch.object(ctypes, "CDLL") as load:
            lib = load.return_value
            lib.proc_listpids.side_effect = list_group
            self.assertEqual(api(8), [(11, True), (12, False), (13, False), (14, True)])
            for outcomes in ([-1], [4, -1], [OSError()]):
                with self.subTest(outcomes=outcomes):
                    lib.proc_listpids.side_effect = outcomes
                    self.assertIsNone(api(8))
            with mock.patch.dict(self.patch, lock_module=lambda: None):
                self.assertIsNone(api(8))
            with mock.patch.object(sys, "platform", "other"):
                self.assertIsNone(api(8))

    def test_ports_prefer_valid_environment_values_and_use_the_offset_for_other_values(self):
        bases = {"TEST_A": 9000, "TEST_B": 9100, "TEST_C": 9200}
        with mock.patch.dict(self.patch, hook=lambda name: bases), \
                mock.patch.dict(os.environ, {"TEST_A": "0", "TEST_B": "bad"}, clear=True):
            self.assertEqual(self.api["ports"](3), [0, 9103, 9203])
        with mock.patch.dict(self.patch, hook=lambda name: None):
            self.assertEqual(self.api["ports"](3), [])
        with mock.patch.dict(self.patch, hook=mock.Mock(side_effect=self.api["Failure"]("unavailable"))):
            self.assertEqual(self.api["ports"](3), [])


class StopGuardTests(StopCase):
    """stop's identity and ledger guards, each shown by the one case that tells it apart (the mutant table of #2484):
    the leader's group, both fields of the slot hold, the entry's group, its private folder, the newest entry, and the
    run's port offset in the ledger."""

    def test_run_entry_requires_a_single_link_to_the_ledger_file(self):
        group = self.detached("g", slot=1)
        entry = self.entry(group)
        os.link(entry, entry + ".alias")
        self.assertEqual((2, "", "heavy-lane: refused: no heavy-lane run of this user records group %d\n" % group),
                         self.stop(str(group)))
        self.assertTrue(self.alive(group))

    def test_group_less_holder_record_is_valid_only_for_the_outer_slot(self):
        slot = os.path.join(self.lock_dir, "slot-1")
        with open(slot, "w") as held:
            json.dump({"pid": os.getpid()}, held)
            held.flush()
            fcntl.flock(held.fileno(), fcntl.LOCK_EX)
            identity = os.stat(slot)
            entry = dict(path=slot, file=[identity.st_dev, identity.st_ino], holder=os.getpid(), group=12345)
            api = runpy.run_path(self.module)
            self.assertTrue(api["holds_slot"](dict(entry, outer=True)))
            self.assertFalse(api["holds_slot"](dict(entry, outer=False)))
            held.seek(0)
            held.truncate()
            self.assertTrue(api["holds_slot"](dict(entry, outer=True)))
            self.assertFalse(api["holds_slot"](dict(entry, outer=False)))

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
        beside = os.path.join(self.tmp, "demo-heavy-lanes-%d" % os.getuid())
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
        keep = os.open(slot, os.O_RDONLY)  # the old file stays alive, so no filesystem can hand its inode to the successor
        self.addCleanup(os.close, keep)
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
        self.holding("h1", {"CLAUDE_CODE_SESSION_ID": "session-1", "DEMO_LOCAL_PORT_OFFSET": "50"})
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
        self.holding("h1", {"CLAUDE_CODE_SESSION_ID": "session-1", "DEMO_LOCAL_PORT_OFFSET": "50",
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


THROUGH_LOCK = ("import json, os\n" +
                "def execve(path, argv, env):\n" +
                "    print(json.dumps([path] + list(argv)), flush=True)\n" +
                "    os._exit(42)\n" +
                "module.os.execve = execve\n" +
                "module.run = lambda command, wait, load=False, outer=False: print('ran', command, wait, load, outer) or 0\n" +
                "os.environ.pop('HEAVY_LOCK_HOLDER', None)\n" +
                "%s" +
                "sys.exit(module.main(sys.argv[3:], lock=True))\n")


class PathTests(LaneCase):
    """The runner tests the moved script, .process/scripts/heavy-lane.sh, and loads the moved heavy_lane.py beside it,
    never the old-path wrappers."""

    def test_the_script_under_test_is_the_moved_one(self):
        self.assertEqual(os.path.join(KIT, "scripts", "heavy-lane.sh"), script)
        self.assertTrue(os.path.isfile(script))

    def test_the_module_each_test_loads_is_the_moved_heavy_lane_py(self):
        self.assertEqual(os.path.join(KIT, "scripts", "heavy_lane.py"), self.module)
        done = subprocess.run([sys.executable, "-I", "-B", "-c", DRIVER + "print(module.__file__)", self.module,
                               self.lock_dir], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                              timeout=WAIT_LIMIT)
        self.assertEqual((0, os.path.join(KIT, "scripts", "heavy_lane.py") + "\n", ""),
                         (done.returncode, done.stdout, done.stderr))


# What the old-path wrapper runs in place of the moved runner: prints its name, the file it runs from and its
# arguments, then exits with the code in EXIT.
FAKE_RUNNER = ("import os, sys\n"
               "print('moved', __name__, os.path.realpath(__file__))\n"
               "print(*sys.argv[1:], sep='|', file=sys.stderr)\n"
               "sys.exit(%d)\n")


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
    """run_owner: a heavy-lock run's owning session and process group are read only from the kernel process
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
    unittest.main()
