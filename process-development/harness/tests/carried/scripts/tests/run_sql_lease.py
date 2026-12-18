"""Tests for ../sql-lease and ../sql-lease.py. Each test copies sql-lease.py (and the wrapper) into .process/scripts/
of a fresh temporary folder beside a synthetic .process/project.json, and runs it there with DIRECTOR_SETTINGS_DIR
naming a synthetic settings folder and HOME a synthetic home folder, each with a sql-lease.json whose leaseDir is in
that temporary folder. Each lease folder a run can fall back to is in that temporary folder too: write_project gives
every synthetic sqlPools that names no leaseDir one there, and TMPDIR names a folder there, so the script's built-in
default is there as well. A run that misses the settings, or both files' leaseDir, leases there, never in the
machine's real lease folder, and no test reads the machine's real settings. The commands held are HOLD processes,
each of which writes its process ID and its pool variable to its ready file and then runs until its release file
appears (or LIMIT seconds pass); every test ends by releasing each HOLD it started and waiting for every process it
started, so none is left running. The pool names, passwords and labels are synthetic.

Usage: python3 -I -B run_sql_lease.py
"""
import fcntl
import importlib.util
import inspect
import json
import os
import pwd
import select
import shutil
import signal
import stat
import string
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock

here = os.path.dirname(os.path.abspath(__file__))
sys.dont_write_bytecode = True
SCRIPT = os.path.join(here, "..", "sql-lease.py")
WRAPPER = os.path.join(here, "..", "sql-lease")
USAGE = "usage: sql-lease run [--wait <seconds>] [--task <label>] <argument>... | sql-lease free"
LIMIT = 20  # seconds any process a test starts may run
EXIT = 5  # seconds a signaled holder has to end
VARIABLE = "SYNTHETIC_POOL"
POOLS = ["p1", "p2", "p3", "p4", "p5", "rv"]
MINIMAL = {"name": "synthetic", "owners": {}, "labels": {}, "matrix": []}
PROJECT = dict(MINIMAL, sqlPools={"variable": VARIABLE, "namePattern": "^[a-z0-9][a-z0-9-]{0,31}$",
                                  "containerPattern": "x-<pool>-<kind>", "sessions": [], "pools": POOLS,
                                  "poolCount": 5, "reviewerPool": "rv"})
SETTINGS_FOLDER = "DIRECTOR_SETTINGS_DIR"
# How the schema, the notes and the script's docstring each say the built-in lease folder, word for word.
BUILT_IN_LEASE_FOLDER = ("the system temporary folder (tempfile.gettempdir(), TMPDIR when set) "
                         "joined with sql-lease-<uid>")
# Loads sql-lease.py from argv[1], waits until the time argv[2], then runs its main on argv[3:], so waiters begin together.
RACE = ("import importlib.util, sys, time\n"
        "spec = importlib.util.spec_from_file_location('sql_lease', sys.argv[1])\n"
        "module = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(module)\n"
        "while time.time() < float(sys.argv[2]):\n"
        "    pass\n"
        "sys.exit(module.main(sys.argv[3:]))\n")
POOL_COUNT_RULE = "poolCount must be a whole number from 0 to the number of pools (6), and at most 5"
CAP_RULE = "sql-lease: more than 5 task pools can be leased (%d): lower poolCount or list fewer pools"
SECRET = "Synthetic-Pa55word!"  # a synthetic password; it must never reach a lease file or the output
NOT_UTF8 = b"\xff\xfe junk"  # a foreign writer's record that isn't UTF-8; it must never be echoed
# Writes its process ID and pool variable to argv[1], then waits until the file argv[2] exists, or LIMIT seconds pass.
HOLD = ("import os, sys, time\n"
        "open(sys.argv[1] + '.tmp', 'w').write('%%d %%s' %% (os.getpid(), os.environ.get('%s')))\n"
        "os.rename(sys.argv[1] + '.tmp', sys.argv[1])\n"
        "end = time.monotonic() + %d\n"
        "while not os.path.exists(sys.argv[2]) and time.monotonic() < end:\n"
        "    time.sleep(0.02)\n" % (VARIABLE, LIMIT))
PRINT_POOL = [sys.executable, "-I", "-c", "import os; print(os.environ.get('%s'))" % VARIABLE]


# Loads sql-lease.py from argv[1] with no uid having an account name (pwd.getpwuid raises KeyError), then runs its main
# on argv[2:].
NO_ACCOUNT = ("import importlib.util, pwd, sys\n"
              "def missing(uid):\n"
              "    raise KeyError(uid)\n"
              "pwd.getpwuid = missing\n"
              "spec = importlib.util.spec_from_file_location('sql_lease', sys.argv[1])\n"
              "module = importlib.util.module_from_spec(spec)\n"
              "spec.loader.exec_module(module)\n"
              "sys.exit(module.main(sys.argv[2:]))\n")


# Loads sql-lease.py from argv[1] with the folder argv[2] gone for os.lstat and os.open (as if removed after it was
# made), then runs its main on argv[3:].
VANISH = ("import importlib.util, os, sys\n"
          "real_lstat, real_stat, real_open = os.lstat, os.stat, os.open\n"
          "def lstat(path, *args, **kwargs):\n"
          "    if path == sys.argv[2]:\n"
          "        raise FileNotFoundError(2, 'No such file or directory', path)\n"
          "    return real_lstat(path, *args, **kwargs)\n"
          "def stat(path, *args, **kwargs):\n"
          "    if path == sys.argv[2]:\n"
          "        raise FileNotFoundError(2, 'No such file or directory', path)\n"
          "    return real_stat(path, *args, **kwargs)\n"
          "def open_(path, *args, **kwargs):\n"
          "    if path == sys.argv[2]:\n"
          "        raise FileNotFoundError(2, 'No such file or directory', path)\n"
          "    return real_open(path, *args, **kwargs)\n"
          "os.lstat, os.stat, os.open = lstat, stat, open_\n"
          "spec = importlib.util.spec_from_file_location('sql_lease', sys.argv[1])\n"
          "module = importlib.util.module_from_spec(spec)\n"
          "spec.loader.exec_module(module)\n"
          "sys.exit(module.main(sys.argv[3:]))\n")


def owner_text(uid):
    """How sql-lease names the owner `uid` of a folder: "<name> (uid <n>)", or "uid <n>" when it has no account name."""
    try:
        return "%s (uid %d)" % (pwd.getpwuid(uid).pw_name, uid)
    except KeyError:
        return "uid %d" % uid


def default_interrupt():
    signal.signal(signal.SIGINT, signal.SIG_DFL)


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def living(pid):
    """Whether `pid` is a process that exists and is not a zombie, as `ps -o stat=` said, without running ps (a sandbox
    refuses to). Linux reads /proc, where a process being reaped shows state X for a moment after Z and has ended just
    the same. Elsewhere getpgid fails for a zombie, as it looks a process up skipping zombies, where kill(pid, 0) still
    finds one. The driver of SpawnSignalTests embeds this function's source."""
    if os.path.exists("/proc/self/stat"):
        try:
            with open("/proc/%d/stat" % pid) as f:
                return f.read().rsplit(")", 1)[1].split()[0] not in ("Z", "X")
        except (FileNotFoundError, ProcessLookupError):
            return False
    try:
        os.getpgid(pid)
    except ProcessLookupError:
        return False
    return True


def write_json(path, value):
    """Writes `value` (JSON text, or an object to dump) to `path` all at once, so a lease reading it while it waits
    never sees half of it."""
    with open(path + ".tmp", "w") as f:
        f.write(value if isinstance(value, str) else json.dumps(value))
    os.replace(path + ".tmp", path)


def git(cwd, *args):
    """Runs git `args` in `cwd` (a synthetic repository) with no GIT_ variable of this process's and no user config."""
    environ = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]
                   + list(args), cwd=cwd, env=environ, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def dead_pid():
    """The process ID of a process that has ended and been reaped."""
    done = subprocess.Popen([sys.executable, "-I", "-c", "pass"])
    done.wait()
    return done.pid


class TreeCase(unittest.TestCase):
    """A temporary checkout holding .process/scripts/sql-lease.py, its wrapper when present, and `project`."""
    project = PROJECT
    settings = {}

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        scripts = os.path.join(self.tmp, ".process", "scripts")
        os.makedirs(scripts)
        self.script = os.path.join(scripts, "sql-lease.py")
        shutil.copy(SCRIPT, self.script)
        self.wrapper = os.path.join(scripts, "sql-lease")
        if os.path.exists(WRAPPER):
            shutil.copy2(WRAPPER, self.wrapper)
        self.temporary = os.path.join(self.tmp, "temporary")  # TMPDIR of every run
        os.mkdir(self.temporary)
        git(self.tmp, "init", "-q")  # the checkout is a repository: its git folder holds the pool locks
        self.common = os.path.join(self.tmp, ".git", "sql-pool-locks")
        self.write_project(self.project)
        self.lease_dir = os.path.join(self.tmp, "leases")
        self.settings_dir = os.path.join(self.tmp, "settings")
        self.settings_path = os.path.join(self.settings_dir, "sql-lease.json")
        self.write_settings(dict({"leaseDir": self.lease_dir}, **self.settings))
        # The default folder in the synthetic home folder names a lease folder in this folder too, so a run that
        # misses SETTINGS_FOLDER never reaches the machine's real leases.
        self.home = os.path.join(self.tmp, "home")
        self.write_settings({"leaseDir": os.path.join(self.tmp, "home-leases")}, self.home_settings())
        self.processes, self.releases, self.count = [], [], 0
        self.addCleanup(self.stop_all)

    def home_settings(self):
        return os.path.join(self.home, ".config", "director", "sql-lease.json")

    def project_path(self):
        return os.path.join(self.tmp, ".process", "project.json")

    def write_project(self, project):
        """Writes `project` as the synthetic project.json, its sqlPools given a leaseDir in this temporary folder
        when it names none, so a run that misses the settings never leases outside it."""
        pools = project.get("sqlPools") if isinstance(project, dict) else None
        if isinstance(pools, dict) and "leaseDir" not in pools:
            project = dict(project, sqlPools=dict(pools, leaseDir=os.path.join(self.tmp, "project-leases")))
        write_json(self.project_path(), project)

    def write_settings(self, settings, path=None):
        path = path or self.settings_path
        os.makedirs(os.path.dirname(path), exist_ok=True)
        write_json(path, settings)

    def env(self, **extra):
        found = {key: value for key, value in os.environ.items() if key not in (SETTINGS_FOLDER, VARIABLE)}
        found.update({SETTINGS_FOLDER: self.settings_dir, "HOME": self.home, "TMPDIR": self.temporary})
        found.update(extra)
        return found

    def first_line(self, process):
        """The first stderr line of `process`, waited for up to LIMIT seconds."""
        ready = select.select([process.stderr], [], [], LIMIT)[0]
        self.assertTrue(ready, "timed out waiting for a stderr line")
        return process.stderr.readline().rstrip("\n")

    def wait_gone(self, pid):
        """Waits up to EXIT seconds for the process `pid` to be gone."""
        end = time.monotonic() + EXIT
        while alive(pid) and time.monotonic() < end:
            time.sleep(0.02)

    def start(self, args, env=None, program=None, cwd=None):
        process = subprocess.Popen((program or [sys.executable, "-I", "-B", self.script]) + args, cwd=cwd or self.tmp,
                                   env=env or self.env(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                   preexec_fn=default_interrupt)
        self.processes.append(process)
        return process

    def lease(self, args, env=None, program=None, cwd=None):
        """(exit code, stdout, stderr lines) of sql-lease on `args`."""
        return self.finish(self.start(args, env, program, cwd))

    def finish(self, process):
        out, err = process.communicate(timeout=LIMIT)
        return process.returncode, out, err.splitlines()

    def hold(self, task="t1", env=None, program=None):
        """A sql-lease run holding a HOLD: (the process, the HOLD's pid, its pool, its release file)."""
        self.count += 1
        ready = os.path.join(self.tmp, "ready-%d" % self.count)
        release = os.path.join(self.tmp, "release-%d" % self.count)
        self.releases.append(release)
        hold = os.path.join(self.tmp, "hold.py")
        if not os.path.exists(hold):
            with open(hold, "w") as f:
                f.write(HOLD)
        process = self.start(["run", "--task", task, sys.executable, "-I", hold, ready, release], env, program)
        end = time.monotonic() + LIMIT
        while not os.path.exists(ready):
            self.assertLess(time.monotonic(), end, "timed out waiting for %s" % ready)
            time.sleep(0.02)
        with open(ready) as f:
            pid, pool = f.read().split(" ")
        return process, int(pid), pool, release

    def signal_hold(self, number):
        """(exit code, stdout, stderr lines, whether it ended within EXIT seconds, whether the HOLD outlived it) after
        a sql-lease run holding a HOLD gets signal `number`."""
        process, pid, pool, release = self.hold()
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
        open(release, "w").close()
        return self.finish(process) + (ended, outlived)

    def stop_all(self):
        for release in self.releases:
            open(release, "w").close()
        for process in self.processes:
            try:
                process.communicate(timeout=LIMIT)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()

    def wrapped_env(self):
        """The environment of a run through the wrapper: the interpreter under test is first on PATH."""
        shim = os.path.join(self.tmp, "bin")
        if not os.path.exists(shim):
            os.mkdir(shim)
            with open(os.path.join(shim, "python3"), "w") as f:
                f.write('#!/bin/sh\nexec "%s" "$@"\n' % sys.executable)
            os.chmod(os.path.join(shim, "python3"), 0o755)
        return self.env(PATH=shim + os.pathsep + os.environ.get("PATH", ""))

    def lease_text(self, pool, folder=None):
        with open(os.path.join(folder or self.lease_dir, pool)) as f:
            return f.read()


class LeaseTests(TreeCase):
    """run: a task takes an exclusive lease on one pool, in turn, and the command sees its name."""

    def test_a_lease_takes_the_first_pool_and_sets_the_pool_variable(self):
        process, pid, pool, release = self.hold("task-1")
        record = json.loads(self.lease_text("p1"))
        open(release, "w").close()
        self.assertEqual(("p1", {"pid": process.pid, "task": "task-1"}, (0, "", [])),
                         (pool, record, self.finish(process)))

    def test_a_second_lease_takes_the_next_pool_never_the_held_one(self):
        first = self.hold("task-1")
        second = self.hold("task-2")
        self.assertEqual(("p1", "p2"), (first[2], second[2]))

    def test_a_lease_of_a_held_pool_is_refused_naming_each_holder(self):
        self.write_settings({"leaseDir": self.lease_dir, "poolCount": 1})
        first = self.hold("task-1")
        self.assertEqual((3, "", ["sql-lease: refused after waiting 0 s: all 1 pools are held: p1 pid %d task task-1"
                                  % first[0].pid]), self.lease(["run"] + PRINT_POOL))

    def test_five_task_pools_all_held_refuse_a_sixth_and_never_lease_the_reviewer_pool(self):
        held = [self.hold("task-%d" % number) for number in range(1, 6)]
        code, out, err = self.lease(["run", "--task", "task-6"] + PRINT_POOL)
        self.assertEqual((["p1", "p2", "p3", "p4", "p5"], 3, ""), ([h[2] for h in held], code, out))
        self.assertFalse(os.path.exists(os.path.join(self.lease_dir, "rv")))

    def test_a_waiting_lease_takes_the_pool_once_it_is_released(self):
        self.write_settings({"leaseDir": self.lease_dir, "poolCount": 1})
        process, pid, pool, release = self.hold()
        waiting = self.start(["run", "--wait", "%d" % LIMIT] + PRINT_POOL)
        line = self.first_line(waiting)
        open(release, "w").close()
        self.finish(process)
        code, out, err = self.finish(waiting)
        self.assertEqual((0, "p1\n", "sql-lease: waiting up to %d s: all 1 pools are held: p1 pid %d task t1"
                          % (LIMIT, process.pid)), (code, out, line))


class ReleaseTests(TreeCase):
    """run: the lease is released when the command exits, fails or is interrupted."""

    def test_the_lease_is_released_when_the_command_exits(self):
        self.assertEqual((0, "p1\n", []), self.lease(["run"] + PRINT_POOL))
        self.assertEqual("", self.lease_text("p1"))
        self.assertEqual((0, "p1\n", []), self.lease(["run"] + PRINT_POOL))

    def test_the_lease_is_released_when_the_command_fails_with_its_exit_code(self):
        self.assertEqual((7, "", []), self.lease(["run", sys.executable, "-I", "-c", "raise SystemExit(7)"]))
        self.assertEqual((0, "p1\n", []), self.lease(["run"] + PRINT_POOL))

    def test_a_command_that_cant_start_exits_127_and_releases_the_lease(self):
        code, out, err = self.lease(["run", os.path.join(self.tmp, "missing")])
        self.assertEqual((127, "", 1, ""), (code, out, len(err), self.lease_text("p1")))

    def signal_holder(self, number):
        """signal_hold(number), then the p1 record."""
        return self.signal_hold(number) + (self.lease_text("p1"),)

    def test_an_interrupt_kills_the_command_and_releases_the_lease(self):
        self.assertEqual((130, "", [], True, False, ""), self.signal_holder(signal.SIGINT))
        self.assertEqual((0, "p1\n", []), self.lease(["run"] + PRINT_POOL))

    def test_sigterm_kills_the_command_and_releases_the_lease(self):
        self.assertEqual((143, "", [], True, False, ""), self.signal_holder(signal.SIGTERM))

    def test_sighup_kills_the_command_and_releases_the_lease(self):
        self.assertEqual((129, "", [], True, False, ""), self.signal_holder(signal.SIGHUP))

    def test_sigkill_of_the_holder_frees_the_pool_for_the_next_lease(self):
        process, pid, pool, release = self.hold("gone")
        process.kill()
        process.wait()
        os.kill(pid, signal.SIGKILL)
        self.wait_gone(pid)
        code, out, err = self.lease(["run"] + PRINT_POOL)
        self.assertEqual((0, "p1\n", ["sql-lease: reclaimed p1 pid %d task gone from a stale holder that is gone"
                                      % process.pid]), (code, out, err))

    def test_sigkill_of_only_the_holder_keeps_the_pool_held_while_the_command_runs(self):
        self.write_settings({"leaseDir": self.lease_dir, "poolCount": 1})
        process, pid, pool, release = self.hold("kept")
        process.kill()
        process.wait()
        refused = self.lease(["run"] + PRINT_POOL)
        command_alive = alive(pid)
        open(release, "w").close()
        self.wait_gone(pid)
        self.assertEqual(((3, "", ["sql-lease: refused after waiting 0 s: all 1 pools are held: p1 pid %d task kept"
                                   % process.pid]), True), (refused, command_alive))

    def test_an_interrupt_while_waiting_holds_nothing(self):
        self.write_settings({"leaseDir": self.lease_dir, "poolCount": 1})
        first = self.hold()
        waiting = self.start(["run", "--wait", "%d" % LIMIT] + PRINT_POOL)
        line = self.first_line(waiting)
        waiting.send_signal(signal.SIGINT)
        code, out, err = self.finish(waiting)
        self.assertEqual((130, "", True, 0), (code, out, line.startswith("sql-lease: waiting up to "), len(err)))
        self.assertEqual(json.dumps({"pid": first[0].pid, "task": "t1"}), self.lease_text("p1"))


class SpawnSignalTests(TreeCase):
    """Actual wrapper signal boundaries, with real owned children and deterministic injection."""

    def boundary(self, number, stage, probe_fails=False):
        report = os.path.join(self.tmp, "boundary.json")
        ready = os.path.join(self.tmp, "child.json")
        child = os.path.join(self.tmp, "signal-child.py")
        with open(child, "w") as f:
            f.write("import json, os, signal, subprocess, sys, time\n"
                    "descendant = subprocess.Popen([sys.executable, '-I', '-c', 'import time; time.sleep(60)'])\n"
                    "with open(sys.argv[1] + '.tmp', 'w') as f:\n"
                    "    json.dump([os.getpid(), descendant.pid, sorted(signal.pthread_sigmask(signal.SIG_BLOCK, []))], f)\n"
                    "os.replace(sys.argv[1] + '.tmp', sys.argv[1])\n"
                    "time.sleep(8)\n")
        driver = os.path.join(self.tmp, "boundary-driver.py")
        with open(driver, "w") as f:
            f.write("import ast, json, os, runpy, signal, subprocess, sys, time\n"
                    "number, stage, report, ready, probe_fails = %r, %r, %r, %r, %r\n"
                    % (int(number), stage, report, ready, probe_fails))
            f.write(inspect.getsource(living))
            f.write("real_popen, real_killpg, real_signal = subprocess.Popen, os.killpg, signal.signal\n"
                    "owned = []\n"
                    "generation, injected = {}, False\n"
                    "def inject(): os.kill(os.getpid(), number)\n"
                    "def sethandler(sig, handler):\n"
                    "    global injected\n"
                    "    if callable(handler) and handler.__name__ == '<lambda>':\n"
                    "        generation[sig] = generation.get(sig, 0) + 1\n"
                    "        if generation[sig] == 2 and sig == signal.SIGINT and not injected:\n"
                    "            if stage == 'cleanup-before':\n"
                    "                injected = True\n"
                    "                inject()\n"
                    "            if stage == 'cleanup-after':\n"
                    "                result = real_signal(sig, handler)\n"
                    "                injected = True\n"
                    "                inject()\n"
                    "                return result\n"
                    "    return real_signal(sig, handler)\n"
                    "def popen(command, *args, **kwargs):\n"
                    "    if not any(str(a).endswith('signal-child.py') for a in command):\n"
                    "        return real_popen(command, *args, **kwargs)\n"
                    "    if stage == 'before': inject()\n"
                    "    process = real_popen(command, *args, **kwargs)\n"
                    "    owned.append(process)\n"
                    "    deadline = time.monotonic() + 4\n"
                    "    while not os.path.exists(ready) and time.monotonic() < deadline: time.sleep(.01)\n"
                    "    if stage in ('returned', 'cleanup', 'cleanup-before', 'cleanup-after', 'except-enter'): inject()\n"
                    "    if stage == 'wait':\n"
                    "        real_wait = process.wait\n"
                    "        def wait(*a, **kw):\n"
                    "            process.wait = real_wait\n"
                    "            inject()\n"
                    "            return real_wait(*a, **kw)\n"
                    "        process.wait = wait\n"
                    "    return process\n"
                    "def killpg(pid, sig):\n"
                    "    if stage == 'cleanup': inject()\n"
                    "    return real_killpg(pid, sig)\n"
                    "subprocess.Popen, os.killpg = popen, killpg\n"
                    "signal.signal = sethandler\n"
                    "index = next(i for i, a in enumerate(sys.argv) if a.endswith('sql-lease.py'))\n"
                    "sys.argv = sys.argv[index:]\n"
                    "with open(sys.argv[0]) as source: tree = ast.parse(source.read())\n"
                    "run = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'run')\n"
                    "boundary = next(n for n in ast.walk(run) if isinstance(n, ast.ExceptHandler)).body[0].lineno\n"
                    "def trace(frame, event, arg):\n"
                    "    global injected\n"
                    "    if stage in ('except-enter', 'wait') and not injected and event == 'line' and frame.f_code.co_filename == sys.argv[0] and frame.f_code.co_name == 'run' and boundary <= frame.f_lineno <= boundary + 2:\n"
                    "        injected = True\n"
                    "        inject()\n"
                    "    return trace\n"
                    "sys.settrace(trace)\n"
                    "try: runpy.run_path(sys.argv[0], run_name='__main__')\n"
                    "finally:\n"
                    "    leaked, error = [], None\n"
                    "    try:\n"
                    "        try:\n"
                    "            leaked = [p.pid for p in owned if p.poll() is None]\n"
                    "            if probe_fails: raise RuntimeError('forced probe failure')\n"
                    "            if os.path.exists(ready):\n"
                    "                with open(ready) as f: descendant = json.load(f)[1]\n"
                    "                end = time.monotonic() + 5\n"
                    "                while living(descendant) and time.monotonic() < end: time.sleep(.05)\n"
                    "                if living(descendant): leaked.append(descendant)\n"
                    "        except Exception as e:\n"
                    "            error = repr(e)\n"
                    "        finally:\n"
                    "            for p in owned:\n"
                    "                try: real_killpg(p.pid, signal.SIGKILL)\n"
                    "                except (ProcessLookupError, PermissionError): pass  # gone, or only zombies are left\n"
                    "                p.wait()\n"
                    "    except Exception as e:\n"
                    "        error = error or repr(e)\n"
                    "    finally:\n"
                    "        with open(report, 'w') as f: json.dump([leaked, injected, error], f)\n")
        env = self.wrapped_env()
        with open(os.path.join(self.tmp, "bin", "python3"), "w") as f:
            f.write('#!/bin/sh\nexec "%s" -I -B "%s" "$@"\n' % (sys.executable, driver))
        result = self.lease(["run", sys.executable, "-I", child, ready], env, ["bash", self.wrapper])
        with open(report) as f:
            leaked, injected, error = json.load(f)
        self.assertIsNone(error, "the driver's probe or cleanup failed: %s" % error)
        if stage in ("except-enter", "wait"):
            self.assertTrue(injected, "the cleanup transition signal must actually be sent")
        descendants_gone, mask = True, []
        if os.path.exists(ready):
            with open(ready) as f:
                pid, descendant, mask = json.load(f)
            self.wait_gone(pid)
            self.wait_gone(descendant)
            descendants_gone = not alive(pid) and not alive(descendant)
            os.unlink(ready)
        return result[0], leaked, descendants_gone, mask, self.lease_text("p1")

    def test_interrupts_at_spawn_registration_and_cleanup_reap_the_command_group(self):
        for stage in ("before", "returned", "wait", "cleanup", "cleanup-before", "cleanup-after", "except-enter"):
            for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
                with self.subTest(stage=stage, signal=number):
                    self.assertEqual((128 + number, [], True, [], ""), self.boundary(number, stage))

    def test_a_failing_probe_is_reported_not_lost(self):
        with self.assertRaises(AssertionError) as caught:
            self.boundary(signal.SIGINT, "before", probe_fails=True)
        self.assertIn("forced probe failure", str(caught.exception))
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "boundary.json")))

    def test_inherited_ignored_sigint_is_handled_by_the_actual_wrapper(self):
        for configured in (True, False):
            self.write_project(PROJECT if configured else {})
            for ignored in (False, True):
                with self.subTest(configured=configured, ignored=ignored):
                    launcher = ("import os, signal, sys; signal.signal(signal.SIGINT, %s); "
                                "os.execv('/bin/bash', ['bash'] + sys.argv[1:])"
                                % ("signal.SIG_IGN" if ignored else "signal.SIG_DFL"))
                    child = "import os, signal, time; os.kill(os.getppid(), signal.SIGINT); time.sleep(.2)"
                    result = self.lease(["run", sys.executable, "-I", "-c", child], self.wrapped_env(),
                                        [sys.executable, "-I", "-c", launcher, self.wrapper])
                    self.assertEqual((130, "", []), result)

    def test_successful_children_inherit_no_blocked_stop_signal_and_keep_their_exit_code(self):
        for code in (0, 7):
            with self.subTest(code=code):
                child = ("import signal; print(sorted(signal.pthread_sigmask(signal.SIG_BLOCK, []))); "
                         "raise SystemExit(%d)" % code)
                self.assertEqual((code, "[]\n", []), self.lease(["run", sys.executable, "-I", "-c", child]))


SLEEPER = "import sys, time; open(sys.argv[1], 'w').close(); time.sleep(8)"
# Starts a grandchild that writes argv[1] + '.g' and sleeps, then writes the grandchild's process ID to argv[1].
PARENT = ("import os, subprocess, sys, time\n"
          "grandchild = subprocess.Popen([sys.executable, '-I', '-c', %r, sys.argv[1] + '.g'])\n"
          "while not os.path.exists(sys.argv[1] + '.g'): time.sleep(.01)\n"
          "open(sys.argv[1] + '.tmp', 'w').write(str(grandchild.pid))\n"
          "os.rename(sys.argv[1] + '.tmp', sys.argv[1])\n"
          "time.sleep(8)\n" % SLEEPER)


class LivingTests(unittest.TestCase):
    """living(pid): a process that exists and is not a zombie, whatever the sandbox lets this test run."""
    WAIT = 5  # seconds any state a test waits for may take

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.count = 0

    def until(self, condition, state):
        end = time.monotonic() + self.WAIT
        while not condition():
            if time.monotonic() > end:
                self.fail("not reached within %d seconds: %s" % (self.WAIT, state))
            time.sleep(0.01)

    def start(self, code):
        """Starts `code` in a new session; returns the process and the ready file it wrote, once it has."""
        self.count += 1
        ready = os.path.join(self.tmp, "ready-%d" % self.count)
        process = subprocess.Popen([sys.executable, "-I", "-c", code, ready], start_new_session=True)
        self.addCleanup(self.reap, process)
        self.until(lambda: os.path.exists(ready), "the child has written its ready file")
        return process, ready

    def reap(self, process):
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass  # the group is gone already, or only zombies are left in it (macOS answers EPERM then)
        try:
            process.wait()
        except ChildProcessError:
            pass  # the child was reaped already, so there is nothing left to wait for

    def gone(self, pid):
        """Linux: whether /proc shows `pid` as a zombie, as being reaped, or not at all."""
        try:
            with open("/proc/%d/stat" % pid) as f:
                return f.read().rsplit(")", 1)[1].split()[0] in ("Z", "X")
        except (FileNotFoundError, ProcessLookupError):
            return True

    def watch(self, pid, child):
        """Registers for the exit of `pid`; returns a function that waits, bounded, until it has exited and not been reaped."""
        if hasattr(select, "kqueue"):
            queue = select.kqueue()
            self.addCleanup(queue.close)
            queue.control([select.kevent(pid, select.KQ_FILTER_PROC, select.KQ_EV_ADD | select.KQ_EV_ONESHOT,
                                         select.KQ_NOTE_EXIT)], 0)
            return lambda: self.assertTrue(queue.control(None, 1, self.WAIT),
                                           "no exit notification for process %d within %d seconds" % (pid, self.WAIT))
        if child:
            return lambda: self.until(lambda: os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT),
                                      "process %d has exited" % pid)
        return lambda: self.until(lambda: self.gone(pid), "process %d has exited" % pid)

    def test_a_running_process_is_living(self):
        """Pins what the old ps probe already did, so it passes before the change too."""
        process, _ = self.start(SLEEPER)
        self.assertTrue(living(process.pid))

    def test_a_killed_unreaped_child_is_not_living(self):
        process, _ = self.start(SLEEPER)
        exited = self.watch(process.pid, True)
        os.killpg(process.pid, signal.SIGKILL)
        exited()
        self.assertTrue(alive(process.pid), "the exited child must still be in the process table, a zombie")
        self.assertFalse(living(process.pid))

    def test_a_killed_orphaned_grandchild_is_not_living(self):
        process, ready = self.start(PARENT)
        with open(ready) as f:
            grandchild = int(f.read())
        exited = self.watch(grandchild, False)
        os.killpg(process.pid, signal.SIGKILL)
        process.wait()
        exited()
        self.assertFalse(living(grandchild))

    def test_a_reaped_process_is_not_living(self):
        process, _ = self.start(SLEEPER)
        os.killpg(process.pid, signal.SIGKILL)
        process.wait()
        self.assertFalse(living(process.pid))


class StaleTests(TreeCase):
    """try_pool: a lease whose holder is gone but whose record remains is reclaimed and reported."""

    def test_a_stale_holder_is_reclaimed_and_reported(self):
        os.makedirs(self.lease_dir, 0o700)
        pid = dead_pid()
        with open(os.path.join(self.lease_dir, "p1"), "w") as f:
            f.write(json.dumps({"pid": pid, "task": "old-task"}))
        self.assertEqual((0, "p1\n", ["sql-lease: reclaimed p1 pid %d task old-task from a stale holder that is gone"
                                      % pid]), self.lease(["run"] + PRINT_POOL))
        self.assertEqual("", self.lease_text("p1"))

    def test_an_unreadable_stale_record_is_reclaimed_without_echoing_it(self):
        os.makedirs(self.lease_dir, 0o700)
        with open(os.path.join(self.lease_dir, "p1"), "w") as f:
            f.write(json.dumps({"pid": 1, "task": "not a label!"}))
        self.assertEqual((0, "p1\n", ["sql-lease: reclaimed p1 an unreadable holder record from a stale holder that "
                                      "is gone"]), self.lease(["run"] + PRINT_POOL))

    def test_a_stale_record_that_isnt_utf8_is_reclaimed_without_echoing_it(self):
        os.makedirs(self.lease_dir, 0o700)
        with open(os.path.join(self.lease_dir, "p1"), "wb") as f:
            f.write(NOT_UTF8)
        self.assertEqual((0, "p1\n", ["sql-lease: reclaimed p1 an unreadable holder record from a stale holder that "
                                      "is gone"]), self.lease(["run", "--task", "t5"] + PRINT_POOL))

    def test_a_stale_record_whose_pid_isnt_a_whole_number_is_never_echoed(self):
        os.makedirs(self.lease_dir, 0o700)
        for pid in [1.5, "7", True, None]:
            with self.subTest(pid=pid):
                with open(os.path.join(self.lease_dir, "p1"), "w") as f:
                    f.write(json.dumps({"pid": pid, "task": "old-task"}))
                self.assertEqual((0, "p1\n", ["sql-lease: reclaimed p1 an unreadable holder record from a stale "
                                              "holder that is gone"]), self.lease(["run"] + PRINT_POOL))


class FreeTests(TreeCase):
    """free: the launch check's "a SQL pool is free" reads the same leases, taking none."""

    def test_free_counts_the_pools_a_task_may_lease(self):
        self.hold()
        self.assertEqual((0, "free: 4 of 5 pools\n", []), self.lease(["free"]))

    def test_free_refuses_with_exit_3_when_every_pool_is_held(self):
        self.write_settings({"leaseDir": self.lease_dir, "poolCount": 2})
        first, second = self.hold("a"), self.hold("b")
        self.assertEqual((3, "", ["sql-lease: no pool is free: all 2 pools are held: p1 pid %d task a; p2 pid %d "
                                  "task b" % (first[0].pid, second[0].pid)]), self.lease(["free"]))

    def test_free_counts_a_pool_whose_stale_record_isnt_utf8_and_leaves_it(self):
        os.makedirs(self.lease_dir, 0o700)
        with open(os.path.join(self.lease_dir, "p1"), "wb") as f:
            f.write(NOT_UTF8)
        self.assertEqual((0, "free: 5 of 5 pools\n", []), self.lease(["free"]))
        with open(os.path.join(self.lease_dir, "p1"), "rb") as f:
            self.assertEqual(NOT_UTF8, f.read())

    def test_free_names_a_held_record_that_isnt_utf8_without_echoing_it(self):
        self.write_settings({"leaseDir": self.lease_dir, "poolCount": 1})
        os.makedirs(self.lease_dir, 0o700)
        with open(os.path.join(self.lease_dir, "p1"), "wb") as f:
            f.write(NOT_UTF8)
            f.flush()
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual((3, "", ["sql-lease: no pool is free: all 1 pools are held: p1 an unreadable holder "
                                      "record"]), self.lease(["free"]))

    def test_free_takes_no_lease(self):
        self.write_settings({"leaseDir": self.lease_dir, "poolCount": 1})
        self.lease(["free"])
        self.assertEqual((0, "p1\n", []), self.lease(["run"] + PRINT_POOL))
        self.assertEqual("", self.lease_text("p1"))


class SettingsTests(TreeCase):
    """load_settings and leasable: the machine settings are read again at every call."""

    def test_with_no_poolCount_or_reviewerPool_every_pool_is_leasable(self):
        pools = dict(PROJECT["sqlPools"], pools=["p1", "p2"])
        del pools["poolCount"], pools["reviewerPool"]
        self.write_project(dict(PROJECT, sqlPools=pools))
        self.write_settings({"leaseDir": self.lease_dir})
        self.assertEqual((0, "free: 2 of 2 pools\n", []), self.lease(["free"]))

    def test_a_pool_count_lowered_between_two_calls_refuses_the_second(self):
        held = [self.hold("task-%d" % number) for number in range(1, 5)]
        self.assertEqual((0, "free: 1 of 5 pools\n", []), self.lease(["free"]))
        self.write_settings({"leaseDir": self.lease_dir, "poolCount": 4})
        self.assertEqual(3, self.lease(["free"])[0])
        self.assertEqual((3, ""), self.lease(["run"] + PRINT_POOL)[:2])
        self.assertEqual(4, len(held))

    def test_a_reviewer_pool_changed_in_the_settings_is_never_leased(self):
        self.write_settings({"leaseDir": self.lease_dir, "poolCount": 2, "reviewerPool": "p1"})
        self.assertEqual((0, "p2\n", []), self.lease(["run"] + PRINT_POOL))

    def test_project_json_pool_count_is_the_default(self):
        self.write_project(dict(PROJECT, sqlPools=dict(PROJECT["sqlPools"], poolCount=2)))
        self.assertEqual((0, "free: 2 of 2 pools\n", []), self.lease(["free"]))

    def test_no_pool_count_anywhere_leases_every_pool_but_the_reviewer_pool(self):
        pools = {key: value for key, value in PROJECT["sqlPools"].items() if key != "poolCount"}
        self.write_project(dict(PROJECT, sqlPools=pools))
        self.assertEqual((0, "free: 5 of 5 pools\n", []), self.lease(["free"]))

    def test_a_project_pool_count_of_0_refuses_and_touches_no_folder(self):
        self.write_project(dict(PROJECT, sqlPools=dict(PROJECT["sqlPools"], poolCount=0)))
        self.assertEqual((3, "", ["sql-lease: no pool is free: all 0 pools are held"]), self.lease(["free"]))
        self.assertEqual((3, "", ["sql-lease: refused after waiting 0 s: all 0 pools are held"]),
                         self.lease(["run"] + PRINT_POOL))
        self.assertFalse(os.path.exists(self.lease_dir))

    def test_a_pool_count_raised_while_a_lease_waits_is_used_at_its_next_try(self):
        self.write_settings({"leaseDir": self.lease_dir, "poolCount": 1})
        self.hold()
        waiting = self.start(["run", "--wait", "%d" % EXIT] + PRINT_POOL)
        self.first_line(waiting)
        self.write_settings({"leaseDir": self.lease_dir, "poolCount": 2})
        self.assertEqual((0, "p2\n", []), self.finish(waiting))

    def test_with_no_folder_variable_a_nested_lease_reads_the_same_default_settings(self):
        self.write_settings({"leaseDir": self.lease_dir, "poolCount": 1}, self.home_settings())
        for value in [None, ""]:
            with self.subTest(value=value):
                env = self.env()
                del env[SETTINGS_FOLDER]
                if value is not None:
                    env[SETTINGS_FOLDER] = value
                outer = self.start(["run", sys.executable, "-I", "-B", self.script, "run"] + PRINT_POOL, env)
                self.assertEqual((3, "", ["sql-lease: refused after waiting 0 s: all 1 pools are held: p1 pid %d task "
                                          "unnamed" % outer.pid]), self.finish(outer))

    def test_a_relative_settings_folder_is_refused(self):
        for folder in ["relative", os.path.join("relative", ".config", "director")]:
            # each relative folder holds usable settings, so only the absolute-path rule can refuse it
            os.makedirs(os.path.join(self.tmp, folder), exist_ok=True)
            shutil.copy(self.settings_path, os.path.join(self.tmp, folder, "sql-lease.json"))
        rows = [({SETTINGS_FOLDER: "relative"}, "relative"),
                ({SETTINGS_FOLDER: "", "HOME": "relative"}, os.path.join("relative", ".config", "director"))]
        for extra, folder in rows:
            with self.subTest(extra=extra):
                self.assertEqual((2, "", ["sql-lease: settings folder %s must be an absolute path" % folder]),
                                 self.lease(["run"] + PRINT_POOL, self.env(**extra)))
        self.assertFalse(os.path.exists(self.lease_dir))

    def test_no_settings_file_uses_the_project_json_defaults(self):
        os.remove(self.settings_path)
        leases = os.path.join(self.tmp, "project-leases-<uid>")
        self.write_project(dict(PROJECT, sqlPools=dict(PROJECT["sqlPools"], poolCount=2, leaseDir=leases)))
        self.assertEqual((0, "p1\n", []), self.lease(["run"] + PRINT_POOL))
        self.assertEqual("", self.lease_text("p1", leases.replace("<uid>", str(os.getuid()))))

    def test_the_settings_lease_folder_overrides_project_json(self):
        project_leases = os.path.join(self.tmp, "project-leases")
        self.write_project(dict(PROJECT, sqlPools=dict(PROJECT["sqlPools"], leaseDir=project_leases)))
        self.assertEqual((0, "p1\n", []), self.lease(["run"] + PRINT_POOL))
        self.assertEqual((True, True), (os.path.exists(os.path.join(self.lease_dir, "p1")),
                                        os.path.exists(os.path.join(project_leases, "p1"))))

    def test_a_project_left_with_no_pools_while_a_lease_waits_refuses_it_when_the_wait_runs_out(self):
        self.write_settings({"leaseDir": self.lease_dir, "poolCount": 1})
        self.hold()
        waiting = self.start(["run", "--wait", "2"] + PRINT_POOL)
        self.first_line(waiting)
        self.write_project(MINIMAL)
        self.assertEqual((3, "", ["sql-lease: refused after waiting 2 s: all 0 pools are held"]),
                         self.finish(waiting))

    def test_settings_broken_while_a_lease_waits_exit_2(self):
        self.write_settings({"leaseDir": self.lease_dir, "poolCount": 1})
        self.hold()
        waiting = self.start(["run", "--wait", "%d" % EXIT] + PRINT_POOL)
        self.first_line(waiting)
        self.write_settings("{")
        self.assertEqual((2, "", ["sql-lease: settings %s is not JSON" % self.settings_path]), self.finish(waiting))

    def test_settings_refusals_exit_2_naming_the_rule(self):
        path = self.settings_path
        rows = [
            ({"poolCount": 7}, "settings %s: %s" % (path, POOL_COUNT_RULE)),
            ({"poolCount": 6}, "settings %s: %s" % (path, POOL_COUNT_RULE)),
            ({"poolCount": -1}, "settings %s: %s" % (path, POOL_COUNT_RULE)),
            ({"poolCount": True}, "settings %s: %s" % (path, POOL_COUNT_RULE)),
            ({"poolCount": 2.0}, "settings %s: %s" % (path, POOL_COUNT_RULE)),
            ({"reviewerPool": "Bad"}, "settings %s: reviewerPool must be a pool name matching sqlPools.namePattern" % path),
            ({"reviewerPool": 1}, "settings %s: reviewerPool must be a pool name matching sqlPools.namePattern" % path),
            ({"leaseDir": "relative"}, "settings %s: leaseDir must be an absolute path" % path),
            ({"leaseDir": 1}, "settings %s: leaseDir must be an absolute path" % path),
            ({"leaseDir": "/x\u0000y"}, "settings %s: leaseDir must be an absolute path" % path),
            ({"slots": 1}, "settings %s: unknown keys slots" % path),
            ("[]", "settings %s is not a JSON object" % path),
            ("{", "settings %s is not JSON" % path),
        ]
        for settings, message in rows:
            with self.subTest(settings=settings):
                self.write_settings(settings)
                self.assertEqual((2, "", ["sql-lease: " + message]), self.lease(["free"]))
                self.assertEqual((2, "", ["sql-lease: " + message]), self.lease(["run"] + PRINT_POOL))

    def test_a_settings_file_linked_to_a_missing_file_exits_2(self):
        os.remove(self.settings_path)
        os.symlink(os.path.join(self.tmp, "missing"), self.settings_path)
        self.assertEqual((2, "", ["sql-lease: settings %s can't be read: No such file or directory"
                                  % self.settings_path]), self.lease(["free"]))

    def test_a_settings_folder_that_is_a_file_or_an_unreadable_settings_file_exits_2(self):
        folder = os.path.join(self.tmp, "a-file")
        open(folder, "w").close()
        os.chmod(self.settings_path, 0)
        project_leases = os.path.join(self.tmp, "project-leases")  # where a run that drops the settings would lease
        self.write_project(dict(PROJECT, sqlPools=dict(PROJECT["sqlPools"], leaseDir=project_leases)))
        rows = [({SETTINGS_FOLDER: folder}, "settings %s can't be read: Not a directory"
                 % os.path.join(folder, "sql-lease.json")),
                ({}, "settings %s can't be read: Permission denied" % self.settings_path)]
        for extra, message in rows:
            with self.subTest(extra=extra):
                self.assertEqual((2, "", ["sql-lease: " + message]), self.lease(["free"], self.env(**extra)))
        self.assertFalse(os.path.exists(project_leases))

    def test_a_settings_file_that_is_a_fifo_or_links_to_one_is_refused(self):
        fifo = os.path.join(self.tmp, "fifo")
        os.mkfifo(fifo, 0o600)
        for make in [lambda: os.mkfifo(self.settings_path, 0o600), lambda: os.symlink(fifo, self.settings_path)]:
            with self.subTest(make=make):
                os.remove(self.settings_path)
                make()
                self.assertEqual((2, "", ["sql-lease: settings %s is not an ordinary file" % self.settings_path]),
                                 self.lease(["free"]))

    def test_a_settings_file_that_is_a_folder_or_links_to_one_is_refused(self):
        folder = os.path.join(self.tmp, "a-folder")
        os.mkdir(folder)
        os.remove(self.settings_path)
        os.mkdir(self.settings_path)
        made = self.lease(["free"])
        os.rmdir(self.settings_path)
        os.symlink(folder, self.settings_path)
        linked = self.lease(["run"] + PRINT_POOL)
        refused = (2, "", ["sql-lease: settings %s is not an ordinary file" % self.settings_path])
        self.assertEqual((refused, refused, False), (made, linked, os.path.exists(self.lease_dir)))

    def test_a_settings_file_refused_as_a_folder_leaves_no_descriptor_open(self):
        spec = importlib.util.spec_from_file_location("sql_lease", self.script)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        os.remove(self.settings_path)
        os.mkdir(self.settings_path)
        before = os.open(os.devnull, os.O_RDONLY)
        os.close(before)
        try:
            module.read_json(self.settings_path, "settings")
            raised = None
        except Exception as error:
            raised = type(error).__name__
        after = os.open(os.devnull, os.O_RDONLY)
        os.close(after)
        self.assertEqual(("Failure", before), (raised, after))

    def test_the_built_in_lease_folder_is_in_the_temporary_folder_unless_project_json_names_one(self):
        os.remove(self.settings_path)
        default = os.path.join(self.tmp, "temporary", "sql-lease-%d" % os.getuid())
        write_json(self.project_path(), PROJECT)  # sqlPools names no leaseDir
        built_in = self.lease(["run"] + PRINT_POOL), os.path.exists(os.path.join(default, "p1"))
        shutil.rmtree(default, True)
        leases = os.path.join(self.tmp, "named-leases")
        self.write_project(dict(PROJECT, sqlPools=dict(PROJECT["sqlPools"], leaseDir=leases)))
        named = self.lease(["run"] + PRINT_POOL), os.path.exists(os.path.join(leases, "p1")), os.path.exists(default)
        self.assertEqual((((0, "p1\n", []), True), ((0, "p1\n", []), True, False)), (built_in, named))

    def test_a_settings_file_linked_to_a_device_is_refused(self):
        os.remove(self.settings_path)
        os.symlink("/dev/zero", self.settings_path)
        self.assertEqual((2, "", ["sql-lease: settings %s is not an ordinary file" % self.settings_path]),
                         self.lease(["free"]))

    def test_every_pool_count_from_minus_1_to_8_is_accepted_only_within_the_pools(self):
        for count in range(-1, 9):
            with self.subTest(count=count):
                self.write_settings({"leaseDir": self.lease_dir, "poolCount": count})
                code, out, err = self.lease(["free"])
                expected = (0, "free: %d of %d pools\n" % (count, count)) if 1 <= count <= 5 else \
                    (3, "") if count == 0 else (2, "")
                self.assertEqual(expected, (code, out))


class NoPoolsTests(TreeCase):
    """main: a project with no SQL pools skips leasing cleanly."""
    project = MINIMAL

    def test_run_without_sql_pools_runs_the_command_with_no_lease_and_no_added_output(self):
        self.assertEqual((5, "None\n", []), self.lease(["run", "--task", "t"] + PRINT_POOL[:-1]
                                                       + [PRINT_POOL[-1] + "; raise SystemExit(5)"]))
        self.assertFalse(os.path.exists(self.lease_dir))

    def test_sigterm_or_sighup_without_sql_pools_kills_the_command(self):
        for number, code in [(signal.SIGTERM, 143), (signal.SIGHUP, 129)]:
            with self.subTest(number=number):
                self.assertEqual((code, "", [], True, False), self.signal_hold(number))

    def test_free_without_sql_pools_reports_none_configured_and_exits_0(self):
        self.assertEqual((0, "free: no SQL pools configured\n", []), self.lease(["free"]))

    def test_sql_pools_without_a_pool_list_skips_leasing(self):
        self.write_project(dict(MINIMAL, sqlPools={"variable": VARIABLE, "namePattern": ".*",
                                                   "containerPattern": "x", "sessions": ["a"]}))
        self.assertEqual((0, "None\n", []), self.lease(["run"] + PRINT_POOL))


class ProjectRefusalTests(TreeCase):
    """load_pools: a sqlPools that breaks the rules is refused before anything is leased."""

    def test_project_refusals_exit_2_naming_the_rule(self):
        project = os.path.join(self.tmp, ".process", "project.json")
        pools = PROJECT["sqlPools"]
        rows = [
            (dict(pools, pools=[]), "sqlPools.pools must be a list of distinct names matching sqlPools.namePattern"),
            (dict(pools, pools="p1"), "sqlPools.pools must be a list of distinct names matching sqlPools.namePattern"),
            (dict(pools, pools=["p1", "p1"]),
             "sqlPools.pools must be a list of distinct names matching sqlPools.namePattern"),
            (dict(pools, pools=["P1"]), "sqlPools.pools must be a list of distinct names matching sqlPools.namePattern"),
            (dict(pools, pools=["p1/x"]),
             "sqlPools.pools must be a list of distinct names matching sqlPools.namePattern"),
            (dict(pools, namePattern="("), "sqlPools.namePattern must be a regular expression"),
            (dict(pools, variable="A=B"), "sqlPools.variable must be an environment variable name"),
            (dict(pools, variable=""), "sqlPools.variable must be an environment variable name"),
            (dict(pools, variable="A\u0000B"), "sqlPools.variable must be an environment variable name"),
            (dict(pools, namePattern=".*", pools=["p\u00001"]),
             "sqlPools.pools must be a list of distinct names matching sqlPools.namePattern"),
            (dict(pools, namePattern=".*", pools=["."]),
             "sqlPools.pools must be a list of distinct names matching sqlPools.namePattern"),
            (dict(pools, namePattern=".*", pools=[".."]),
             "sqlPools.pools must be a list of distinct names matching sqlPools.namePattern"),
            (dict(pools, leaseDir="leases"), "sqlPools.leaseDir must be an absolute path"),
            (dict(pools, poolCount=5.0), "sqlPools.%s" % POOL_COUNT_RULE),
            (dict(pools, poolCount=7), "sqlPools.%s" % POOL_COUNT_RULE),
            (dict(pools, poolCount=6), "sqlPools.%s" % POOL_COUNT_RULE),
            (dict(pools, reviewerPool="R"), "sqlPools.reviewerPool must be a pool name matching sqlPools.namePattern"),
            ("x", "sqlPools must be an object"),
        ]
        for value, message in rows:
            with self.subTest(value=value):
                self.write_project(dict(MINIMAL, sqlPools=value))
                self.assertEqual((2, "", ["sql-lease: project.json %s: %s" % (project, message)]),
                                 self.lease(["free"]))
                self.assertEqual((2, "", ["sql-lease: project.json %s: %s" % (project, message)]),
                                 self.lease(["run"] + PRINT_POOL))

    def test_every_printable_ascii_pool_name_is_leased_only_when_it_matches_the_name_pattern(self):
        accepted = []
        for character in string.printable:
            self.write_project(dict(PROJECT, sqlPools=dict(PROJECT["sqlPools"], pools=[character], poolCount=1,
                                                           reviewerPool="rv")))
            if self.lease(["free"])[0] == 0:
                accepted.append(character)
        self.assertEqual(sorted(string.ascii_lowercase + string.digits), sorted(accepted))

    def test_a_pool_name_that_leaves_the_lease_folder_is_refused_whatever_the_name_pattern(self):
        project = os.path.join(self.tmp, ".process", "project.json")
        for name in ["../x", "a/b", ".", ".."]:
            with self.subTest(name=name):
                self.write_project(dict(MINIMAL, sqlPools=dict(PROJECT["sqlPools"], namePattern=".*", pools=[name],
                                                               poolCount=1)))
                self.assertEqual((2, "", ["sql-lease: project.json %s: sqlPools.pools must be a list of distinct "
                                          "names matching sqlPools.namePattern" % project]),
                                 self.lease(["run"] + PRINT_POOL))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "x")))


class UsageTests(TreeCase):
    """main: bad arguments exit 2 with USAGE, leasing and running nothing."""

    def test_bad_arguments_exit_2_with_usage(self):
        rows = [[], ["lease"], ["free", "x"], ["run"], ["run", "--wait"], ["run", "--wait", "-1", "x"],
                ["run", "--wait", "1"], ["run", "--task", "bad label", "x"], ["run", "--task", "-x", "x"],
                ["run", "-x"], ["run", "--task"]]
        for args in rows:
            with self.subTest(args=args):
                self.assertEqual((2, "", [USAGE]), self.lease(args))
        self.assertFalse(os.path.exists(self.lease_dir))

    def test_the_wrapper_runs_the_script(self):
        self.assertEqual((0, "p1\n", []), self.lease(["run"] + PRINT_POOL, self.wrapped_env(), ["bash", self.wrapper]))


class SecrecyTests(TreeCase):
    """record and describe: no password, argument or environment value reaches a lease file or the output."""

    def test_a_password_in_the_arguments_or_environment_is_never_written_or_printed(self):
        self.write_settings({"leaseDir": self.lease_dir, "poolCount": 1})
        env = self.env(SYNTHETIC_SA_PASSWORD=SECRET)
        process, pid, pool, release = self.hold("task-1", env)
        refused = self.lease(["run", sys.executable, "-I", "-c", "pass", SECRET], env)
        texts = [self.lease_text("p1"), refused[1]] + refused[2] + [self.lease(["free"], env)[1]]
        open(release, "w").close()
        done = self.finish(process)
        self.assertEqual((3, [], 0), (refused[0], [text for text in texts if SECRET in text], done[0]))
        self.assertNotIn(SECRET, done[1] + "".join(done[2]))


class FolderTests(TreeCase):
    """open_folder and try_pool: the lease folder is this user's, 0700; each lease file is ordinary, 0600."""

    def test_the_folder_is_made_0700_and_each_lease_file_0600(self):
        self.lease(["run"] + PRINT_POOL)
        self.assertEqual((0o700, 0o600), (stat.S_IMODE(os.stat(self.lease_dir).st_mode),
                                          stat.S_IMODE(os.stat(os.path.join(self.lease_dir, "p1")).st_mode)))

    def test_a_folder_open_to_other_users_is_refused(self):
        os.makedirs(self.lease_dir)
        os.chmod(self.lease_dir, 0o755)
        self.assertEqual((2, "", ["sql-lease: %s is open to other users (mode 0755)" % self.lease_dir]),
                         self.lease(["run"] + PRINT_POOL))

    def test_a_folder_open_by_one_group_or_other_bit_is_refused(self):
        os.makedirs(self.lease_dir)
        for mode in [0o701, 0o710, 0o740]:
            with self.subTest(mode=oct(mode)):
                os.chmod(self.lease_dir, mode)
                self.assertEqual((2, "", ["sql-lease: %s is open to other users (mode %04o)" % (self.lease_dir, mode)]),
                                 self.lease(["free"]))

    def test_a_folder_owned_by_another_user_is_refused_naming_its_owner(self):
        self.write_settings({"leaseDir": "/usr"})
        self.assertEqual((2, "", ["sql-lease: /usr isn't this user's; it belongs to %s" % owner_text(0)]),
                         self.lease(["free"]))

    def test_a_folder_that_cannot_be_made_in_a_parent_this_user_cannot_write_is_refused_naming_the_parent(self):
        root = os.path.join(self.tmp, "root")
        os.mkdir(root)
        os.chmod(root, 0o555)
        self.write_settings({"leaseDir": os.path.join(root, "leases")})
        try:
            self.assertEqual((2, "", ["sql-lease: %s can't be made in %s, which belongs to %s (mode 0555): "
                                      "Permission denied" % (os.path.join(root, "leases"), root,
                                                             owner_text(os.getuid()))]), self.lease(["free"]))
        finally:
            os.chmod(root, 0o700)

    def test_a_folder_two_levels_under_a_folder_this_user_cannot_write_is_refused_naming_the_closest_folder(self):
        root = os.path.join(self.tmp, "root")
        os.mkdir(root)
        os.chmod(root, 0o555)
        self.write_settings({"leaseDir": os.path.join(root, "above", "leases")})
        try:
            self.assertEqual((2, "", ["sql-lease: %s can't be made in %s, which belongs to %s (mode 0555): "
                                      "Permission denied" % (os.path.join(root, "above"), root,
                                                             owner_text(os.getuid()))]), self.lease(["free"]))
        finally:
            os.chmod(root, 0o700)

    def test_a_folder_two_levels_under_a_folder_this_user_cannot_search_is_refused_naming_that_folder(self):
        root = os.path.join(self.tmp, "root")
        os.mkdir(root, 0o600)
        self.write_settings({"leaseDir": os.path.join(root, "above", "leases")})
        try:
            self.assertEqual((2, "", ["sql-lease: %s can't be made in %s, which belongs to %s (mode 0600): "
                                      "Permission denied" % (os.path.join(root, "above"), root,
                                                             owner_text(os.getuid()))]), self.lease(["free"]))
        finally:
            os.chmod(root, 0o700)

    def test_a_parent_that_is_a_file_is_refused_naming_the_parent_alone(self):
        parent = os.path.join(self.tmp, "file")
        open(parent, "w").close()
        self.write_settings({"leaseDir": os.path.join(parent, "leases")})
        self.assertEqual((2, "", ["sql-lease: %s can't be made: File exists" % parent]), self.lease(["free"]))

    def test_a_folder_this_user_cannot_open_is_refused_naming_its_owner(self):
        os.mkdir(self.lease_dir, 0)
        try:
            self.assertEqual((2, "", ["sql-lease: %s can't be opened as a folder: Permission denied; %s belongs to "
                                      "%s (mode 0000)" % (self.lease_dir, self.lease_dir, owner_text(os.getuid()))]),
                             self.lease(["free"]))
        finally:
            os.chmod(self.lease_dir, 0o700)

    def test_a_folder_that_vanishes_is_refused_naming_the_closest_folder_that_exists(self):
        self.assertEqual((2, "", ["sql-lease: %s can't be opened as a folder: No such file or directory; %s belongs to "
                                  "%s (mode 0700)" % (self.lease_dir, self.tmp, owner_text(os.getuid()))]),
                         self.lease(["free"], program=[sys.executable, "-I", "-B", "-c", VANISH, self.script,
                                                       self.lease_dir]))

    def test_a_folder_under_a_link_to_a_folder_this_user_cannot_write_is_refused_naming_the_folder_it_reaches(self):
        target, link = os.path.join(self.tmp, "target"), os.path.join(self.tmp, "link")
        os.mkdir(target)
        os.chmod(target, 0o555)
        os.symlink(target, link)
        self.write_settings({"leaseDir": os.path.join(link, "leases")})
        try:
            self.assertEqual((2, "", ["sql-lease: %s can't be made in %s, which belongs to %s (mode 0555): "
                                      "Permission denied" % (os.path.join(link, "leases"), link,
                                                             owner_text(os.getuid()))]), self.lease(["free"]))
        finally:
            os.chmod(target, 0o700)

    def test_an_owner_with_no_account_name_is_named_by_uid(self):
        root = os.path.join(self.tmp, "root")
        os.mkdir(root)
        os.chmod(root, 0o555)
        self.write_settings({"leaseDir": os.path.join(root, "leases")})
        try:
            self.assertEqual((2, "", ["sql-lease: %s can't be made in %s, which belongs to uid %d (mode 0555): "
                                      "Permission denied" % (os.path.join(root, "leases"), root, os.getuid())]),
                             self.lease(["free"], program=[sys.executable, "-I", "-B", "-c", NO_ACCOUNT, self.script]))
        finally:
            os.chmod(root, 0o700)

    def test_the_lease_folder_is_under_the_project_root_whatever_tmpdir_is(self):
        root = os.path.join(self.tmp, "root")
        os.mkdir(root, 0o700)
        elsewhere = os.path.join(self.tmp, "elsewhere")
        os.mkdir(elsewhere, 0o700)
        self.write_project(dict(PROJECT, sqlPools=dict(PROJECT["sqlPools"], leaseDir=os.path.join(root, "sql-<uid>"))))
        self.write_settings({})  # no machine leaseDir: the project's folder is the settings' folder too
        for row, env in (("TMPDIR as it is", self.env()), ("TMPDIR elsewhere", self.env(TMPDIR=elsewhere))):
            with self.subTest(row=row):
                self.assertEqual((0, "p1\n", []), self.lease(["run"] + PRINT_POOL, env))
                self.assertEqual(["sql-%d" % os.getuid()], os.listdir(root))
                self.assertEqual(["p1"], [name for name in os.listdir(os.path.join(root, "sql-%d" % os.getuid()))
                                          if name == "p1"])
        self.assertEqual([], os.listdir(elsewhere))
        # beside root (and elsewhere) the test's own folders (home, settings and the rest) stay; no other lease folder appears
        self.assertEqual(["elsewhere", "root"], sorted(name for name in os.listdir(self.tmp)
                                                       if name in ("elsewhere",) or name.startswith("root")))

    def test_a_linked_folder_is_refused(self):
        real = os.path.join(self.tmp, "real")
        os.makedirs(real, 0o700)
        os.symlink(real, self.lease_dir)
        code, out, err = self.lease(["free"])
        self.assertEqual((2, ""), (code, out))
        self.assertTrue(err[0].startswith("sql-lease: %s can't be opened as a folder: " % self.lease_dir), err)

    def test_a_lease_file_that_isnt_ordinary_is_refused(self):
        os.makedirs(os.path.join(self.lease_dir, "p1"), 0o700)
        os.chmod(self.lease_dir, 0o700)
        code, out, err = self.lease(["run"] + PRINT_POOL)
        self.assertEqual((2, ""), (code, out))
        self.assertTrue(err[0].startswith("sql-lease: %s can't be opened" % os.path.join(self.lease_dir, "p1")), err)

    def test_a_lease_file_that_is_a_fifo_is_refused(self):
        os.makedirs(self.lease_dir, 0o700)
        os.mkfifo(os.path.join(self.lease_dir, "p1"), 0o600)
        self.assertEqual((2, "", ["sql-lease: %s is not an ordinary file" % os.path.join(self.lease_dir, "p1")]),
                         self.lease(["run"] + PRINT_POOL))

    def lease_file_at(self, mode, text=""):
        """The path of lease file p1, made in a 0700 lease folder holding `text`, then set to `mode`."""
        os.makedirs(self.lease_dir, 0o700, exist_ok=True)
        path = os.path.join(self.lease_dir, "p1")
        with open(path, "w") as f:
            f.write(text)
        os.chmod(path, mode)
        return path

    def test_a_lease_file_others_can_write_is_refused_left_as_it_was_and_runs_nothing(self):
        marker = os.path.join(self.tmp, "ran")
        command = [sys.executable, "-I", "-c", "open(%r, 'w').close()" % marker]
        for mode in [0o666, 0o620, 0o602]:
            with self.subTest(mode=oct(mode)):
                path = self.lease_file_at(mode, "kept")
                self.assertEqual((2, "", ["sql-lease: %s is open to other users' writes (mode %04o)" % (path, mode)]),
                                 self.lease(["run"] + command, self.wrapped_env(), ["bash", self.wrapper]))
                with open(path) as f:
                    self.assertEqual(("kept", mode, False), (f.read(), stat.S_IMODE(os.stat(path).st_mode),
                                                             os.path.exists(marker)))

    def test_free_refuses_a_lease_file_others_can_write(self):
        path = self.lease_file_at(0o666)
        self.assertEqual((2, "", ["sql-lease: %s is open to other users' writes (mode 0666)" % path]),
                         self.lease(["free"], self.wrapped_env(), ["bash", self.wrapper]))

    def test_a_lease_file_others_can_only_read_is_leased(self):
        self.lease_file_at(0o644)
        self.assertEqual((0, "p1\n", []), self.lease(["run"] + PRINT_POOL, self.wrapped_env(), ["bash", self.wrapper]))

    def test_a_linked_lease_file_is_refused(self):
        os.makedirs(self.lease_dir, 0o700)
        os.symlink(os.path.join(self.tmp, "elsewhere"), os.path.join(self.lease_dir, "p1"))
        code, out, err = self.lease(["run"] + PRINT_POOL)
        self.assertEqual((2, "", False), (code, out, os.path.exists(os.path.join(self.tmp, "elsewhere"))))


class PoolNamespaceTests(TreeCase):
    """A pool is held in one place whatever the settings' leaseDir says: besides its file in leaseDir, a lease holds
    the same pool's file in the project's own lease folder (sqlPools.leaseDir, else the built-in default), which a
    settings change never moves. Most runs here go through the wrapper, with the interpreter under test first on PATH."""
    settings = {"poolCount": 1}

    def setUp(self):
        super().setUp()
        self.moved = os.path.join(self.tmp, "moved-leases")
        self.project_leases = os.path.join(self.tmp, "project-leases")
        shim = os.path.join(self.tmp, "bin")
        os.mkdir(shim)
        with open(os.path.join(shim, "python3"), "w") as f:
            f.write('#!/bin/sh\nexec "%s" "$@"\n' % sys.executable)
        os.chmod(os.path.join(shim, "python3"), 0o755)
        self.wrapped = self.env(PATH=shim + os.pathsep + os.environ.get("PATH", ""))

    def move_lease_dir(self, folder=None):
        """Changes only leaseDir in sql-lease.json, as the Director may at any time."""
        self.write_settings({"leaseDir": folder or self.moved, "poolCount": 1})

    def through_wrapper(self, args):
        return self.lease(args, self.wrapped, ["bash", self.wrapper])

    def holder_text(self, pool="p1"):
        """The record in the project's lease folder for `pool`; None when there is no such file."""
        try:
            return self.lease_text(pool, self.project_leases)
        except FileNotFoundError:
            return None

    def refused(self, pid, command="run"):
        prefix = "sql-lease: refused after waiting 0 s" if command == "run" else "sql-lease: no pool is free"
        return (3, "", ["%s: all 1 pools are held: p1 pid %d task t1" % (prefix, pid)])

    def test_a_held_pool_is_refused_through_the_wrapper_after_leaseDir_changes(self):
        first = self.hold(program=["bash", self.wrapper], env=self.wrapped)
        self.move_lease_dir()
        self.assertEqual(self.refused(first[0].pid), self.through_wrapper(["run"] + PRINT_POOL))

    def test_free_refuses_a_held_pool_after_leaseDir_changes(self):
        first = self.hold()
        self.move_lease_dir()
        self.assertEqual(self.refused(first[0].pid, "free"), self.through_wrapper(["free"]))

    def test_a_held_pool_is_refused_after_leaseDir_changes_to_a_folder_holding_a_stale_record(self):
        first = self.hold()
        os.makedirs(self.moved, 0o700)
        with open(os.path.join(self.moved, "p1"), "w") as f:
            f.write(json.dumps({"pid": dead_pid(), "task": "old-task"}))
        self.move_lease_dir()
        self.assertEqual(self.refused(first[0].pid), self.through_wrapper(["run"] + PRINT_POOL))

    def test_a_pool_held_under_the_new_folder_is_refused_after_leaseDir_changes_back(self):
        self.move_lease_dir()
        first = self.hold()
        self.write_settings({"leaseDir": self.lease_dir, "poolCount": 1})
        self.assertEqual(self.refused(first[0].pid), self.through_wrapper(["run"] + PRINT_POOL))

    def test_a_stale_holder_under_the_old_folder_is_reclaimed_and_reported_after_leaseDir_changes(self):
        process, pid, pool, release = self.hold("gone")
        process.kill()
        process.wait()
        os.kill(pid, signal.SIGKILL)
        self.wait_gone(pid)
        self.move_lease_dir()
        self.assertEqual((0, "p1\n", ["sql-lease: reclaimed p1 pid %d task gone from a stale holder that is gone"
                                      % process.pid]), self.through_wrapper(["run"] + PRINT_POOL))

    def test_a_pool_whose_sql_lease_was_killed_stays_held_after_leaseDir_changes(self):
        process, pid, pool, release = self.hold("kept")
        process.kill()
        process.wait()
        self.move_lease_dir()
        refused = self.through_wrapper(["run"] + PRINT_POOL)
        command_alive = alive(pid)
        open(release, "w").close()
        self.wait_gone(pid)
        self.assertEqual(((3, "", ["sql-lease: refused after waiting 0 s: all 1 pools are held: p1 pid %d task kept"
                                   % process.pid]), True), (refused, command_alive))

    def test_the_project_folder_record_is_emptied_when_the_lease_is_released(self):
        self.assertEqual((0, "p1\n", []), self.lease(["run"] + PRINT_POOL))
        self.move_lease_dir()
        self.assertEqual(((0, "p1\n", []), ""), (self.through_wrapper(["run"] + PRINT_POOL), self.holder_text()))

    def test_the_project_folder_is_made_0700_and_its_lease_file_0600(self):
        self.lease(["run"] + PRINT_POOL)
        modes = [stat.S_IMODE(os.stat(path).st_mode) if os.path.exists(path) else None
                 for path in (self.project_leases, os.path.join(self.project_leases, "p1"))]
        self.assertEqual([0o700, 0o600], modes)

    def test_a_project_folder_open_to_other_users_is_refused(self):
        os.makedirs(self.project_leases)
        os.chmod(self.project_leases, 0o755)
        self.assertEqual((2, "", ["sql-lease: %s is open to other users (mode 0755)" % self.project_leases]),
                         self.lease(["run"] + PRINT_POOL))

    def test_the_project_folder_is_checked_before_the_settings_folder(self):
        # sql-lease validates the project folder before it creates or opens the machine settings folder (open_folders).
        for folder in (self.lease_dir, self.project_leases):
            os.makedirs(folder)
            os.chmod(folder, 0o755)
        self.assertEqual((2, "", ["sql-lease: %s is open to other users (mode 0755)" % self.project_leases]),
                         self.lease(["run"] + PRINT_POOL))

    def test_the_project_folder_name_has_the_users_id_in_place_of_uid(self):
        leases = os.path.join(self.tmp, "by-uid-<uid>")
        self.write_project(dict(PROJECT, sqlPools=dict(PROJECT["sqlPools"], leaseDir=leases)))
        self.lease(["run"] + PRINT_POOL)
        self.assertEqual([True, False], [os.path.exists(os.path.join(leases.replace("<uid>", str(os.getuid())), "p1")),
                                         os.path.exists(leases)])

    def test_a_project_folder_owned_by_another_user_is_refused_by_free(self):
        self.write_project(dict(PROJECT, sqlPools=dict(PROJECT["sqlPools"], leaseDir="/usr")))
        self.assertEqual((2, "", ["sql-lease: /usr isn't this user's; it belongs to %s" % owner_text(0)]),
                         self.lease(["free"]))

    def test_a_linked_lease_file_in_the_project_folder_is_refused(self):
        os.makedirs(self.project_leases, 0o700)
        os.symlink(os.path.join(self.tmp, "elsewhere"), os.path.join(self.project_leases, "p1"))
        code, out, err = self.lease(["run"] + PRINT_POOL)
        self.assertEqual((2, "", False, True), (code, out, os.path.exists(os.path.join(self.tmp, "elsewhere")),
                                                err[0].startswith("sql-lease: %s can't be opened"
                                                                  % os.path.join(self.project_leases, "p1"))))

    def test_with_no_project_leaseDir_the_built_in_folder_holds_the_pool_after_leaseDir_changes(self):
        write_json(self.project_path(), PROJECT)  # sqlPools names no leaseDir
        first = self.hold()
        built_in = os.path.join(self.temporary, "sql-lease-%d" % os.getuid())
        record = json.loads(self.lease_text("p1", built_in))
        self.move_lease_dir()
        self.assertEqual(({"pid": first[0].pid, "task": "t1"}, self.refused(first[0].pid)),
                         (record, self.through_wrapper(["run"] + PRINT_POOL)))

    def test_a_stale_record_in_the_new_folder_survives_a_refusal_and_is_reported_once_the_pool_is_free(self):
        first = self.hold()
        os.makedirs(self.moved, 0o700)
        pid = dead_pid()
        with open(os.path.join(self.moved, "p1"), "w") as f:
            f.write(json.dumps({"pid": pid, "task": "old-task"}))
        self.move_lease_dir()
        refused = self.through_wrapper(["run"] + PRINT_POOL)
        open(first[3], "w").close()
        self.finish(first[0])
        self.assertEqual((self.refused(first[0].pid), (0, "p1\n", ["sql-lease: reclaimed p1 pid %d task old-task "
                                                                    "from a stale holder that is gone" % pid])),
                         (refused, self.through_wrapper(["run"] + PRINT_POOL)))

    def test_a_stale_record_in_the_settings_folder_only_is_reclaimed_and_reported(self):
        os.makedirs(self.lease_dir, 0o700)
        pid = dead_pid()
        with open(os.path.join(self.lease_dir, "p1"), "w") as f:
            f.write(json.dumps({"pid": pid, "task": "old-task"}))
        self.assertEqual((0, "p1\n", ["sql-lease: reclaimed p1 pid %d task old-task from a stale holder that is gone"
                                      % pid]), self.lease(["run"] + PRINT_POOL))

    def test_a_stale_record_in_the_common_folder_only_is_reclaimed_and_reported(self):
        os.makedirs(self.common, 0o700)
        pid = dead_pid()
        with open(os.path.join(self.common, "p1"), "w") as f:
            f.write(json.dumps({"pid": pid, "task": "old-task"}))
        self.assertEqual((0, "p1\n", ["sql-lease: reclaimed p1 pid %d task old-task from a stale holder that is gone"
                                      % pid]), self.lease(["run"] + PRINT_POOL))

    def linked_worktree(self, lease_dir):
        """The path of a linked worktree of this checkout (a real `git worktree add`) whose project.json names the
        lease folder `lease_dir`, so a lease run from it reads that and the checkout's own git folder."""
        git(self.tmp, "add", ".process")
        git(self.tmp, "commit", "-q", "-m", "synthetic")
        linked = os.path.join(self.tmp, "linked")
        git(self.tmp, "worktree", "add", "-q", linked)
        pools = dict(PROJECT["sqlPools"], leaseDir=lease_dir)
        write_json(os.path.join(linked, ".process", "project.json"), dict(PROJECT, sqlPools=pools))
        return linked

    def test_a_held_pool_is_refused_from_a_linked_worktree_whose_project_json_names_another_leaseDir(self):
        first = self.hold()
        linked = self.linked_worktree(os.path.join(self.tmp, "linked-leases"))
        self.move_lease_dir()
        script = os.path.join(linked, ".process", "scripts", "sql-lease.py")
        self.assertEqual(self.refused(first[0].pid),
                         self.lease(["run"] + PRINT_POOL, self.wrapped, [sys.executable, "-I", "-B", script]))

    def test_a_held_pool_is_refused_after_project_jsons_leaseDir_is_edited_and_the_settings_move(self):
        first = self.hold()
        self.write_project(dict(PROJECT, sqlPools=dict(PROJECT["sqlPools"],
                                                       leaseDir=os.path.join(self.tmp, "edited-leases"))))
        self.move_lease_dir()
        self.assertEqual(self.refused(first[0].pid), self.through_wrapper(["run"] + PRINT_POOL))

    def test_a_held_pool_is_refused_after_project_jsons_leaseDir_is_removed_and_the_settings_move(self):
        first = self.hold()
        write_json(self.project_path(), PROJECT)  # sqlPools names no leaseDir
        self.move_lease_dir()
        self.assertEqual(self.refused(first[0].pid), self.through_wrapper(["run"] + PRINT_POOL))

    def test_free_refuses_a_held_pool_after_both_lease_folders_change(self):
        first = self.hold()
        self.write_project(dict(PROJECT, sqlPools=dict(PROJECT["sqlPools"],
                                                       leaseDir=os.path.join(self.tmp, "edited-leases"))))
        self.move_lease_dir()
        self.assertEqual(self.refused(first[0].pid, "free"), self.through_wrapper(["free"]))

    def test_a_pool_whose_sql_lease_was_killed_stays_held_after_both_lease_folders_change(self):
        process, pid, pool, release = self.hold("kept")
        process.kill()
        process.wait()
        self.write_project(dict(PROJECT, sqlPools=dict(PROJECT["sqlPools"],
                                                       leaseDir=os.path.join(self.tmp, "edited-leases"))))
        self.move_lease_dir()
        refused = self.through_wrapper(["run"] + PRINT_POOL)
        command_alive = alive(pid)
        open(release, "w").close()
        self.wait_gone(pid)
        self.assertEqual(((3, "", ["sql-lease: refused after waiting 0 s: all 1 pools are held: p1 pid %d task kept"
                                   % process.pid]), True), (refused, command_alive))

    def test_the_common_folder_is_made_0700_and_its_lease_file_0600(self):
        self.lease(["run"] + PRINT_POOL)
        modes = [stat.S_IMODE(os.stat(path).st_mode) if os.path.exists(path) else None
                 for path in (self.common, os.path.join(self.common, "p1"))]
        self.assertEqual([0o700, 0o600], modes)

    def test_the_common_folder_record_is_emptied_when_the_lease_is_released(self):
        self.lease(["run"] + PRINT_POOL)
        try:
            text = self.lease_text("p1", self.common)
        except FileNotFoundError:
            text = None
        self.assertEqual("", text)

    def test_a_common_folder_open_to_other_users_is_refused(self):
        os.makedirs(self.common)
        os.chmod(self.common, 0o755)
        self.assertEqual((2, "", ["sql-lease: %s is open to other users (mode 0755)" % self.common]),
                         self.lease(["run"] + PRINT_POOL))

    def test_a_linked_common_folder_is_refused(self):
        real = os.path.join(self.tmp, "real-locks")
        os.makedirs(real, 0o700)
        os.symlink(real, self.common)
        code, out, err = self.lease(["free"])
        self.assertEqual((2, ""), (code, out))
        self.assertTrue("".join(err[:1]).startswith("sql-lease: %s can't be opened as a folder: " % self.common), err)

    def test_a_linked_lease_file_in_the_common_folder_is_refused(self):
        os.makedirs(self.common, 0o700)
        os.symlink(os.path.join(self.tmp, "elsewhere"), os.path.join(self.common, "p1"))
        code, out, err = self.lease(["run"] + PRINT_POOL)
        self.assertEqual((2, "", False, True), (code, out, os.path.exists(os.path.join(self.tmp, "elsewhere")),
                                                "".join(err[:1]).startswith("sql-lease: %s can't be opened"
                                                                            % os.path.join(self.common, "p1"))))

    def test_a_checkout_with_no_git_folder_is_refused(self):
        shutil.rmtree(os.path.join(self.tmp, ".git"))
        self.assertEqual((2, "", ["sql-lease: the git folder of the checkout %s can't be found" % self.tmp]),
                         self.lease(["run"] + PRINT_POOL))

    def test_a_git_variable_in_the_environment_does_not_move_the_common_folder(self):
        elsewhere = os.path.join(self.tmp, "elsewhere")
        for name in ("GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE"):
            with self.subTest(variable=name):
                if os.path.exists(os.path.join(self.common, "p1")):
                    os.remove(os.path.join(self.common, "p1"))
                code, out, err = self.lease(["run"] + PRINT_POOL, self.env(**{name: elsewhere}))
                self.assertEqual(((0, "p1\n", []), True, False),
                                 ((code, out, err), os.path.exists(os.path.join(self.common, "p1")),
                                  os.path.exists(os.path.join(elsewhere, "sql-pool-locks"))))

    def test_with_no_pool_to_lease_a_checkout_with_no_git_folder_is_not_asked_for_one(self):
        self.write_settings({"leaseDir": self.lease_dir, "poolCount": 0})
        shutil.rmtree(os.path.join(self.tmp, ".git"))
        self.assertEqual(((3, "", ["sql-lease: refused after waiting 0 s: all 0 pools are held"]),
                          (3, "", ["sql-lease: no pool is free: all 0 pools are held"])),
                         (self.lease(["run"] + PRINT_POOL), self.lease(["free"])))

    def test_a_refused_settings_or_project_folder_leaves_no_common_folder_made(self):
        for refused in (self.lease_dir, self.project_leases):
            with self.subTest(folder=refused):
                # The project folder is opened (and made, mode 0700) before the settings folder is refused.
                os.makedirs(refused, exist_ok=True)
                os.chmod(refused, 0o755)
                code, out, err = self.lease(["run"] + PRINT_POOL)
                self.assertEqual((2, False), (code, os.path.exists(self.common)))
                os.rmdir(refused)

    def test_a_lease_run_from_another_folder_locks_in_the_checkouts_git_folder_and_leaves_that_folder_empty(self):
        other = os.path.join(self.tmp, "other-cwd")
        os.mkdir(other)
        self.assertEqual(((0, "p1\n", []), True, []),
                         (self.lease(["run"] + PRINT_POOL, cwd=other),
                          os.path.exists(os.path.join(self.common, "p1")), os.listdir(other)))

    def test_a_leaseDir_that_is_the_project_folder_leases_without_waiting_on_itself(self):
        self.move_lease_dir(self.project_leases)
        self.assertEqual((0, "p1\n", []), self.through_wrapper(["run"] + PRINT_POOL))

    def test_a_leaseDir_that_reaches_the_project_folder_through_a_linked_parent_leases_without_waiting_on_itself(self):
        alias = os.path.join(self.tmp, "alias")
        os.symlink(self.tmp, alias)
        self.move_lease_dir(os.path.join(alias, "project-leases"))
        self.assertEqual((0, "p1\n", []), self.through_wrapper(["run"] + PRINT_POOL))


class CapTests(TreeCase):
    """load: at most 5 task pools can be leased, whichever file and key a configuration reaches that number through;
    a configuration over the cap exits 2 naming the rule."""

    def configure(self, names, project=None, settings=None):
        """Writes a project of the pools `names` with the extra sqlPools keys `project` (no poolCount or reviewerPool
        otherwise) and settings holding leaseDir and the extra keys `settings`."""
        pools = {key: value for key, value in PROJECT["sqlPools"].items() if key not in ("poolCount", "reviewerPool")}
        pools.update(dict(project or {}, pools=names))
        self.write_project(dict(PROJECT, sqlPools=pools))
        self.write_settings(dict({"leaseDir": self.lease_dir}, **(settings or {})))

    def test_six_pools_with_no_poolCount_are_refused_naming_the_rule(self):
        self.configure(["p1", "p2", "p3", "p4", "p5", "p6"])
        for command in (["run"] + PRINT_POOL, ["free"]):
            with self.subTest(command=command[0]):
                self.assertEqual((2, "", [CAP_RULE % 6]), self.lease(command))

    def test_a_project_poolCount_over_5_is_refused_even_when_there_are_pools_for_it(self):
        self.configure(["p1", "p2", "p3", "p4", "p5", "p6"], {"poolCount": 6})
        self.assertEqual((2, "", ["sql-lease: project.json %s: sqlPools.%s" % (self.project_path(), POOL_COUNT_RULE)]),
                         self.lease(["free"]))

    def test_a_settings_poolCount_over_5_is_refused(self):
        self.configure(["p1", "p2", "p3", "p4", "p5", "p6"], settings={"poolCount": 6})
        self.assertEqual((2, "", ["sql-lease: settings %s: %s" % (self.settings_path, POOL_COUNT_RULE)]),
                         self.lease(["free"]))

    def test_a_settings_reviewerPool_that_frees_a_sixth_pool_is_refused(self):
        self.configure(["p1", "p2", "p3", "p4", "p5", "p6"], {"reviewerPool": "p6"}, {"reviewerPool": "p9"})
        self.assertEqual((2, "", [CAP_RULE % 6]), self.lease(["free"]))

    def test_six_pools_with_a_settings_poolCount_of_5_lease_five(self):
        self.configure(["p1", "p2", "p3", "p4", "p5", "p6"], settings={"poolCount": 5})
        self.assertEqual((0, "free: 5 of 5 pools\n", []), self.lease(["free"]))

    def test_seven_pools_with_a_poolCount_of_5_and_a_reviewer_pool_in_the_prefix_lease_four(self):
        self.configure(["p1", "p2", "p3", "p4", "p5", "p6", "p7"], {"poolCount": 5, "reviewerPool": "p2"})
        self.assertEqual((0, "free: 4 of 4 pools\n", []), self.lease(["free"]))

    def test_a_sixth_lease_through_the_wrapper_is_refused_and_never_takes_the_sixth_pool(self):
        self.configure(["p1", "p2", "p3", "p4", "p5", "p6"], settings={"poolCount": 5})
        env = self.wrapped_env()
        held = [self.hold("t%d" % n, env, ["bash", self.wrapper]) for n in range(1, 6)]
        code, out, err = self.lease(["run", "--task", "t6"] + PRINT_POOL, env, ["bash", self.wrapper])
        self.assertEqual(((3, "", True), ["p1", "p2", "p3", "p4", "p5"], False),
                         ((code, out, "".join(err).startswith("sql-lease: refused after waiting 0 s: all 5 pools are "
                                                               "held: p1 pid ")), [h[2] for h in held],
                          os.path.exists(os.path.join(self.lease_dir, "p6"))))


class LiveLimitTests(TreeCase):
    """attempt and free: every held pool counts against the live limit, whichever pool it is and whichever of the
    three lease folders holds it; a lease is admitted only while fewer are held than the limit."""

    def hold_five_and_release_the(self, *numbers):
        """Holds p1 to p5, then releases the holders of the pools numbered `numbers`; the other holders."""
        held = [self.hold("t%d" % n) for n in range(1, 6)]
        for number in numbers:
            open(held[number - 1][3], "w").close()
            self.finish(held[number - 1][0])
        return [h for n, h in enumerate(held, 1) if n not in numbers]

    def holders(self, numbers, held):
        return "; ".join("p%d pid %d task t%d" % (n, h[0].pid, n) for n, h in zip(numbers, held))

    def test_lowering_poolCount_when_the_new_limit_is_already_full_refuses_run_and_free(self):
        held = self.hold_five_and_release_the(1)
        self.write_settings({"leaseDir": self.lease_dir, "poolCount": 4})
        names = self.holders((2, 3, 4, 5), held)
        self.assertEqual(((3, "", ["sql-lease: no pool is free: all 4 pools are held: %s" % names]),
                          (3, "", ["sql-lease: refused after waiting 0 s: all 4 pools are held: %s" % names])),
                         (self.lease(["free"]), self.lease(["run"] + PRINT_POOL)))

    def test_with_four_held_a_count_lowered_from_5_to_4_refuses_the_next_lease(self):
        held = [self.hold("t%d" % n) for n in range(1, 5)]
        self.write_settings({"leaseDir": self.lease_dir, "poolCount": 4})
        names = self.holders((1, 2, 3, 4), held)
        self.assertEqual((3, "", ["sql-lease: refused after waiting 0 s: all 4 pools are held: %s" % names]),
                         self.lease(["run"] + PRINT_POOL))

    def test_raising_the_count_while_holders_exist_admits_up_to_the_new_limit(self):
        self.write_settings({"leaseDir": self.lease_dir, "poolCount": 4})
        for n in range(1, 5):
            self.hold("t%d" % n)
        self.write_settings({"leaseDir": self.lease_dir, "poolCount": 5})
        self.assertEqual(((0, "free: 1 of 5 pools\n", []), (0, "p5\n", [])),
                         (self.lease(["free"]), self.lease(["run"] + PRINT_POOL)))

    def test_a_holder_outside_the_prefix_counts_and_a_free_pool_inside_is_admitted_below_the_limit(self):
        self.hold_five_and_release_the(1, 4)
        self.write_settings({"leaseDir": self.lease_dir, "poolCount": 4})
        self.assertEqual(((0, "free: 1 of 4 pools\n", []), (0, "p1\n", [])),
                         (self.lease(["free"]), self.lease(["run"] + PRINT_POOL)))

    def test_a_dead_holder_outside_the_prefix_does_not_count(self):
        self.write_settings({"leaseDir": self.lease_dir, "poolCount": 4})
        os.makedirs(self.lease_dir, 0o700)
        with open(os.path.join(self.lease_dir, "p5"), "w") as f:
            f.write(json.dumps({"pid": dead_pid(), "task": "old-task"}))
        for n in range(1, 4):
            self.hold("t%d" % n)
        self.assertEqual((0, "p4\n", []), self.lease(["run"] + PRINT_POOL))

    def test_a_pool_held_only_in_the_common_folder_counts_against_the_limit(self):
        self.write_settings({"leaseDir": self.lease_dir, "poolCount": 2})
        first = self.hold("t1")
        os.makedirs(self.common, 0o700, exist_ok=True)
        with open(os.path.join(self.common, "p5"), "w") as outside:
            fcntl.flock(outside, fcntl.LOCK_EX)
            self.assertEqual((3, "", ["sql-lease: refused after waiting 0 s: all 2 pools are held: p1 pid %d task t1; "
                                      "p5 an unreadable holder record" % first[0].pid]),
                             self.lease(["run"] + PRINT_POOL))

    def admission_folder(self):
        return os.path.join(self.tmp, ".git", "sql-pool-admission")

    def test_the_admission_folder_is_made_0700_and_its_lock_file_0600(self):
        self.lease(["run"] + PRINT_POOL)
        modes = [stat.S_IMODE(os.stat(path).st_mode) if os.path.exists(path) else None
                 for path in (self.admission_folder(), os.path.join(self.admission_folder(), "lock"))]
        self.assertEqual([0o700, 0o600], modes)

    def test_an_admission_folder_open_to_other_users_is_refused(self):
        os.makedirs(self.admission_folder())
        os.chmod(self.admission_folder(), 0o755)
        self.assertEqual((2, "", ["sql-lease: %s is open to other users (mode 0755)" % self.admission_folder()]),
                         self.lease(["run"] + PRINT_POOL))

    def test_a_linked_admission_lock_file_is_refused(self):
        os.makedirs(self.admission_folder(), 0o700)
        os.symlink(os.path.join(self.tmp, "elsewhere"), os.path.join(self.admission_folder(), "lock"))
        code, out, err = self.lease(["run"] + PRINT_POOL)
        self.assertEqual((2, "", False, True), (code, out, os.path.exists(os.path.join(self.tmp, "elsewhere")),
                                                "".join(err[:1]).startswith("sql-lease: %s can't be opened"
                                                                            % os.path.join(self.admission_folder(),
                                                                                           "lock"))))

    def test_waiters_started_together_are_not_admitted_past_the_live_limit(self):
        held = [self.hold("t%d" % n) for n in range(1, 6)]
        for h in held[:3]:
            open(h[3], "w").close()
            self.finish(h[0])
        self.write_settings({"leaseDir": self.lease_dir, "poolCount": 3})  # p4 and p5 held: one lease left
        race = os.path.join(self.tmp, "race.py")
        with open(race, "w") as f:
            f.write(RACE)
        admitted = []
        for _ in range(4):
            target = time.time() + 1.0
            waiters = [self.start(["run", "--wait", "0", sys.executable, "-I", "-c", "import time; time.sleep(1.5)"],
                                  program=[sys.executable, "-I", "-B", race, self.script, repr(target)])
                       for _ in range(6)]
            admitted.append([self.finish(waiter)[0] for waiter in waiters].count(0))
        self.assertEqual([1, 1, 1, 1], admitted)


class ArgumentTests(TreeCase):
    """Every number or text sql-lease converts or parses is bounded: it runs, or exits 2 with one line, on every
    interpreter; none crashes on an unbounded digit run, a deep nesting or a repeat count."""

    def test_a_wait_of_up_to_ten_digits_is_accepted(self):
        for wait in ("0", "0000000001", "9999999999"):
            with self.subTest(wait=wait):
                self.assertEqual((0, "p1\n", []), self.lease(["run", "--wait", wait] + PRINT_POOL))

    def test_a_wait_of_more_than_ten_digits_is_a_usage_refusal_on_every_interpreter(self):
        for wait in ("1" * 11, "0" * 11, "0" * 4300, "0" * 4301, "9" * 4301, "1" * 5000):
            with self.subTest(digits=len(wait), first=wait[0]):
                self.assertEqual((2, "", [USAGE]), self.lease(["run", "--wait", wait] + PRINT_POOL))

    def test_a_project_json_nested_too_deeply_is_refused_as_not_json(self):
        with open(self.project_path(), "w") as f:
            f.write("[" * 100000)
        self.assertEqual((2, "", ["sql-lease: project.json %s is not JSON" % self.project_path()]),
                         self.lease(["free"]))

    def test_a_settings_file_nested_too_deeply_is_refused_as_not_json(self):
        with open(self.settings_path, "w") as f:
            f.write("[" * 100000)
        self.assertEqual((2, "", ["sql-lease: settings %s is not JSON" % self.settings_path]), self.lease(["free"]))

    def test_a_name_pattern_python_cannot_compile_is_refused(self):
        for pattern in ("a{99999999999}", "(" * 100000 + ")" * 100000):
            with self.subTest(length=len(pattern)):
                self.write_project(dict(PROJECT, sqlPools=dict(PROJECT["sqlPools"], namePattern=pattern)))
                self.assertEqual((2, "", ["sql-lease: project.json %s: sqlPools.namePattern must be a regular "
                                          "expression" % self.project_path()]), self.lease(["free"]))

    def test_a_record_pid_that_isnt_a_plausible_process_id_is_never_echoed(self):
        os.makedirs(self.lease_dir, 0o700)
        for pid in ("0", "-5", "2147483648", "1" * 4000):
            with self.subTest(pid=pid[:12]):
                with open(os.path.join(self.lease_dir, "p1"), "w") as f:
                    f.write('{"pid": %s, "task": null}' % pid)
                self.assertEqual((0, "p1\n", ["sql-lease: reclaimed p1 an unreadable holder record from a stale "
                                              "holder that is gone"]), self.lease(["run"] + PRINT_POOL))

    def test_the_smallest_and_largest_plausible_record_pids_are_named(self):
        os.makedirs(self.lease_dir, 0o700)
        for pid in ("1", "2147483647"):
            with self.subTest(pid=pid):
                with open(os.path.join(self.lease_dir, "p1"), "w") as f:
                    f.write('{"pid": %s, "task": null}' % pid)
                self.assertEqual((0, "p1\n", ["sql-lease: reclaimed p1 pid %s task unnamed from a stale holder that "
                                              "is gone" % pid]), self.lease(["run"] + PRINT_POOL))


# A fake docker for the pool server tests (#2303). Its containers live in the JSON file STATE names: each name maps to
# {"labels", "ports", "running", "memory"} as `docker inspect` shows them. Every call appends one JSON line to the file
# CALLS names: its arguments, whether MSSQL_SA_PASSWORD was in its environment, and whether that value appeared in
# its arguments. A created container's password is appended to the file SEEN names, so a test can check it never
# reached the output or a lease file. DOWN set: `docker version` fails. NEVER_READY set: the SQL probe always fails
# (`1`: for every container; otherwise for the comma-separated container names it holds). KILL_ON_RM=<signal name>
# set: the first `docker rm` sends that signal to its caller and then takes half a second. DIES_AT=<verb>:<n> set:
# the nth call of that verb, and every call after it, exits 1 (a CLI whose daemon went down). A container whose state
# holds "stale": true never answers the probe until `docker run` makes it again (a server a killed run left).
# RUN_FAILS=1: `docker run` fails and makes nothing; RUN_FAILS=leaves: it makes the container, then fails. START_FAILS
# set: `docker start` fails. `docker rm` (by name or by ID) forgets the container; with RM_FAILS set it fails and
# forgets nothing; with SWAP_ON_RM set the first one finds a foreign container in the name's place (the pool's is kept
# under "<name>#old", so only the ID reaches it); SWAP_ON_EXEC set: the first probe finds a foreign stale container in
# the name's place. A `docker run` for a name that is taken exits 125. KILL_ON_INSPECT=<n>:<signal>:<seconds> set: the
# nth inspect signals its caller and hangs that long (INSPECT_FAILS_AFTER_KILL set: then exits 1). Each container
# shows an "id" (its own, or "id-<name>").
FAKE_DOCKER = r'''import json, os, sys
args = sys.argv[1:]
secret = os.environ.get("MSSQL_SA_PASSWORD")
with open(os.environ["FAKE_DOCKER_CALLS"], "a") as f:
    f.write(json.dumps({"args": args, "password": secret is not None,
                        "leaked": bool(secret) and any(secret in a for a in args)}) + "\n")
state_path = os.environ["FAKE_DOCKER_STATE"]
import fcntl
lock = open(state_path + ".lock", "w")
fcntl.flock(lock, fcntl.LOCK_EX)  # two runs at once (#2311) share one state file, one call at a time
dies = os.environ.get("FAKE_DOCKER_DIES_AT")  # "<verb>:<n>": the daemon goes down at the nth call of that verb
if dies:
    if os.path.exists(state_path + ".dead"):
        sys.exit(1)  # the CLI runs, the daemon doesn't answer: every call, `version` too, exits nonzero
    verb, _, nth = dies.partition(":")
    seen_path = state_path + ".counts"
    counts = json.load(open(seen_path)) if os.path.exists(seen_path) else {}
    counts[args[0]] = counts.get(args[0], 0) + 1
    json.dump(counts, open(seen_path, "w"))
    if args[0] == verb and counts[verb] == int(nth or 1):
        open(state_path + ".dead", "w").close()
        sys.exit(1)
state = json.load(open(state_path)) if os.path.exists(state_path) else {}
def save():
    json.dump(state, open(state_path, "w"))
if args[0] == "version":
    sys.exit(1 if os.environ.get("FAKE_DOCKER_DOWN") else 0)
if args[0] == "inspect":
    name = args[-1]
    kill = os.environ.get("FAKE_DOCKER_KILL_ON_INSPECT")  # "<n>:<signal>:<seconds>": the nth inspect signals its caller, then hangs
    if kill:
        nth, signame, hang = kill.split(":")
        import signal, time
        seen_path = state_path + ".inspects"
        seen_count = (int(open(seen_path).read()) if os.path.exists(seen_path) else 0) + 1
        open(seen_path, "w").write(str(seen_count))
        if seen_count == int(nth):
            os.kill(os.getppid(), getattr(signal, signame))
            time.sleep(float(hang))
            if os.environ.get("FAKE_DOCKER_INSPECT_FAILS_AFTER_KILL"):
                sys.exit(1)
    if name not in state:
        sys.exit(1)
    print(json.dumps(dict(state[name], id=state[name].get("id", "id-" + name))))
    sys.exit(0)
if args[0] == "run":
    rest, labels, ports, memory, name = args[1:], {}, {}, None, None
    while rest[0].startswith("-"):
        flag = rest.pop(0)
        if flag == "-d":
            continue
        value = rest.pop(0)
        if flag == "--name":
            name = value
        elif flag == "--label":
            key, _, label = value.partition("=")
            labels[key] = label
        elif flag == "-p":
            ip, port, spec = value.split(":")
            ports[spec] = [{"HostIp": ip, "HostPort": port}]
        elif flag == "--memory":
            memory = value
    if name in state:
        sys.exit(125)  # docker: the name is already in use by another container
    if os.environ.get("FAKE_DOCKER_RUN_FAILS") == "1":
        sys.exit(1)
    state[name] = {"labels": labels, "ports": ports, "running": True, "memory": 8589934592 if memory == "8g" else -1,
                   "image": rest[0], "id": "id-%s-%s" % (name, os.urandom(3).hex())}
    save()
    with open(os.environ["FAKE_DOCKER_SEEN"], "a") as f:
        f.write((secret or "") + "\n")
    sys.exit(1 if os.environ.get("FAKE_DOCKER_RUN_FAILS") == "leaves" else 0)  # leaves: made, then fails (a port race)
if args[0] == "start":
    if os.environ.get("FAKE_DOCKER_START_FAILS"):
        sys.exit(1)
    state[args[1]]["running"] = True
    save()
    sys.exit(0)
if args[0] == "rm":
    killing = os.environ.get("FAKE_DOCKER_KILL_ON_RM")
    if killing and not os.path.exists(state_path + ".killed"):  # the first rm only: its caller gets the signal mid-call
        import signal, time
        open(state_path + ".killed", "w").close()
        os.kill(os.getppid(), getattr(signal, killing))
        time.sleep(0.5)
    def holder(target):  # the key of the container a name or an ID points at
        if target in state:
            return target
        return next((key for key, found in state.items() if found.get("id", "id-" + key) == target), None)
    if os.environ.get("FAKE_DOCKER_SWAP_ON_RM") and not os.path.exists(state_path + ".swapped") and holder(args[-1]):
        open(state_path + ".swapped", "w").close()  # a foreign container takes the name just before the removal
        key = holder(args[-1])
        state[key]["id"] = state[key].get("id", "id-" + key)
        state[key + "#old"] = state[key]
        state[key] = {"labels": {"x.sql-pool": "foreign"}, "ports": state[key]["ports"], "running": True, "stale": True,
                      "memory": 8589934592, "id": "foreign-id"}
        save()
    if os.environ.get("FAKE_DOCKER_RM_FAILS"):
        sys.exit(1)  # docker answers, the removal doesn't happen
    state.pop(holder(args[-1]), None)
    save()
    sys.exit(0)
if args[0] == "exec":
    if os.environ.get("FAKE_DOCKER_SWAP_ON_EXEC") and not os.path.exists(state_path + ".swapped-exec"):
        open(state_path + ".swapped-exec", "w").close()  # a foreign container takes the name during the wait
        state[args[1]] = {"labels": {"x.sql-pool": "foreign"}, "ports": state[args[1]]["ports"], "running": True,
                          "stale": True, "memory": 8589934592, "id": "foreign-id"}
        save()
        sys.exit(1)
    never = os.environ.get("FAKE_DOCKER_NEVER_READY", "")
    sys.exit(1 if never == "1" or args[1] in never.split(",") or not state[args[1]]["running"]
             or state[args[1]].get("stale") else 0)
sys.exit(0)
'''
SERVER = {"image": "synthetic/sql@sha256:" + "0" * 64, "memory": "8g", "sqlMemoryLimitMb": 4096, "readySeconds": 1,
          "poolLabel": "x.sql-pool", "kindLabel": "x.fixture"}
SERVED = dict(PROJECT, sqlPools=dict(PROJECT["sqlPools"], kinds=["worker", "repository"], server=SERVER))


def server_state(pool, kind, running=True, labels=None):
    """A container of pool `pool` and kind `kind` as the fake docker holds it."""
    return {"labels": labels if labels is not None else {"x.sql-pool": pool, "x.fixture": kind},
            "ports": {"1433/tcp": [{"HostIp": "127.0.0.1", "HostPort": "40001"}]}, "running": running,
            "memory": 8589934592, "id": "id-%s-%s" % (pool, kind)}


class ServerCase(TreeCase):
    """A checkout whose sqlPools names a server, with the fake docker first on PATH."""
    project = SERVED

    def setUp(self):
        super().setUp()
        self.bin = os.path.join(self.tmp, "docker-bin")
        os.mkdir(self.bin)
        with open(os.path.join(self.bin, "docker"), "w") as f:
            f.write("#!%s -I\n%s" % (sys.executable, FAKE_DOCKER))
        os.chmod(os.path.join(self.bin, "docker"), 0o755)
        self.state, self.calls, self.seen = (os.path.join(self.tmp, name) for name in ("state", "calls", "seen"))

    def docker_env(self, **extra):
        return self.env(PATH=self.bin + os.pathsep + os.environ.get("PATH", ""), FAKE_DOCKER_STATE=self.state,
                        FAKE_DOCKER_CALLS=self.calls, FAKE_DOCKER_SEEN=self.seen, **extra)

    def given(self, containers):
        write_json(self.state, containers)

    def served(self, **extra):
        """(exit code, stdout, stderr lines) of a run printing the pool variable, with the fake docker."""
        return self.lease(["run", "--task", "t1"] + PRINT_POOL, self.docker_env(**extra))

    def containers(self):
        """The fake docker's containers ({} when it holds none)."""
        if not os.path.exists(self.state):
            return {}
        with open(self.state) as f:
            return json.load(f)

    def passwords(self):
        """Each password a created container was given, in order."""
        if not os.path.exists(self.seen):
            return []
        with open(self.seen) as f:
            return [line.strip() for line in f]

    def called(self):
        """Every fake docker call, in order."""
        if not os.path.exists(self.calls):
            return []
        with open(self.calls) as f:
            return [json.loads(line) for line in f]

    def verbs(self):
        return [call["args"][0] for call in self.called()]


class PoolCreateTests(ServerCase):
    """#2303: a leased pool whose containers are missing is created before the command runs."""

    def test_a_missing_pool_is_created_with_its_labels_one_local_binding_and_memory_then_runs_the_command(self):
        code, out, err = self.served()
        made = self.containers()
        self.assertEqual((0, "p1\n", []), (code, out, err))
        self.assertEqual(["x-p1-repository", "x-p1-worker"], sorted(made))
        for kind in ("worker", "repository"):
            with self.subTest(kind=kind):
                found = made["x-p1-" + kind]
                binding = found["ports"]["1433/tcp"]
                self.assertEqual(({"x.sql-pool": "p1", "x.fixture": kind}, 1, "127.0.0.1", True, 8589934592,
                                  SERVER["image"]),
                                 (found["labels"], len(found["ports"]), binding[0]["HostIp"],
                                  binding[0]["HostPort"].isdigit(), found["memory"], found["image"]))

    def test_the_password_reaches_docker_only_through_its_environment_and_never_the_output_or_lease_file(self):
        code, out, err = self.served()
        runs = [call for call in self.called() if call["args"][0] == "run"]
        secrets = self.passwords()
        self.assertEqual((0, 2, [True, True], [False, False], 2), (code, len(runs), [r["password"] for r in runs],
                                                                   [r["leaked"] for r in runs], len(set(secrets))))
        self.assertEqual([["-e", "MSSQL_SA_PASSWORD"]] * 2,
                         [r["args"][r["args"].index("MSSQL_SA_PASSWORD") - 1:][:2] for r in runs])
        for secret in secrets:
            self.assertTrue(len(secret) >= 16 and secret not in out + "\n".join(err) + self.lease_text("p1"))

    def test_no_call_but_a_created_container_carries_the_password(self):
        self.served()
        self.assertEqual([], [call["args"][0] for call in self.called()
                              if call["password"] and call["args"][0] != "run"])


class PoolReuseTests(ServerCase):
    """#2303: a pool that exists is reused: started when stopped, left alone when running."""

    def test_a_stopped_pool_is_started_not_recreated(self):
        self.given({"x-p1-" + k: server_state("p1", k, running=False) for k in ("worker", "repository")})
        code, out, err = self.served()
        self.assertEqual((0, "p1\n", 0, 2), (code, out, self.verbs().count("run"), self.verbs().count("start")))

    def test_a_running_pool_is_left_alone(self):
        self.given({"x-p1-" + k: server_state("p1", k) for k in ("worker", "repository")})
        code, out, err = self.served()
        self.assertEqual((0, "p1\n", []), (code, out, [v for v in self.verbs() if v in ("run", "start", "rm")]))

    def test_the_reviewer_pool_and_other_pools_are_never_touched(self):
        self.given({"x-rv-worker": server_state("rv", "worker", running=False)})
        self.served()
        self.assertEqual([], [call["args"] for call in self.called()
                              if any("x-rv-" in a or "x-p2-" in a for a in call["args"])])


class PoolRefusalTests(ServerCase):
    """#2303: a pool that can't be made ready refuses the run, runs nothing and releases the lease."""

    def test_a_container_that_isnt_the_pools_is_refused_and_left_as_it_is(self):
        self.given({"x-p1-worker": server_state("p1", "worker", labels={"x.sql-pool": "other"})})
        code, out, err = self.served()
        self.assertEqual((2, "", 1, True, [], ""),
                         (code, out, len(err), "x-p1-worker" in " ".join(err),
                          [v for v in self.verbs() if v in ("run", "start", "rm", "stop")], self.lease_text("p1")))

    def test_a_container_with_the_pools_label_but_another_kind_is_refused_and_left_as_it_is(self):
        self.given({"x-p1-worker": server_state("p1", "worker", labels={"x.sql-pool": "p1", "x.fixture": "repository"})})
        code, out, err = self.served()
        self.assertEqual((2, "", 1, True, [], ""),
                         (code, out, len(err), "x-p1-worker" in " ".join(err),
                          [v for v in self.verbs() if v in ("run", "start", "rm", "stop")], self.lease_text("p1")))

    def test_a_pool_that_never_answers_sql_is_refused_naming_the_container_and_releases_the_lease(self):
        code, out, err = self.served(FAKE_DOCKER_NEVER_READY="1")
        self.assertEqual((2, "", 1, True, ""),
                         (code, out, len(err), "x-p1-worker" in " ".join(err), self.lease_text("p1")))

    def test_docker_not_running_is_refused_in_one_line_and_creates_nothing(self):
        code, out, err = self.served(FAKE_DOCKER_DOWN="1")
        self.assertEqual((2, "", 1, True, ["version"]),
                         (code, out, len(err), "docker" in " ".join(err), self.verbs()))


class ErrorTypeTests(ServerCase):
    """#2311: each cause that ends a pool's deploy is its own Failure subclass, raised where the cause is known, so a
    caller tells them apart by type and never by message."""

    def module(self, answers=None, containers=None, calls=None):
        """sql-lease.py loaded with a docker that answers each verb as `answers` says (the returncode; 0 when absent),
        shows the container `inspect` names from `containers`, and records each call's arguments in `calls`."""
        spec = importlib.util.spec_from_file_location("sql_lease", self.script)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        gone = []

        def docker(args, environ, timeout=60, password=None):
            if calls is not None:
                calls.append(args)
            if args[0] == "rm" and answers and answers.get("rm") == "gone" and containers is not None:
                for name in [name for name, shown in containers.items() if shown.get("id") == args[-1]]:
                    del containers[name]  # the removal reports a failure, but the container is gone
                    gone.append(name)
                return subprocess.CompletedProcess(args, 1, "", "")
            if args[0] == "inspect" and args[-1] in gone:
                return subprocess.CompletedProcess(args, 1, "", "")
            if args[0] == "inspect" and containers is not None and args[-1] in containers:
                return subprocess.CompletedProcess(args, 0, json.dumps(containers[args[-1]]), "")
            answer = (answers or {}).get(args[0], 0)
            if isinstance(answer, list):  # one answer per call, the last one for every call after
                answer = answer.pop(0) if len(answer) > 1 else answer[0]
            if answer == "raise":  # docker can't be run, or doesn't finish
                raise module.DockerUnavailable("docker can't be run")
            return subprocess.CompletedProcess(args, answer, "", "")

        module.docker = docker
        return module

    def deploy(self, answers, containers=None, changed=None):
        """(the class name of what ensure_pool raises, the Failure's container, its seconds) with that docker."""
        module = self.module(answers, containers)
        try:
            module.ensure_pool(SERVED["sqlPools"], "p1", {}, changed)
        except module.Failure as error:
            return type(error).__name__, getattr(error, "container", None), getattr(error, "seconds", None)
        return None, None, None

    def test_each_deploy_cause_raises_its_own_failure_type_naming_its_container(self):
        foreign = {"x-p1-worker": server_state("p1", "worker", labels={"x.sql-pool": "other"})}
        for what, answers, containers, expected in (
                ("docker down", {"version": 1}, None, ("DockerUnavailable", None, None)),
                ("create fails", {"inspect": 1, "run": 1}, None, ("ContainerFailed", "x-p1-worker", None)),
                ("start fails", {"start": 1}, {"x-p1-worker": server_state("p1", "worker", running=False)},
                 ("ContainerFailed", "x-p1-worker", None)),
                ("foreign", {}, foreign, ("NotPools", "x-p1-worker", None)),
                ("never ready", {"exec": 1}, {"x-p1-" + k: server_state("p1", k) for k in ("worker", "repository")},
                 ("NotReady", "x-p1-worker", 1))):
            with self.subTest(what=what):
                self.assertEqual(expected, self.deploy(answers, containers))

    def test_docker_that_cannot_be_run_or_does_not_finish_is_docker_unavailable(self):
        spec = importlib.util.spec_from_file_location("sql_lease", self.script)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        for what, error in (("cannot run", OSError(2, "No such file or directory")),
                            ("times out", subprocess.TimeoutExpired(["docker"], 60))):
            with self.subTest(what=what), unittest.mock.patch.object(subprocess, "run", side_effect=error):
                try:
                    module.docker(["version"], {})
                    raised = None
                except module.Failure as failure:
                    raised = type(failure).__name__
                self.assertEqual("DockerUnavailable", raised)

    def waited(self, answers, recreate=False):
        """(the class name ensure_pool raises, the verbs docker was asked) with both containers running and the
        docker `answers` says."""
        calls = []
        containers = {"x-p1-" + kind: server_state("p1", kind) for kind in ("worker", "repository")}
        module = self.module(answers, containers, calls)
        try:
            module.ensure_pool(SERVED["sqlPools"], "p1", {}, recreate=recreate)
            raised = None
        except module.Failure as error:
            raised = type(error).__name__
        return raised, [call[0] for call in calls]

    def test_a_docker_that_cannot_be_run_while_a_container_is_awaited_is_docker_unavailable_and_replaces_nothing(self):
        for what, recreate in (("sql-lease run", False), ("the environment command", True)):
            with self.subTest(what=what):
                raised, verbs = self.waited({"exec": "raise", "version": [0, "raise"]}, recreate)
                self.assertEqual(("DockerUnavailable", []), (raised, [v for v in verbs if v in ("rm", "run")]))

    def test_a_docker_that_stops_answering_while_a_container_is_awaited_is_docker_unavailable(self):
        raised, verbs = self.waited({"exec": "raise", "version": [0, 1]})
        self.assertEqual("DockerUnavailable", raised)

    def test_a_probe_that_exits_nonzero_because_the_daemon_is_down_is_docker_unavailable_and_replaces_nothing(self):
        for what, recreate in (("sql-lease run", False), ("the environment command", True)):
            with self.subTest(what=what):
                raised, verbs = self.waited({"exec": 1, "version": [0, 1]}, recreate)
                self.assertEqual(("DockerUnavailable", []), (raised, [v for v in verbs if v in ("rm", "run")]))

    def test_every_unsuccessful_probe_checks_that_docker_answers_and_the_wait_goes_on_while_it_does(self):
        raised, verbs = self.waited({"exec": 1})
        self.assertEqual(("NotReady", True, True), (raised, verbs.count("exec") > 1, verbs.count("version") > 2))

    def test_a_failed_inspect_is_none_while_docker_answers_and_docker_unavailable_when_it_does_not(self):
        module = self.module({"inspect": 1, "version": 0})
        self.assertIsNone(module.inspected("x-p1-worker", {}))
        module = self.module({"inspect": 1, "version": 1})
        with self.assertRaises(module.DockerUnavailable):
            module.inspected("x-p1-worker", {})

    def test_a_docker_whose_daemon_stops_answering_when_a_container_is_looked_for_is_docker_unavailable(self):
        self.assertEqual(("DockerUnavailable", None, None), self.deploy({"inspect": 1, "version": [0, 1]}))

    def made(self, answers, containers=None, recreate=True):
        """(the class name ensure_pool raises, the verbs docker was asked) with the docker `answers` says."""
        calls = []
        module = self.module(answers, containers, calls)
        try:
            module.ensure_pool(SERVED["sqlPools"], "p1", {}, recreate=recreate)
            raised = None
        except module.Failure as error:
            raised = type(error).__name__
        return raised, [call[0] for call in calls]

    def test_a_daemon_that_goes_down_at_run_start_or_the_rm_before_a_replacement_is_docker_unavailable_and_asks_no_more(self):
        stopped = {"x-p1-" + kind: server_state("p1", kind, running=False) for kind in ("worker", "repository")}
        for what, answers, containers, verbs in (
                ("run", {"inspect": 1, "run": 1, "version": [0, 0, 1]}, None,
                 ["version", "inspect", "version", "run", "version"]),
                ("start", {"start": 1, "version": [0, 1]}, stopped, ["version", "inspect", "start", "version"]),
                ("rm", {"start": 1, "rm": 1, "version": [0, 0, 1]}, stopped,
                 ["version", "inspect", "start", "version", "inspect", "rm", "version"])):
            with self.subTest(what=what):
                # nothing is asked of the dead daemon after the check: no replacement, no further create
                self.assertEqual(("DockerUnavailable", verbs), self.made(answers, containers))

    def test_a_run_or_start_that_fails_while_docker_answers_is_still_a_container_failure_and_replaces_once(self):
        stopped = {"x-p1-" + kind: server_state("p1", kind, running=False) for kind in ("worker", "repository")}
        self.assertEqual(("ContainerFailed", ["run"]), (lambda r: (r[0], [v for v in r[1] if v == "run"]))(
            self.made({"inspect": 1, "run": 1})))
        raised, asked = self.made({"start": 1, "run": 1}, stopped)
        self.assertEqual(("ContainerFailed", ["start", "rm", "run"]), (raised, [v for v in asked if v in ("start", "rm", "run")]))

    def test_a_version_that_exits_with_any_nonzero_code_means_docker_does_not_answer(self):
        for code in (2, 125, 137):
            with self.subTest(code=code, where="probe"):
                self.assertEqual("DockerUnavailable", self.waited({"exec": 1, "version": [0, code]})[0])
            with self.subTest(code=code, where="inspect"):
                module = self.module({"inspect": 1, "version": code})
                with self.assertRaises(module.DockerUnavailable):
                    module.inspected("x-p1-worker", {})

    def test_a_probe_that_times_out_while_docker_still_answers_keeps_the_wait_going_until_the_timeout(self):
        raised, verbs = self.waited({"exec": "raise"})
        self.assertEqual(("NotReady", True, True), (raised, verbs.count("exec") > 1, verbs.count("version") > 1))

    def test_docker_strips_the_callers_sa_password_from_every_call_and_adds_only_the_one_it_is_given(self):
        spec = importlib.util.spec_from_file_location("sql_lease", self.script)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        seen = []

        def run(args, **options):
            seen.append(options["env"].get("MSSQL_SA_PASSWORD"))
            return subprocess.CompletedProcess(args, 0, "", "")

        with unittest.mock.patch.object(subprocess, "run", side_effect=run):
            module.docker(["inspect"], {"MSSQL_SA_PASSWORD": "callers-own", "PATH": "p"})
            module.docker(["exec"], {"PATH": "p"})
            try:
                module.docker(["run"], {"MSSQL_SA_PASSWORD": "callers-own"}, password="its-own")
            except TypeError:
                seen.append("docker takes no password of its own")
        self.assertEqual([None, None, "its-own"], seen)

    def test_a_container_joins_changed_before_docker_is_asked_to_create_or_start_it(self):
        for what, answers, containers in (
                ("create", {"inspect": 1, "run": 1}, None),
                ("start", {"start": 1}, {"x-p1-worker": server_state("p1", "worker", running=False)})):
            changed = []
            self.deploy(answers, containers, changed)
            with self.subTest(what=what):
                self.assertEqual(["x-p1-worker"], changed)

    def test_remove_unanswered_removes_only_owed_containers_that_are_the_pools(self):
        containers = {"x-p1-worker": server_state("p1", "worker"),
                      "x-p1-repository": server_state("p1", "repository", labels={"x.sql-pool": "other"})}
        calls = []
        left = self.module(None, containers, calls).remove_unanswered(
            SERVED["sqlPools"], "p1", {}, ["x-p1-worker", "x-p1-repository"])
        # removed by the ID inspect returned, never by name; the foreign one is left alone and reported as left
        self.assertEqual(([["rm", "-f", "id-p1-worker"]], ["x-p1-repository"]),
                         ([call for call in calls if call[0] == "rm"], left))

    def test_remove_unanswered_reports_each_owed_container_it_could_not_remove(self):
        pool = {"x-p1-worker": server_state("p1", "worker")}
        for what, answers, containers, expected in (
                ("removed", {}, pool, []),
                ("already gone", {"inspect": 1}, None, []),
                ("rm fails and the container is still there", {"rm": 1}, pool, ["x-p1-worker"]),
                ("rm fails but the container is gone", {"rm": "gone"}, dict(pool), []),
                ("rm fails, docker is down", {"rm": 1, "version": 1}, pool, ["x-p1-worker"]),
                ("inspect fails, docker is down", {"inspect": 1, "version": 1}, None, ["x-p1-worker"])):
            with self.subTest(what=what):
                self.assertEqual(expected, self.module(answers, containers).remove_unanswered(
                    SERVED["sqlPools"], "p1", {}, ["x-p1-worker"]))

    def test_a_pool_container_whose_inspect_shows_no_usable_id_is_never_removed(self):
        for what, shown in (("missing", None), ("empty", ""), ("none", None), ("a number", 7)):
            container = server_state("p1", "worker")
            if what == "missing":
                del container["id"]
            else:
                container["id"] = shown
            with self.subTest(what=what, where="replace"):
                calls = []
                module = self.module(None, {"x-p1-worker": container}, calls)
                with self.assertRaises(module.NotPools):
                    module.replace("x-p1-worker", SERVER, "p1", "worker", {})
                self.assertEqual([], [call for call in calls if call[0] in ("rm", "run")])
            with self.subTest(what=what, where="remove_unanswered"):
                calls = []
                left = self.module(None, {"x-p1-worker": container}, calls).remove_unanswered(
                    SERVED["sqlPools"], "p1", {}, ["x-p1-worker"])
                self.assertEqual((["x-p1-worker"], []), (left, [call for call in calls if call[0] == "rm"]))

    def test_a_replacement_re_inspects_and_refuses_a_container_that_is_not_the_pools_and_removes_by_id(self):
        foreign = {"x-p1-worker": server_state("p1", "worker", labels={"x.sql-pool": "other"})}
        calls = []
        module = self.module(None, foreign, calls)
        with self.assertRaises(module.NotPools):
            module.replace("x-p1-worker", SERVER, "p1", "worker", {})
        self.assertEqual([], [call for call in calls if call[0] in ("rm", "run")])
        calls = []
        self.module(None, {"x-p1-worker": server_state("p1", "worker")}, calls).replace(
            "x-p1-worker", SERVER, "p1", "worker", {})
        self.assertEqual([["rm", "-f", "id-p1-worker"]], [call for call in calls if call[0] == "rm"])


class PoolServerOffTests(ServerCase):
    """#2303: a project whose sqlPools names no server never calls docker, as before."""
    project = PROJECT

    def test_no_server_means_no_docker_call(self):
        code, out, err = self.served()
        self.assertEqual((0, "p1\n", []), (code, out, self.called()))


class DocsTests(unittest.TestCase):
    """Text checks on this checkout's kit: project.json documents the lease keys and their defaults, the schema
    describes them, the notes and README name the script, and the script names no project term."""
    root = os.path.join(here, "..", "..", "..")

    def read(self, *parts):
        with open(os.path.join(self.root, *parts), encoding="utf-8") as f:
            return f.read()

    def test_project_json_holds_five_task_pools_and_the_reviewer_pool_by_default(self):
        pools = json.loads(self.read(".process", "project.json"))["sqlPools"]
        self.assertEqual((["pool-1", "pool-2", "pool-3", "pool-4", "pool-5"], 5, "codex",
                          "/tmp/claude/sql-lease-<uid>"),
                         (pools["pools"], pools["poolCount"], pools["reviewerPool"], pools.get("leaseDir")))

    def test_project_json_the_schema_the_notes_and_the_script_state_that_a_lease_creates_its_pool(self):
        server = json.loads(self.read(".process", "project.json"))["sqlPools"].get("server", {})
        schema = json.loads(self.read(".process", "project.schema.json"))["properties"]["sqlPools"]["properties"]
        notes = " ".join(self.read(".process", "project", "sql-pools.md").split())
        script = " ".join(self.read(".process", "scripts", "sql-lease.py").split())
        self.assertEqual([True] * 5,
                         [server.get("image", "").startswith("mcr.microsoft.com/mssql/server@sha256:"),
                          "server" in schema and bool(schema["server"].get("description")),
                          "creates the pool's containers" in notes, "creates the pool's containers" in script,
                          "never on a command line" in script])

    def test_the_schema_describes_each_lease_key(self):
        keys = json.loads(self.read(".process", "project.schema.json"))["properties"]["sqlPools"]["properties"]
        self.assertEqual({"pools", "poolCount", "reviewerPool", "leaseDir"} - set(keys), set())
        self.assertTrue(all(keys[key].get("description") for key in ("pools", "poolCount", "reviewerPool",
                                                                      "leaseDir")))

    def test_the_notes_and_readme_name_the_lease_settings_and_the_metadata_rule(self):
        notes = self.read(".process", "project", "sql-pools.md")
        for text in ("sql-lease", "DIRECTOR_SETTINGS_DIR", "~/.config/director", "sql-lease.json", "leaseDir",
                     "/tmp/claude/sql-lease-<uid>",
                     "free: <n> of <count> pools", "exits 3", "exits 2",
                     "poolCount", "reviewerPool", "0600", "never printed",
                     "`.` or `..`", "`=` or NUL", "5.0 is refused", "`/` or NUL", "a `leaseDir` holding NUL",
                     "as well as in `project.json`"):
            with self.subTest(text=text):
                self.assertIn(text, notes)
        self.assertIn("| `scripts/sql-lease` |", self.read(".process", "README.md"))

    def schema_lease_key(self, key):
        keys = json.loads(self.read(".process", "project.schema.json"))["properties"]["sqlPools"]["properties"]
        return keys[key]["description"]

    def test_the_schema_documents_the_built_in_lease_folder_the_code_uses(self):
        description = " ".join(self.schema_lease_key("leaseDir").split())
        self.assertEqual((True, False), (BUILT_IN_LEASE_FOLDER in description, "/tmp/claude" in description))

    def test_the_notes_and_the_script_state_the_same_built_in_lease_folder(self):
        notes = " ".join(self.read(".process", "project", "sql-pools.md").split())
        script = " ".join(self.read(".process", "scripts", "sql-lease.py").split())
        self.assertEqual((True, True, True, False),
                         (BUILT_IN_LEASE_FOLDER in notes, BUILT_IN_LEASE_FOLDER in script,
                          "/tmp/claude/sql-lease-<uid>` is a setting, not the default" in notes,
                          "default `/tmp/claude" in notes))

    def test_the_built_in_lease_folder_is_the_system_temporary_folder_with_a_custom_tmpdir(self):
        custom = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, custom, True)
        found = subprocess.run([sys.executable, "-I", "-B", "-c",
                                "import importlib.util as u; s = u.spec_from_file_location('m', %r); "
                                "m = u.module_from_spec(s); s.loader.exec_module(m); print(m.lease_dir({}, {}))"
                                % os.path.join(here, "..", "sql-lease.py")],
                               env=dict(os.environ, TMPDIR=custom), stdout=subprocess.PIPE, text=True)
        self.assertEqual(os.path.join(custom, "sql-lease-%d" % os.getuid()), found.stdout.strip())

    def test_the_schema_and_the_notes_state_the_other_defaults_and_rules_the_code_enforces(self):
        notes = " ".join(self.read(".process", "project", "sql-pools.md").split())
        schema = {key: " ".join(self.schema_lease_key(key).split()) for key in ("pools", "poolCount", "reviewerPool")}
        self.assertEqual([True] * 7,
                         ["each name matching namePattern" in schema["pools"],
                          "at most the number of pools" in schema["poolCount"], "Default: every pool." in
                          schema["poolCount"], "a name matching namePattern" in schema["reviewerPool"],
                          "Default: none." in schema["reviewerPool"],
                          "else every pool" in notes and "else none" in notes,
                          "unknown key" in notes])

    def test_the_schema_the_notes_and_the_script_state_the_cap_of_5_task_pools_and_the_live_limit(self):
        keys = json.loads(self.read(".process", "project.schema.json"))["properties"]["sqlPools"]["properties"]
        notes = " ".join(self.read(".process", "project", "sql-pools.md").split())
        script = " ".join(self.read(".process", "scripts", "sql-lease.py").split())
        self.assertEqual([5, True, True, True, True, True],
                         [keys["poolCount"].get("maximum"), "at most 5" in keys["poolCount"]["description"],
                          "at most 5 task pools" in notes, "at most 5 task pools" in script,
                          "counts against the live limit" in notes, "1 to 10 digits" in notes])

    def test_the_script_and_its_tests_name_no_portability_term(self):
        terms = json.loads(self.read(".process", "project.json"))["portability"]["terms"]
        for name in ("sql-lease", "sql-lease.py", os.path.join("tests", "run_sql_lease.py")):
            text = self.read(".process", "scripts", name).lower()
            with self.subTest(name=name):
                self.assertEqual([], [term for term in terms if term.lower() in text])


if __name__ == "__main__":
    unittest.main()
