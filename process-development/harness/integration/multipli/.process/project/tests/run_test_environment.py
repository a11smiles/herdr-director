"""Tests for ../test-environment and ../test_environment.py (#2310). Each test copies test_environment.py and its wrapper
into .process/project/, and sql-lease.py and its wrapper into .process/scripts/, of a fresh temporary folder beside a
synthetic .process/project.json (five
pools, MULTIPLI_SQL_POOL), and runs the command there with DIRECTOR_SETTINGS_DIR naming a synthetic settings folder, HOME
a synthetic home folder and TMPDIR a synthetic temporary folder, so no run reaches the machine's real lease folders. Ports
are real sockets; no docker is used. The commands run are Python one-liners and HOLD processes, each of which writes its
process ID and environment to its ready file and then waits until its release file appears (or LIMIT seconds pass); every
test releases each HOLD it started and waits for every process it started. The pool names and labels are synthetic.

Usage: python3 -I -B run_test_environment.py
"""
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
import unittest
import unittest.mock

here = os.path.dirname(os.path.abspath(__file__))
sys.dont_write_bytecode = True
PROJECT_DIR = os.path.join(here, "..")
ROOT = os.path.realpath(os.path.join(here, "..", "..", ".."))
SCRIPTS = os.path.join(ROOT, ".process", "scripts")
FIXTURE_MODULE = os.path.join(ROOT, "shared", "tools", "sql_fixture.py")  # the SQL fixture, whose validate_server approves metadata
LIMIT = 20  # seconds any process a test starts may run
EXIT = 5  # seconds a signaled run has to end
MODES = "train, daily-merge and review"
VARIABLE = "MULTIPLI_SQL_POOL"
POOLS = ["pool-1", "pool-2", "pool-3", "pool-4", "pool-5"]
PROJECT = {"name": "synthetic", "owners": {}, "labels": {}, "matrix": [],
           "sqlPools": {"variable": VARIABLE, "namePattern": "^[a-z0-9][a-z0-9-]{0,31}$",
                        "containerPattern": "x-<pool>-<kind>", "sessions": [], "pools": POOLS, "poolCount": 5,
                        "reviewerPool": "codex", "reserved": {"codex": "synthetic review pair"}}}
# Every port the command checks, each plus the offset: (base, what the cause line names).
PORTS = ((54485, "MULTIPLI_LOCAL_PORT_OFFSET"), (44087, "MULTIPLI_LOCAL_PORT_OFFSET"), (44088, "MULTIPLI_LOCAL_PORT_OFFSET"),
         (44089, "MULTIPLI_LOCAL_PORT_OFFSET"), (44090, "MULTIPLI_LOCAL_PORT_OFFSET"),
         (44091, "MULTIPLI_LOCAL_PORT_OFFSET"), (44443, "MULTIPLI_LOCAL_PORT_OFFSET"), (3100, "E2E_PORT"),
         (3101, "E2E_DEV_PORT"))
ADDRESSES = ("127.0.0.1",)
# Every variable the command sets for the child, in the order of its output block.
SET = ("MULTIPLI_SQL_POOL", "MULTIPLI_LOCAL_PORT_OFFSET", "E2E_PORT", "E2E_DEV_PORT", "MULTIPLI_SQL_WORKER_METADATA",
       "MULTIPLI_SQL_REPOSITORY_METADATA", "MULTIPLI_LOCAL_LOCK_DIRECTORY", "MULTIPLI_LOCAL_SETUP_STATE")
REMOVED = ("MULTIPLI_LOCAL_SQL_PORT_ASSIGNED",)
STALE = {"MULTIPLI_SQL_POOL": "stale-pool", "MULTIPLI_LOCAL_PORT_OFFSET": "7", "E2E_PORT": "1", "E2E_DEV_PORT": "2",
         "MULTIPLI_SQL_WORKER_METADATA": "/stale/worker", "MULTIPLI_SQL_REPOSITORY_METADATA": "/stale/repository",
         "MULTIPLI_LOCAL_LOCK_DIRECTORY": "/stale/lock", "MULTIPLI_LOCAL_SETUP_STATE": "/stale/state",
         "MULTIPLI_LOCAL_SQL_PORT_ASSIGNED": "1"}
USAGE = ("usage: test-environment <train|daily-merge|review> [--task <label>] <command>...")
# One exit code per cause (see the doc's table); 10 and 12 are retired, never reused.
CODES = {"ok": 0, "mode": 11, "held": 13, "port": 14, "not found": 15, "failed": 16, "signal": 17, "no command": 18,
         "task": 19, "flag": 20, "project": 21, "settings": 22, "cap": 23, "no pools": 24, "none leasable": 25,
         "lease folder": 26, "record": 27, "run folder": 28, "start": 29, "no mode": 30, "fixture": 31, "cleanup": 32,
         "scratch": 33, "docker": 34, "container": 35, "not ready": 36, "not the pool's": 37,
         "metadata": 38, "cleanup left": 39, "reserved": 40}
# The names the round fixture adapter returns (.process/project/matrix_fixture.py:60-62), and the route the doc and the
# skill give for the train and daily-merge matrix.
ROUND = ("MULTIPLI_CONTROLLED_WORKER_CONFIG", "MULTIPLI_MEDIA_AUTHORITY_SUITE", "MULTIPLI_SCHEMA_TEST_CONNECTION")
ROUTE = ".process/project/test-environment <mode> --task <n> bash .process/scripts/qa-matrix.sh <args>"
REFUSAL = "official Functions Core Tools executable is unavailable"  # matrix_fixture.py:17, an adapter refusal text
# Prints the environment as one JSON object.
PRINT_ENV = [sys.executable, "-I", "-c", "import json, os; print(json.dumps(dict(os.environ)))"]
# Writes its process ID and environment to argv[1], then waits until the file argv[2] exists, or LIMIT seconds pass.
HOLD = ("import json, os, sys, time\n"
        "open(sys.argv[1] + '.tmp', 'w').write(json.dumps({'pid': os.getpid(), 'env': dict(os.environ)}))\n"
        "os.rename(sys.argv[1] + '.tmp', sys.argv[1])\n"
        "end = time.monotonic() + %d\n"
        "while not os.path.exists(sys.argv[2]) and time.monotonic() < end:\n"
        "    time.sleep(0.02)\n" % LIMIT)
# Loads test_environment.py from argv[1], patches it as the JSON object argv[2] says, then runs its main on argv[3:].
HARNESS = ("import errno, importlib.util, json, os, signal, sys\n"
           "spec = importlib.util.spec_from_file_location('test_environment', sys.argv[1])\n"
           "m = importlib.util.module_from_spec(spec)\n"
           "spec.loader.exec_module(m)\n"
           "patch, seen = json.loads(sys.argv[2]), []\n"
           "if patch.get('files'):  # the files #2311's deploy writes into the run folder: {name: 'file' | 'dir'}\n"
           "    made = m.make_run_folder\n"
           "    def make_run_folder(pool):\n"
           "        run = made(pool)\n"
           "        for name, kind in patch['files'].items():\n"
           "            if kind == 'dir':\n"
           "                os.mkdir(os.path.join(run, name))\n"
           "            else:\n"
           "                open(os.path.join(run, name), 'w').close()\n"
           "        return run\n"
           "    m.make_run_folder = make_run_folder\n"
           "HOOKS = {'before': (m.sql_lease, 'acquire', True), 'after': (m.sql_lease, 'acquire', False),\n"
           "         'folder': (m, 'make_run_folder', False), 'launch': (m.sql_lease, 'run', True),\n"
           "         'arm': (m, 'arm', True), 'cleanup': (m.sql_lease, 'release_all', True),\n"
           "         'ready': (m.sql_lease, 'wait_ready', True)}  # 'ready': the signal arrives as a container is awaited\n"
           "if patch['kind'] == 'step':  # the signal arrives as the nth call of the step patch['step'] returns\n"
           "    HOOKS['step'] = (m, patch['step'], False)\n"
           "for name in patch.get('forbid', ()):  # a step the run must never reach: reaching it exits 99\n"
           "    setattr(m, name, lambda *a, **k: sys.exit(99))\n"
           "if patch['kind'] in HOOKS:\n"
           "    owner, name, first = HOOKS[patch['kind']]\n"
           "    real, calls = getattr(owner, name), []\n"
           "    def fire():\n"
           "        if patch.get('all'):  # all three at once: queued while blocked, delivered together on unblock\n"
           "            every = [signal.SIGHUP, signal.SIGINT, signal.SIGTERM]\n"
           "            signal.pthread_sigmask(signal.SIG_BLOCK, every)\n"
           "            for number in every:\n"
           "                os.kill(os.getpid(), number)\n"
           "            signal.pthread_sigmask(signal.SIG_UNBLOCK, every)\n"
           "        else:\n"
           "            os.kill(os.getpid(), getattr(signal, patch['signal']))\n"
           "    def hooked(*a, **k):\n"
           "        calls.append(True)\n"
           "        due = len(calls) == patch.get('nth', len(calls))  # every call unless patch['nth'] names one\n"
           "        if first and due:\n"
           "            fire()\n"
           "        result = real(*a, **k)\n"
           "        if not first and due:\n"
           "            fire()\n"
           "        return result\n"
           "    setattr(owner, name, hooked)\n"
           "elif patch['kind'] == 'record':\n"
           "    def record(*a, **k):\n"
           "        raise OSError(errno.EIO, 'synthetic')\n"
           "    m.sql_lease.record = record\n"
           "else:\n"
           "    real = m.bind_once\n"
           "    def bind_once(family, address, port):\n"
           "        seen.append([address, port])\n"
           "        if patch['kind'] == 'only' and port in patch['ports']:\n"
           "            real(family, address, port)\n"
           "        if [address, port] in patch.get('busy', []):\n"
           "            raise OSError(errno.EADDRINUSE, 'synthetic')\n"
           "        if address in patch.get('errors', {}):\n"
           "            raise OSError(getattr(errno, patch['errors'][address]), 'synthetic')\n"
           "    m.bind_once = bind_once\n"
           "code = m.main(sys.argv[3:])\n"
           "if patch['kind'] == 'bind':\n"
           "    print(json.dumps(seen), file=sys.stderr)\n"
           "if patch.get('exported'):  # which of these names this process's own environment holds after main\n"
           "    print(json.dumps(sorted(set(patch['exported']) & set(os.environ))), file=sys.stderr)\n"
           "sys.exit(code)\n")
FREE = {"kind": "free"}  # every port probe passes, so no test depends on what else this machine is listening on


def default_interrupt():
    signal.signal(signal.SIGINT, signal.SIG_DFL)


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def write_json(path, value):
    with open(path + ".tmp", "w") as f:
        f.write(value if isinstance(value, str) else json.dumps(value))
    os.replace(path + ".tmp", path)


def git(cwd, *args):
    environ = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]
                   + list(args), cwd=cwd, env=environ, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def dead_pid():
    done = subprocess.Popen([sys.executable, "-I", "-c", "pass"])
    done.wait()
    return done.pid


def listener(address, port):
    """A socket listening on `address` and `port`, or None when this host can't."""
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    found = socket.socket(family, socket.SOCK_STREAM)
    try:
        found.bind((address, port))
        found.listen(1)
    except OSError:
        found.close()
        return None
    return found


class TreeCase(unittest.TestCase):
    """A temporary checkout holding the command, sql-lease.py and a synthetic project.json."""
    project = PROJECT

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        scripts = os.path.join(self.tmp, ".process", "scripts")
        project = os.path.join(self.tmp, ".process", "project")
        os.makedirs(scripts)
        os.makedirs(project)
        for name in ("sql-lease.py", "sql-lease"):
            if os.path.exists(os.path.join(SCRIPTS, name)):
                shutil.copy2(os.path.join(SCRIPTS, name), os.path.join(scripts, name))
        for name in ("test_environment.py", "test-environment"):
            shutil.copy2(os.path.join(PROJECT_DIR, name), os.path.join(project, name))
        os.makedirs(os.path.join(self.tmp, "shared", "tools"))  # review's metadata comes from its CODEX_SERVERS (#2489)
        shutil.copy2(FIXTURE_MODULE, os.path.join(self.tmp, "shared", "tools", "sql_fixture.py"))
        self.script = os.path.join(project, "test_environment.py")
        self.wrapper = os.path.join(project, "test-environment")
        self.sql_lease = os.path.join(scripts, "sql-lease.py")
        self.temporary = os.path.join(self.tmp, "temporary")  # TMPDIR of every run
        os.mkdir(self.temporary)
        git(self.tmp, "init", "-q")
        self.lease_dir = os.path.join(self.tmp, "leases")
        self.project_leases = os.path.join(self.tmp, "project-leases")
        self.common = os.path.join(self.tmp, ".git", "sql-pool-locks")
        self.write_project(self.project)
        self.settings_dir = os.path.join(self.tmp, "settings")
        os.makedirs(self.settings_dir)
        write_json(os.path.join(self.settings_dir, "sql-lease.json"), {"leaseDir": self.lease_dir})
        self.home = os.path.join(self.tmp, "home")
        os.makedirs(os.path.join(self.home, ".config", "director"))
        write_json(os.path.join(self.home, ".config", "director", "sql-lease.json"),
                   {"leaseDir": os.path.join(self.tmp, "home-leases")})
        self.processes, self.releases, self.count, self.listeners = [], [], 0, []
        self.addCleanup(self.stop_all)

    def write_project(self, project):
        pools = project.get("sqlPools") if isinstance(project, dict) else None
        if isinstance(pools, dict) and "leaseDir" not in pools:
            project = dict(project, sqlPools=dict(pools, leaseDir=self.project_leases))
        write_json(os.path.join(self.tmp, ".process", "project.json"), project)

    def env(self, **extra):
        drop = set(STALE) | {"DIRECTOR_SETTINGS_DIR"}
        found = {key: value for key, value in os.environ.items() if key not in drop}
        found.update({"DIRECTOR_SETTINGS_DIR": self.settings_dir, "HOME": self.home, "TMPDIR": self.temporary})
        found.update(extra)
        return found

    def run_folder(self, pool):
        return os.path.join(self.temporary, "test-environment-%d" % os.getuid(), pool)

    def start(self, args, env=None, program=None, patch=FREE):
        """The command on `args`, its port probes patched as `patch` says; a `program` runs unpatched, as given."""
        if program is None:
            program, args = [sys.executable, "-I", "-B", "-c", HARNESS], [self.script, json.dumps(patch)] + list(args)
        process = subprocess.Popen(program + args, cwd=self.tmp,
                                   env=env or self.env(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                   preexec_fn=default_interrupt)
        self.processes.append(process)
        return process

    def command(self, args, env=None, program=None):
        """(exit code, stdout, stderr lines) of the command on `args`."""
        return self.finish(self.start(args, env, program))

    def finish(self, process):
        out, err = process.communicate(timeout=LIMIT)
        return process.returncode, out, err.splitlines()

    def hold(self, args=("train",), env=None):
        """The command running a HOLD: (the process, the HOLD's pid, its environment, its release file)."""
        self.count += 1
        ready = os.path.join(self.tmp, "ready-%d" % self.count)
        release = os.path.join(self.tmp, "release-%d" % self.count)
        self.releases.append(release)
        hold = os.path.join(self.tmp, "hold.py")
        if not os.path.exists(hold):
            with open(hold, "w") as f:
                f.write(HOLD)
        process = self.start(list(args) + [sys.executable, "-I", hold, ready, release], env)
        end = time.monotonic() + LIMIT
        while not os.path.exists(ready):
            self.assertLess(time.monotonic(), end, "timed out waiting for %s" % ready)
            self.assertIsNone(process.poll(), "the run ended before its command started")
            time.sleep(0.02)
        with open(ready) as f:
            found = json.load(f)
        return process, found["pid"], found["env"], release

    def sql_lease_hold(self, task):
        """sql-lease holding a pool for `task` with a HOLD: (the process, the pool)."""
        self.count += 1
        ready = os.path.join(self.tmp, "ready-%d" % self.count)
        release = os.path.join(self.tmp, "release-%d" % self.count)
        self.releases.append(release)
        hold = os.path.join(self.tmp, "hold.py")
        if not os.path.exists(hold):
            with open(hold, "w") as f:
                f.write(HOLD)
        process = self.start(["run", "--task", task, sys.executable, "-I", hold, ready, release],
                             program=[sys.executable, "-I", "-B", self.sql_lease])
        end = time.monotonic() + LIMIT
        while not os.path.exists(ready):
            self.assertLess(time.monotonic(), end, "timed out waiting for %s" % ready)
            time.sleep(0.02)
        with open(ready) as f:
            return process, json.load(f)["env"][VARIABLE]

    def patched(self, patch, args):
        """(exit code, stdout, stderr lines without the last, the probes recorded) of main on `args` with `patch`."""
        code, out, err = self.finish(self.start(args, patch=patch))
        if patch["kind"] != "bind":
            return code, out, err, None
        return code, out, err[:-1], (json.loads(err[-1]) if err and err[-1].startswith("[") else None)

    def records(self):
        """Every nonempty lease record in the three lease folders."""
        found = []
        for folder in (self.lease_dir, self.project_leases, self.common):
            for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
                with open(os.path.join(folder, name)) as f:
                    text = f.read()
                if text:
                    found.append((folder, name, text))
        return found

    def stop_all(self):
        for release in self.releases:
            open(release, "w").close()
        for held in self.listeners:
            held.close()
        for process in self.processes:
            try:
                process.communicate(timeout=LIMIT)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()

    def block(self, mode, pool, offset, run):
        return ["test-environment: %s ready" % mode, "MULTIPLI_SQL_POOL=%s" % pool,
                "MULTIPLI_LOCAL_PORT_OFFSET=%d" % offset, "E2E_PORT=%d" % (3100 + offset),
                "E2E_DEV_PORT=%d" % (3101 + offset), "MULTIPLI_SQL_WORKER_METADATA=%s/worker.json" % run,
                "MULTIPLI_SQL_REPOSITORY_METADATA=%s/repository.json" % run,
                "MULTIPLI_LOCAL_LOCK_DIRECTORY=%s/lock" % run, "MULTIPLI_LOCAL_SETUP_STATE=%s/setup-state" % run,
                "test-environment: end"]

    def assertNothingLeft(self, pool="pool-1"):
        self.assertEqual([], self.records())
        self.assertFalse(os.path.exists(self.run_folder(pool)))


class InventoryAndSkillTests(unittest.TestCase):
    """Criteria 1 and 5, and the doc of the command."""
    DOC = os.path.join(ROOT, ".process", "project", "test-environment.md")
    SKILLS = (os.path.join(ROOT, ".claude", "skills", "test-environment", "SKILL.md"),
              os.path.join(ROOT, ".github", "skills", "test-environment", "SKILL.md"))

    def doc(self):
        self.assertTrue(os.path.isfile(self.DOC), "%s is missing" % self.DOC)
        with open(self.DOC) as f:
            return f.read()

    def test_criterion_1_the_doc_inventories_every_row_of_the_issue_table_with_a_source_line_and_an_owner(self):
        text = self.doc()
        self.assertIn("## Inventory at 9e32c1a88", text)
        self.assertIn("(`git log --oneline 82cc1f5..9e32c1a88 | wc -l`)", text)
        shas = {word for word in re.findall(r"\b[0-9a-f]{7,40}\b", text) if re.search(r"[0-9]", word)}
        self.assertEqual({"82cc1f5", "9e32c1a88"}, shas)  # the issue's source and the pinned main; both are published
        section = text.split("## Inventory at 9e32c1a88", 1)[1].split("\n## ", 1)[0]
        rows = [line for line in section.splitlines() if re.match(r"\| [0-9]+ \|", line)]
        self.assertEqual(list(range(1, 13)), [int(re.match(r"\| ([0-9]+) \|", row).group(1)) for row in rows])
        for row in rows:
            with self.subTest(row=row[:40]):
                self.assertRegex(row, r"`[A-Za-z0-9_./-]+:[0-9]+")
                self.assertRegex(row, r"holds|changed")
                self.assertRegex(row, r"#2310|#2311|none")

    def test_the_doc_names_every_variable_every_exit_code_and_the_modes(self):
        text = self.doc()
        for word in SET + REMOVED + ("train", "daily-merge", "--task", "Exit codes") + tuple(
                "| %d |" % code for code in sorted(CODES.values())):
            with self.subTest(word=word):
                self.assertIn(word, text)

    def test_criterion_2_the_doc_and_both_skills_name_the_matrix_route_through_the_command(self):
        self.assertIn(ROUTE, self.doc())
        for path in self.SKILLS:
            with self.subTest(path=path), open(path) as f:
                self.assertIn(ROUTE, f.read())

    def test_criterion_5_both_skills_are_identical_and_name_only_the_command(self):
        texts = []
        for path in self.SKILLS:
            self.assertTrue(os.path.isfile(path), "%s is missing" % path)
            with open(path) as f:
                texts.append(f.read())
        self.assertEqual(texts[0], texts[1])
        text = texts[0]
        self.assertTrue(text.startswith("---\nname: test-environment\ndescription: "))
        self.assertIn(".process/project/test-environment <train|daily-merge> [--task <label>] <command>...", text)
        self.assertIn(".process/project/test-environment.md", text)
        self.assertNotRegex(text, r"(?i)export")
        self.assertNotRegex(text, r"(?i)offset")
        self.assertNotRegex(text, r"\b[A-Z][A-Z0-9_]*=")
        self.assertNotRegex(text, r"\b[0-9]{4,5}\b")


class ContractTests(TreeCase):
    """Criteria 2 and 3: the variables, the fixed block and the exit codes."""

    def test_criterion_2_the_output_block_is_fixed_and_precedes_the_command_output(self):
        run = self.run_folder("pool-1")
        code, out, err = self.command(["train"] + PRINT_ENV)
        lines = out.splitlines()
        self.assertEqual((0, [], self.block("train", "pool-1", 1000, run)), (code, err, lines[:10]))
        self.assertEqual(11, len(lines))

    def test_criterion_2_daily_merge_prints_its_own_mode_line_and_the_same_variables(self):
        code, out, err = self.command(["daily-merge"] + PRINT_ENV)
        self.assertEqual((0, [], self.block("daily-merge", "pool-1", 1000, self.run_folder("pool-1"))),
                         (code, err, out.splitlines()[:10]))

    def test_criterion_2_the_child_gets_every_variable_overriding_what_it_inherited(self):
        for mode in ("train", "daily-merge"):
            with self.subTest(mode=mode):
                code, out, err = self.command([mode] + PRINT_ENV, env=self.env(**STALE, SYNTHETIC_CALLER="retained"))
                self.assertEqual((0, []), (code, err))
                child = json.loads(out.split("test-environment: end\n", 1)[1])
                self.assertEqual("retained", child.get("SYNTHETIC_CALLER"))
                run = self.run_folder("pool-1")
                self.assertEqual({"MULTIPLI_SQL_POOL": "pool-1", "MULTIPLI_LOCAL_PORT_OFFSET": "1000", "E2E_PORT": "4100",
                                  "E2E_DEV_PORT": "4101", "MULTIPLI_SQL_WORKER_METADATA": run + "/worker.json",
                                  "MULTIPLI_SQL_REPOSITORY_METADATA": run + "/repository.json",
                                  "MULTIPLI_LOCAL_LOCK_DIRECTORY": run + "/lock",
                                  "MULTIPLI_LOCAL_SETUP_STATE": run + "/setup-state"},
                                 {name: child.get(name) for name in SET})

    def test_criterion_2_an_inherited_stale_override_that_the_command_removes_never_reaches_the_child(self):
        code, out, err = self.command(["train"] + PRINT_ENV, env=self.env(**STALE))
        self.assertEqual((0, []), (code, err))
        child = json.loads(out.split("test-environment: end\n", 1)[1])
        self.assertEqual([], [name for name in REMOVED if name in child])

    def test_criterion_2_the_offset_comes_from_the_pool_taken_never_from_the_caller(self):
        for number in range(1, 4):
            self.sql_lease_hold("held-%d" % number)
        code, out, err = self.command(["train"] + PRINT_ENV, env=self.env(MULTIPLI_LOCAL_PORT_OFFSET="0"))
        self.assertEqual((0, self.block("train", "pool-4", 4000, self.run_folder("pool-4"))),
                         (code, out.splitlines()[:10]))

    def test_the_run_folder_is_private_and_every_other_value_is_derived(self):
        process, pid, child, release = self.hold(env=self.env(**STALE))
        folder = self.run_folder("pool-1")
        self.assertEqual((0o700, 0o700), (stat.S_IMODE(os.stat(folder).st_mode),
                                          stat.S_IMODE(os.stat(child["MULTIPLI_LOCAL_LOCK_DIRECTORY"]).st_mode)))
        open(release, "w").close()
        self.finish(process)

    def test_the_lease_label_is_the_mode_then_the_task(self):
        for args, label in ((["train", "--task", "x1"], "train-x1"), (["daily-merge"], "daily-merge"),
                            (["daily-merge", "--task", "2310"], "daily-merge-2310"), (["train"], "train")):
            with self.subTest(args=args):
                process, pid, child, release = self.hold(args)
                folder = self.lease_dir
                with open(os.path.join(folder, "pool-1")) as f:
                    record = json.load(f)
                open(release, "w").close()
                self.finish(process)
                self.assertEqual({"pid": process.pid, "task": label}, record)

    def test_criterion_3_two_runs_with_equal_pool_state_give_the_same_output_and_code(self):
        for mode in ("train", "daily-merge"):
            with self.subTest(mode=mode):
                first = self.command([mode, "--task", "t"] + PRINT_ENV)
                second = self.command([mode, "--task", "t"] + PRINT_ENV)
                self.assertEqual(0, first[0])
                self.assertEqual(first, second)

    def test_criterion_3_a_command_that_exits_zero_exits_zero_and_leaves_nothing(self):
        self.assertEqual((0, []), self.command(["train", sys.executable, "-I", "-c", "pass"])[::2])
        self.assertNothingLeft()

    def refused(self, args, code, message):
        """`args` ends with `code` and the one stderr line `message`, nothing on stdout and nothing left behind."""
        self.assertEqual((code, "", ["test-environment: " + message]), self.command(args))
        self.assertNothingLeft()

    def test_criterion_3_no_arguments_is_30_no_mode_given(self):
        self.refused([], CODES["no mode"], "no mode given: the valid modes are %s" % MODES)

    def test_criterion_3_no_command_is_18(self):
        for args in (["train"], ["train", "--task", "x"], ["daily-merge"]):
            with self.subTest(args=args):
                self.refused(args, CODES["no command"], "no command given; " + USAGE)

    def test_criterion_3_a_bad_task_label_is_19(self):
        for args in (["train", "--task"], ["train", "--task", "a b", "true"], ["train", "--task", "-x", "true"]):
            with self.subTest(args=args):
                self.refused(args, CODES["task"], "the --task label is missing, is not a valid label or is too long; " + USAGE)

    def test_criterion_3_a_command_starting_with_a_dash_is_20_naming_it(self):
        for args, command in ((["train", "-c", "true"], "-c"), (["train", "--wait", "1", "true"], "--wait"),
                              (["train", "--task", "x", "--task", "y", "true"], "--task")):
            with self.subTest(args=args):
                self.refused(args, CODES["flag"], "the command %r starts with '-'; %s" % (command, USAGE))

    def test_criterion_3_the_task_and_the_mode_together_fit_a_lease_label(self):
        for mode, longest in (("train", 58), ("daily-merge", 52)):
            with self.subTest(mode=mode):
                ok = self.command([mode, "--task", "a" * longest, sys.executable, "-I", "-c", "pass"])
                refused = self.command([mode, "--task", "a" * (longest + 1), sys.executable, "-I", "-c", "pass"])
                self.assertEqual((0, CODES["task"]), (ok[0], refused[0]))
                self.assertEqual(("", ["test-environment: the --task label is missing, is not a valid label or is too "
                                       "long; " + USAGE]), refused[1:])
        self.assertNothingLeft()

    def test_criterion_3_a_project_json_that_cannot_be_used_is_21_with_sql_leases_message_kept(self):
        self.write_project("{not json")
        code, out, err = self.command(["train", "true"])
        self.assertEqual((CODES["project"], ""), (code, out))
        self.assertEqual(1, len(err))
        self.assertRegex(err[0], r"^test-environment: project\.json .*project\.json is not JSON$")
        self.assertNothingLeft()

    def test_criterion_3_a_settings_file_that_cannot_be_used_is_22_with_sql_leases_message_kept(self):
        path = os.path.join(self.settings_dir, "sql-lease.json")
        write_json(path, "{not json")
        code, out, err = self.command(["train", "true"])
        self.assertEqual((CODES["settings"], ""), (code, out))
        self.assertEqual(["test-environment: settings %s is not JSON" % path], err)
        self.assertNothingLeft()

    def test_criterion_3_more_than_five_pools_to_lease_is_23(self):
        names = POOLS + ["pool-6"]
        self.write_project(dict(PROJECT, sqlPools={key: value for key, value in dict(PROJECT["sqlPools"], pools=names).items()
                                                   if key != "poolCount"}))
        self.refused(["train", "true"], CODES["cap"],
                     "more than 5 task pools can be leased (6): lower poolCount or list fewer pools")

    def test_criterion_3_a_project_with_no_pools_is_24_and_runs_no_command(self):
        marker = os.path.join(self.tmp, "ran")
        self.write_project(dict(PROJECT, sqlPools={"variable": VARIABLE}))
        self.refused(["train", sys.executable, "-I", "-c", "open(%r, 'w')" % marker], CODES["no pools"],
                     "no SQL pools are configured")
        self.assertFalse(os.path.exists(marker))

    def test_criterion_3_nothing_leasable_is_25_and_is_not_every_pool_held(self):
        self.write_project(dict(PROJECT, sqlPools=dict(PROJECT["sqlPools"], poolCount=0)))
        self.refused(["train", "true"], CODES["none leasable"],
                     "no pool can be leased: poolCount and reviewerPool leave none")

    def test_criterion_3_a_lease_folder_that_cannot_be_used_is_26(self):
        write_json(os.path.join(self.settings_dir, "sql-lease.json"), {"leaseDir": os.path.join(self.tmp, "file")})
        open(os.path.join(self.tmp, "file"), "w").close()
        code, out, err = self.command(["train", "true"])
        self.assertEqual((CODES["lease folder"], "", 1), (code, out, len(err)))
        self.assertRegex(err[0], r"^test-environment: .*%s" % re.escape(os.path.join(self.tmp, "file")))
        self.assertNothingLeft()

    def test_criterion_3_a_lease_record_that_cannot_be_written_is_27_and_leaves_nothing(self):
        code, out, err, seen = self.patched({"kind": "record"}, ["train", "true"])
        self.assertEqual((CODES["record"], ""), (code, out))
        self.assertEqual(["test-environment: the lease record can't be written: synthetic"], err)
        self.assertNothingLeft()

    def test_criterion_3_a_run_folder_parent_others_can_enter_is_28_and_runs_no_command(self):
        parent = os.path.join(self.temporary, "test-environment-%d" % os.getuid())
        os.mkdir(parent, 0o700)
        os.chmod(parent, 0o750)  # group-readable: not private
        marker = os.path.join(self.tmp, "ran")
        code, out, err = self.command(["train", sys.executable, "-I", "-c", "open(%r, 'w')" % marker])
        self.assertEqual((CODES["run folder"], ""), (code, out))
        self.assertEqual(["test-environment: %s is not a private folder of this user" % parent], err)
        self.assertFalse(os.path.exists(marker))

    def test_criterion_3_a_run_folder_that_cannot_be_made_is_28(self):
        parent = os.path.join(self.temporary, "test-environment-%d" % os.getuid())
        os.mkdir(parent, 0o700)
        os.chmod(parent, 0o500)  # private, but nothing can be made in it
        self.addCleanup(os.chmod, parent, 0o700)
        code, out, err = self.command(["train", "true"])
        self.assertEqual((CODES["run folder"], ""), (code, out))
        self.assertEqual(["test-environment: %s can't be made: Permission denied" % os.path.join(parent, "pool-1")], err)

    def test_criterion_3_a_command_that_cannot_be_found_is_15_with_nothing_on_stdout_and_no_lease(self):
        code, out, err = self.command(["train", "no-such-command-2310"])
        self.assertEqual((CODES["not found"], ""), (code, out))
        self.assertEqual(["test-environment: no-such-command-2310 can't be run: not found"], err)
        self.assertFalse(os.path.exists(self.lease_dir) or os.path.exists(self.common))
# G5: L581 -> L582-L585 ../test_environment.py:L592-L593,L806-L835
    def test_criterion_3_a_command_that_cannot_be_found_is_15_before_the_project_is_read(self):
        """Mutation-red (F5 m44): the command is checked before configure reads project.json."""
        self.write_project("{not json")
        code, out, err = self.command(["train", "no-such-command-2310"])
        self.assertEqual((CODES["not found"], "", ["test-environment: no-such-command-2310 can't be run: not found"]),
                         (code, out, err))

    def assertFoundButNotStarted(self, command, env=None):
        code, out, err = self.command(["train", command], env=env)
        self.assertEqual((CODES["start"], self.block("train", "pool-1", 1000, self.run_folder("pool-1"))),
                         (code, out.splitlines()))
        self.assertEqual(1, len(err))
        self.assertRegex(err[0], r"^test-environment: %s can't be run: (?!not found)" % re.escape(command))
        self.assertNothingLeft()

    def test_criterion_3_a_non_executable_file_given_by_path_is_29_not_15(self):
        plain = os.path.join(self.tmp, "noexec")
        open(plain, "w").close()
        os.chmod(plain, 0o644)
        self.assertFoundButNotStarted(plain)

    def test_criterion_3_a_non_executable_file_found_on_path_is_29_not_15(self):
        shim = os.path.join(self.tmp, "bin")
        os.mkdir(shim)
        plain = os.path.join(shim, "noexec-2310")
        open(plain, "w").close()
        os.chmod(plain, 0o644)
        self.assertFoundButNotStarted("noexec-2310", env=self.env(PATH=shim + os.pathsep + os.environ["PATH"]))

    def test_criterion_3_a_dangling_symlink_given_by_path_is_29_not_15(self):
        link = os.path.join(self.tmp, "dangling")
        os.symlink(os.path.join(self.tmp, "nowhere"), link)
        self.assertFoundButNotStarted(link)

    def test_criterion_3_a_directory_given_by_path_is_29_not_15(self):
        folder = os.path.join(self.tmp, "folder")
        os.mkdir(folder)
        self.assertFoundButNotStarted(folder)
# G5: L621 -> L622 ../matrix_fixture.py:L45 ../matrix_fixture.py:L43-L49,L265
    def test_criterion_2_the_children_see_the_metadata_paths_and_the_pool_that_the_matrix_fixture_reads(self):
        with open(os.path.join(ROOT, ".process", "project", "matrix_fixture.py")) as f:
            # Match the metadata and pool fallbacks in matrix_fixture.py:43–49,265.
            read = re.findall(r'os\.environ\.get\("([A-Z0-9_]+)"\)', f.read())
        self.assertEqual(["MULTIPLI_SQL_WORKER_METADATA", "MULTIPLI_SQL_REPOSITORY_METADATA", "MULTIPLI_SQL_POOL"], read)
        code, out, err = self.command(["train"] + PRINT_ENV)
        self.assertEqual((0, []), (code, err))
        child = json.loads(out.split("test-environment: end\n", 1)[1])
        run = self.run_folder("pool-1")
        self.assertEqual([run + "/worker.json", run + "/repository.json", "pool-1"], [child.get(name) for name in read])
# G5: L631 -> L632-L636 ../test_environment.py:L643-L650,L655-L660,L434-L445 ../../scripts/row-runner.py:L182-L187
    def test_a_child_with_no_fixture_gets_no_fixture_run_folder(self):
        """#2640: with no matrixFixture there is no round fixture, so row-runner's on-fixture step finds none to run on."""
        env = self.env()
        env.pop("MULTIPLI_FIXTURE_RUN_DIRECTORY", None)
        code, out, err = self.command(["train"] + PRINT_ENV, env=env)
        child = json.loads(out.split("test-environment: end\n", 1)[1])
        self.assertEqual((0, None), (code, child.get("MULTIPLI_FIXTURE_RUN_DIRECTORY")))

    def test_criterion_3_a_command_that_cannot_be_started_is_29_after_the_block_and_leaves_nothing(self):
        broken = os.path.join(self.tmp, "broken")
        with open(broken, "w") as f:
            f.write("not a program\n")
        os.chmod(broken, 0o755)
        code, out, err = self.command(["train", broken])
        self.assertEqual((CODES["start"], self.block("train", "pool-1", 1000, self.run_folder("pool-1"))), (code, out.splitlines()))
        self.assertEqual(1, len(err))
        self.assertRegex(err[0], r"^test-environment: %s can't be run: " % re.escape(broken))
        self.assertNothingLeft()

    def test_criterion_3_a_command_that_exits_nonzero_is_16_naming_its_code(self):
        code, out, err = self.command(["train", sys.executable, "-I", "-c", "raise SystemExit(3)"])
        self.assertEqual((CODES["failed"], ["test-environment: the command exited with code 3"]), (code, err))
        self.assertNothingLeft()

    def test_criterion_3_a_command_killed_by_a_signal_is_16_naming_the_signal(self):
        code, out, err = self.command(["train", sys.executable, "-I", "-c",
                                       "import os, signal; os.kill(os.getpid(), signal.SIGKILL)"])
        self.assertEqual(16, code)
        self.assertEqual(1, len(err))
        self.assertIn("SIGKILL", err[0])
        self.assertIn("137", err[0])
        self.assertNothingLeft()

    def test_the_wrapper_runs_the_script(self):
        shim = os.path.join(self.tmp, "bin")
        os.mkdir(shim)
        with open(os.path.join(shim, "python3"), "w") as f:
            f.write('#!/bin/sh\nexec "%s" "$@"\n' % sys.executable)
        os.chmod(os.path.join(shim, "python3"), 0o755)
        env = self.env(PATH=shim + os.pathsep + os.environ.get("PATH", ""))
        self.assertEqual(CODES["no mode"], self.command([], env=env, program=["bash", self.wrapper])[0])
        code, out, err = self.command(["bogus", "true"], env=env, program=["bash", self.wrapper])
        self.assertEqual((11, ""), (code, out))


class ModeTests(TreeCase):
    """Criterion 9: only exactly train, daily-merge or review."""

    def test_criterion_9_every_other_mode_is_refused_with_11_naming_both_modes_and_leases_nothing(self):
        for mode in ("Train", " train", "train ", "trains", "", "train,daily-merge", "daily_merge", "DAILY-MERGE",
                     "train\n", "--task", "-h", "tra", "t", "daily", "daily-merg", "train-", "daily-merge-"):
            with self.subTest(mode=mode):
                code, out, err = self.command([mode, "true"])
                self.assertEqual((11, "", 1), (code, out, len(err)))
                self.assertRegex(err[0], r"^test-environment: .*train.*daily-merge|^test-environment: .*daily-merge.*train")
                self.assertIn(MODES, err[0])
        self.assertFalse(os.path.exists(self.lease_dir) or os.path.exists(self.common))

    def test_criterion_9_the_mode_is_checked_before_the_arguments(self):
        self.assertEqual(CODES["mode"], self.command(["bogus"])[0])
        self.assertEqual(CODES["no mode"], self.command([])[0])


class LeaseTests(TreeCase):
    """Criteria 4, 6, 7 and 8: the lease, the ports and nothing left half-configured."""

    def test_criterion_7_every_pool_held_is_13_naming_all_five_holders_and_never_codex(self):
        held = [self.sql_lease_hold("task-%d" % number) for number in range(1, 6)]
        code, out, err = self.command(["train", "true"])
        self.assertEqual((13, "", 1), (code, out, len(err)))
        for number, (process, pool) in enumerate(held, 1):
            with self.subTest(pool=pool):
                self.assertIn("%s pid %d task task-%d" % (pool, process.pid, number), err[0])
        self.assertIn("all 5 pools are held", err[0])
        for folder in (self.lease_dir, self.project_leases, self.common):
            self.assertFalse(os.path.exists(os.path.join(folder, "codex")))
        self.assertFalse(os.path.exists(self.run_folder("pool-1")))

    def test_criterion_8_a_stale_holder_is_reclaimed_and_sql_leases_line_is_printed(self):
        stale = dead_pid()
        os.makedirs(self.lease_dir, mode=0o700)
        with open(os.path.join(self.lease_dir, "pool-1"), "w") as f:
            f.write(json.dumps({"pid": stale, "task": "old"}))
        os.chmod(os.path.join(self.lease_dir, "pool-1"), 0o600)
        code, out, err = self.command(["train", sys.executable, "-I", "-c", "pass"])
        self.assertEqual((0, ["sql-lease: reclaimed pool-1 pid %d task old from a stale holder that is gone" % stale]),
                         (code, err))
        self.assertEqual("pool-1", out.splitlines()[1].split("=")[1])
        self.assertNothingLeft()

    def test_criterion_6_two_concurrent_runs_get_different_pools_and_disjoint_ports(self):
        first = self.hold()
        second = self.hold()
        pools = [first[2][VARIABLE], second[2][VARIABLE]]
        profiles = [{base + int(found[2]["MULTIPLI_LOCAL_PORT_OFFSET"]) for base, _ in PORTS} for found in (first, second)]
        self.assertEqual(2, len(set(pools)))
        self.assertEqual(set(), profiles[0] & profiles[1])
        self.assertEqual([4100, 5100], [int(first[2]["E2E_PORT"]), int(second[2]["E2E_PORT"])])

    @staticmethod
    def band(pool_place=1):
        """The 20 candidate offsets of the pool at place `pool_place`, in the order they are tried."""
        return [1000 * pool_place + 50 * j for j in range(20)]

    def exhausted(self, port, variable, pool="pool-1"):
        """The stderr line of a pool whose 20 candidates are all busy, the last one at `port` (`variable`)."""
        return ("test-environment: %s has no free offset in 20 candidates; at the last, %d, port %d is in use (%s)"
                % (pool, self.band()[-1], port, variable))

    def test_criterion_4_a_band_held_on_one_port_is_14_naming_the_pool_the_last_port_and_its_variable(self):
        for base, variable in PORTS:
            ports = [base + offset for offset in self.band()]
            with self.subTest(port=base):
                busy = [listener("127.0.0.1", port) for port in ports]  # None where something else already holds it
                try:
                    code, out, err, seen = self.patched({"kind": "only", "ports": ports}, ["train", "true"])
                finally:
                    for held in busy:
                        if held:
                            held.close()
                self.assertEqual((14, "", 1), (code, out, len(err)))
                self.assertEqual(self.exhausted(ports[-1], variable), err[0])
                self.assertNothingLeft()
        self.assertEqual(0, self.patched({"kind": "only", "ports": [4101]}, ["train", "true"])[0])

    def test_criterion_4_a_port_busy_on_127_0_0_1_in_every_candidate_is_14(self):
        for address in ADDRESSES:
            with self.subTest(address=address):
                code, out, err, seen = self.patched({"kind": "bind", "errors": {address: "EADDRINUSE"}},
                                                    ["train", "true"])
                self.assertEqual((14, "", 1), (code, out, len(err)))
                self.assertEqual(self.exhausted(54485 + 1950, "MULTIPLI_LOCAL_PORT_OFFSET"), err[0])
                self.assertNothingLeft()

    def test_criterion_2_a_listener_on_the_first_candidate_moves_the_run_to_the_next_offset_of_the_band(self):
        for mode in ("train", "daily-merge"):
            with self.subTest(mode=mode):
                busy = listener("127.0.0.1", 44087 + 1000)
                try:
                    code, out, err, seen = self.patched({"kind": "only", "ports": [44087 + 1000]}, [mode, "true"])
                finally:
                    if busy:
                        busy.close()
                self.assertEqual((0, []), (code, err))
                self.assertEqual(self.block(mode, "pool-1", 1050, self.run_folder("pool-1")), out.splitlines())
                self.assertNothingLeft()

    def test_criterion_2_each_candidate_is_checked_over_the_whole_profile_in_ascending_order(self):
        busy = [["127.0.0.1", 44087 + 1000], ["127.0.0.1", 3101 + 1050], ["127.0.0.1", 54485 + 1100]]
        code, out, err, seen = self.patched({"kind": "bind", "busy": busy}, ["train", "true"])
        self.assertEqual((0, []), (code, err))
        self.assertEqual(["MULTIPLI_LOCAL_PORT_OFFSET=1150", "E2E_PORT=4250", "E2E_DEV_PORT=4251"],
                         out.splitlines()[2:5])
        chosen = {(address, base + 1150) for address in ADDRESSES for base, _ in PORTS}
        self.assertLessEqual(chosen, {tuple(probe) for probe in seen})

    def test_criterion_2_the_last_candidate_of_the_band_is_chosen_when_the_nineteen_before_it_are_busy(self):
        busy = [["127.0.0.1", 44087 + offset] for offset in self.band()[:-1]]
        code, out, err, seen = self.patched({"kind": "bind", "busy": busy}, ["train", "true"])
        self.assertEqual((0, []), (code, err))
        self.assertEqual("MULTIPLI_LOCAL_PORT_OFFSET=1950", out.splitlines()[2])
        self.assertEqual(self.band(), sorted({probe[1] - 44087 for probe in seen if probe[1] - 44087 in self.band()}))

    def test_criterion_2_the_band_of_a_later_pool_starts_at_its_place_times_a_thousand(self):
        self.hold()
        code, out, err, seen = self.patched({"kind": "bind", "busy": [["127.0.0.1", 44087 + 2000]]}, ["train", "true"])
        self.assertEqual((0, []), (code, err))
        self.assertEqual(["MULTIPLI_SQL_POOL=pool-2", "MULTIPLI_LOCAL_PORT_OFFSET=2050"], out.splitlines()[1:3])

    def test_criterion_4_every_port_is_probed_once_on_127_0_0_1_and_on_no_other_address(self):
        code, out, err, seen = self.patched({"kind": "bind"}, ["train", "true"])
        self.assertEqual(0, code)
        self.assertEqual(sorted(["127.0.0.1", base + 1000] for base, _ in PORTS), sorted(seen))

    def test_criterion_4_the_ports_are_checked_only_after_the_lease_is_held_and_released_with_it(self):
        ports = [3101 + offset for offset in self.band()]
        busy = [listener("127.0.0.1", port) for port in ports]
        try:
            self.assertEqual(14, self.patched({"kind": "only", "ports": ports}, ["train", "true"])[0])
            process, pool = self.sql_lease_hold("other")
            self.assertEqual("pool-1", pool)  # the failed run left pool-1 free for the next lease
        finally:
            for held in busy:
                if held:
                    held.close()

    def test_criterion_4_the_lease_records_are_empty_and_the_run_folder_gone_after_a_stopped_run(self):
        process, pid, child, release = self.hold()
        open(release, "w").close()
        self.assertEqual(0, self.finish(process)[0])
        self.assertNothingLeft()

    def test_a_run_folder_left_by_a_killed_run_is_replaced(self):
        stale = os.path.join(self.run_folder("pool-1"), "lock")
        os.mkdir(os.path.dirname(os.path.dirname(stale)), 0o700)
        os.makedirs(stale, mode=0o700)
        open(os.path.join(stale, "old"), "w").close()
        process, pid, child, release = self.hold()
        self.assertEqual([], os.listdir(child["MULTIPLI_LOCAL_LOCK_DIRECTORY"]))
        open(release, "w").close()
        self.finish(process)
        self.assertNothingLeft()


    def leftover(self, make):
        """Runs the command with `make(path)` having put an entry at the pool's run path: (the code, the lines of stdout)."""
        path = self.run_folder("pool-1")
        os.mkdir(os.path.dirname(path), 0o700)
        make(path)
        code, out, err = self.command(["train", sys.executable, "-I", "-c", "pass"])
        self.assertEqual((0, []), (code, err))
        self.assertNothingLeft()
        return out.splitlines()

    def test_a_dangling_symlink_at_the_run_path_is_replaced(self):
        self.leftover(lambda path: os.symlink(os.path.join(self.tmp, "nowhere"), path))

    def test_a_plain_file_at_the_run_path_is_replaced(self):
        self.leftover(lambda path: open(path, "w").close())

    def test_a_symlink_to_a_folder_at_the_run_path_is_replaced_and_never_followed(self):
        target = os.path.join(self.tmp, "target")
        os.mkdir(target)
        open(os.path.join(target, "keep"), "w").close()
        self.leftover(lambda path: os.symlink(target, path))
        self.assertEqual(["keep"], os.listdir(target))

    def test_the_child_holds_the_lease_after_the_run_is_killed(self):
        process, pid, child, release = self.hold()
        process.kill()
        process.wait()
        other, pool = self.sql_lease_hold("other")
        self.assertEqual("pool-2", pool)  # pool-1 stays held by the command that inherited its lease


class SignalTests(TreeCase):
    """Criterion 3 (code 17) and criterion 4: an interrupt leaves nothing and kills the command's group."""

    def test_a_signal_mid_run_is_17_naming_it_kills_the_command_and_leaves_nothing(self):
        for name in ("SIGINT", "SIGTERM", "SIGHUP"):
            with self.subTest(signal=name):
                process, pid, child, release = self.hold()
                process.send_signal(getattr(signal, name))
                code, out, err = self.finish(process)
                end = time.monotonic() + EXIT
                while alive(pid) and time.monotonic() < end:
                    time.sleep(0.02)
                self.assertEqual((17, ["test-environment: interrupted by %s" % name], False), (code, err, alive(pid)))
                self.assertNothingLeft()

    def test_a_signal_during_or_right_after_the_lease_is_17_and_leaves_no_record_and_no_command(self):
        marker = os.path.join(self.tmp, "ran")
        for kind in ("before", "after"):
            for name in ("SIGINT", "SIGTERM", "SIGHUP"):
                with self.subTest(kind=kind, signal=name):
                    code, out, err, seen = self.patched({"kind": kind, "signal": name},
                                                        ["train", sys.executable, "-I", "-c", "open(%r, 'w')" % marker])
                    self.assertEqual((CODES["signal"], "", ["test-environment: interrupted by %s" % name]),
                                     (code, out, err))
                    self.assertFalse(os.path.exists(marker))
                    self.assertNothingLeft()

    def test_a_signal_right_after_the_run_folder_is_made_is_17_and_the_command_never_starts(self):
        marker = os.path.join(self.tmp, "ran")
        for name in ("SIGINT", "SIGTERM", "SIGHUP"):
            with self.subTest(signal=name):
                code, out, err, seen = self.patched({"kind": "folder", "signal": name},
                                                    ["train", sys.executable, "-I", "-c", "open(%r, 'w')" % marker])
                self.assertEqual((CODES["signal"], "", ["test-environment: interrupted by %s" % name]), (code, out, err))
                self.assertFalse(os.path.exists(marker))
                self.assertNothingLeft()

    def test_a_signal_just_before_the_stop_handler_is_armed_is_seen_by_the_checkpoint_that_follows(self):
        marker = os.path.join(self.tmp, "ran")
        for name in ("SIGINT", "SIGTERM", "SIGHUP"):
            with self.subTest(signal=name):
                code, out, err, seen = self.patched({"kind": "arm", "signal": name},
                                                    ["train", sys.executable, "-I", "-c", "open(%r, 'w')" % marker])
                self.assertEqual((CODES["signal"], "", ["test-environment: interrupted by %s" % name]), (code, out, err))
                self.assertFalse(os.path.exists(marker))
                self.assertNothingLeft()

    def test_a_signal_during_the_cleanup_after_the_command_never_cuts_the_cleanup_short(self):
        for name in ("SIGINT", "SIGTERM", "SIGHUP"):
            with self.subTest(signal=name):
                code, out, err, seen = self.patched({"kind": "cleanup", "signal": name},
                                                    ["train", sys.executable, "-I", "-c", "pass"])
                self.assertEqual((0, []), (code, err))
                self.assertNothingLeft()

    def test_three_signals_at_once_just_before_the_command_starts_end_the_run_with_17_and_cut_nothing_short(self):
        marker = os.path.join(self.tmp, "ran")
        code, out, err, seen = self.patched({"kind": "launch", "all": True}, ["train", sys.executable, "-I", "-c",
                                                                              "open(%r, 'w')" % marker])
        self.assertEqual((CODES["signal"], ["test-environment: interrupted by SIGHUP"]), (code, err))
        self.assertFalse(os.path.exists(marker))
        self.assertNothingLeft()

    def test_a_signal_just_before_the_command_starts_ends_the_run_promptly_with_17_and_no_command(self):
        marker = os.path.join(self.tmp, "ran")
        wait = "import os, time; open(%r, 'w').write(str(os.getpid())); time.sleep(6)" % marker
        for name in ("SIGINT", "SIGTERM", "SIGHUP"):
            with self.subTest(signal=name):
                begin = time.monotonic()
                code, out, err, seen = self.patched({"kind": "launch", "signal": name},
                                                    ["train", sys.executable, "-I", "-c", wait])
                self.assertLess(time.monotonic() - begin, 2)
                self.assertEqual((CODES["signal"], ["test-environment: interrupted by %s" % name]), (code, err))
                self.assertFalse(os.path.exists(marker))
                self.assertNothingLeft()
# G5: L942 -> L943-L945 ../test_environment.py:L586-L587,L839-L856
    def test_three_signals_at_once_before_the_lease_end_the_run_naming_the_first_one_received(self):
        """Mutation-red (F5 M02): with nothing armed the signals queue, and the checkpoint names the first received."""
        code, out, err, seen = self.patched({"kind": "before", "all": True}, ["train", sys.executable, "-I", "-c", "pass"])
        self.assertEqual((CODES["signal"], "", ["test-environment: interrupted by SIGHUP"]), (code, out, err))
        self.assertNothingLeft()
# G5: L948-L949 -> L950-L953 ../test_environment.py:L586-L587,L766-L770
    def assertEndsBefore(self, patch, following):
        """The run with `patch`, whose signal arrives with nothing armed, ends with 17 before the step `following`,
        which would exit 99, and leaves nothing."""
        code, out, err, seen = self.patched(dict(patch, signal="SIGTERM", forbid=[following]),
                                            ["train", sys.executable, "-I", "-c", "pass"])
        self.assertEqual((CODES["signal"], ["test-environment: interrupted by SIGTERM"]), (code, err))
        self.assertNothingLeft()
# G5: L956 -> L957-L961 ../test_environment.py:L776-L784
    def test_a_signal_between_two_steps_of_the_lead_up_ends_the_run_with_17_before_the_next_step(self):
        """Mutation-red (F5 m39-m41): lead_up's checkpoint after each step ends the run before the next."""
        for patch, following in (({"kind": "after"}, "record_lease"),
                                 ({"kind": "step", "step": "armed_call", "nth": 1}, "pool_offset"),
                                 ({"kind": "step", "step": "pool_offset"}, "make_run_folder")):
            with self.subTest(following=following):
                self.assertEndsBefore(patch, following)
# G5: L964 -> L965-L965 ../test_environment.py:L790-L791
    def test_a_signal_right_after_the_metadata_is_written_ends_the_run_with_17_before_the_childs_environment(self):
        """Mutation-red (F5 m42): inspect_metadata's checkpoint after the armed inspection."""
        self.assertEndsBefore({"kind": "step", "step": "armed_call", "nth": 2}, "child_environment")
# G5: L968 -> L969-L969 ../test_environment.py:L798-L800
    def test_a_signal_right_after_the_command_ends_is_17_and_not_the_commands_exit(self):
        """Mutation-red (F5 m43): command_run's checkpoint after the armed command."""
        self.assertEndsBefore({"kind": "step", "step": "armed_call", "nth": 3}, "command_exit")

# G5: L976 -> L977 L1016-L1025
# A fake project adapter, run as `<script> provision|drop --repo <root> --output <folder>` like matrix_fixture.py. It logs
# each call (with whether the lease record was still held and what the metadata variables held), and on provision makes
# <output>/environment.json (mode 0600) with the three round names, each valued "SECRET-VALUE-<n>" for the n-th provision.
# FIX_FAIL: "provision" refuses with an adapter text, "empty" makes no environment.json, "drop" fails the cleanup,
# "dropclean" fails it after removing <output>, and "droplink" after putting a link to FIX_LINK in its place.
FAKE_ADAPTER = """
import json, os, shutil, sys
action = sys.argv[1]
args = dict(zip(sys.argv[2::2], sys.argv[3::2]))
log, pool = os.environ["FIX_LOG"], os.environ.get("MULTIPLI_SQL_POOL")
calls = [json.loads(line) for line in open(log)] if os.path.exists(log) else []
record = os.path.join(os.environ["FIX_LEASES"], pool or "-")
with open(log, "a") as f:
    f.write(json.dumps({"action": action, "repo": args["--repo"], "output": args["--output"],
                        "worker": os.environ.get("MULTIPLI_SQL_WORKER_METADATA"),
                        "repository": os.environ.get("MULTIPLI_SQL_REPOSITORY_METADATA"),
                        "mode": oct(os.stat(args["--repo"]).st_mode & 0o777) if os.path.isdir(args["--repo"]) else None,
                        "tracked": os.path.isfile(os.path.join(args["--repo"], ".process", "project.json")),
                        "held": os.path.exists(record) and os.path.getsize(record) > 0}) + "\\n")
fail = os.environ.get("FIX_FAIL")
settings = os.path.join(args["--repo"], "shared", "test", "Shared.Tests")
names = ("appsettings.local.json", "appsettings.privacy.local.json")
if action == "provision":
    if fail == "provision":
        print("fixture provision failed: " + os.environ["FIX_REFUSAL"])
        sys.exit(1)
    if any(os.path.lexists(os.path.join(settings, name)) for name in names):  # like matrix_fixture.py:41-42
        print("fixture provision failed: fresh clone already contains private repository settings")
        sys.exit(1)
    os.makedirs(settings, exist_ok=True)  # and like matrix_fixture.py:53-57, drop never removes them
    for name in names:
        with open(os.path.join(settings, name), "x") as f:
            f.write("{}")
    os.mkdir(args["--output"], 0o700)
    if fail != "empty":
        count = sum(1 for call in calls if call["action"] == "provision") + 1
        fd = os.open(args["--output"] + "/environment.json", os.O_WRONLY | os.O_CREAT, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump({name: "SECRET-VALUE-%d" % count for name in json.loads(os.environ["FIX_NAMES"])}, f)
    print("fixture provision complete")
else:
    if fail == "drop":
        print("fixture cleanup failed; remaining: suite/media/manifest.json")
        sys.exit(1)
    if fail == "dropclean":  # the adapter's failed drop left nothing behind
        shutil.rmtree(args["--output"])
        print("fixture cleanup failed; remaining: suite/media/manifest.json")
        sys.exit(1)
    if fail == "droplink":  # the adapter's failed drop left a link to another folder where <output> was
        shutil.rmtree(args["--output"])
        os.symlink(os.environ["FIX_LINK"], args["--output"])
        print("fixture cleanup failed; remaining: suite/media/manifest.json")
        sys.exit(1)
    print("fixture drop complete")
"""
FIXTURE = {"rows": ["envrow"], "projectScript": "project/fake_fixture.py"}
ENV_ROW = ("import json, os\n"
           "names = json.loads(os.environ['FIX_NAMES'])\n"
           "open(os.path.join(os.environ['FAKE_DIR'], 'seen.json'), 'w').write(json.dumps({n: os.environ.get(n) for n in names}))\n")


class FixtureCase(TreeCase):
    """A tree whose project.json declares a matrixFixture with the fake adapter."""
    project = dict(PROJECT, matrixFixture=FIXTURE)
    files = {"worker.json": "file", "repository.json": "file"}  # the metadata files the deploy would have written

    def start(self, args, env=None, program=None, patch=None):
        return super().start(args, env, program, dict(FREE, files=self.files) if patch is None else patch)

    def setUp(self):
        super().setUp()
        with open(os.path.join(self.tmp, ".process", "project", "fake_fixture.py"), "w") as f:
            f.write(FAKE_ADAPTER)
        shutil.copy2(os.path.join(SCRIPTS, "qa-matrix.py"), os.path.join(self.tmp, ".process", "scripts", "qa-matrix.py"))
        self.log = os.path.join(self.tmp, "fixture-calls")
        with open(os.path.join(self.tmp, ".git", "info", "exclude"), "a") as f:  # what the runs themselves make here
            f.write("/fixture-calls\n/leases/\n/project-leases/\n/temporary/\n/settings/\n/home/\n/home-leases/\n")
        git(self.tmp, "add", "-A")
        git(self.tmp, "commit", "-q", "-m", "checkout")  # the command copies the checkout's HEAD commit

    def fixture_env(self, **extra):
        return self.env(**dict(dict(FIX_LOG=self.log, FIX_LEASES=self.lease_dir, FIX_NAMES=json.dumps(list(ROUND)),
                                    FIX_REFUSAL=REFUSAL), **extra))

    def calls(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log) as f:
            return [json.loads(line) for line in f]


class FixtureTests(FixtureCase):
    def test_a_matrix_round_refuses_to_provision_after_the_recorded_head_moves(self):
        recorded = subprocess.check_output(["git", "-C", self.tmp, "rev-parse", "HEAD"], text=True).strip()
        git(self.tmp, "commit", "-q", "--allow-empty", "-m", "next checkout")
        code, _, err = self.command(["train"] + PRINT_ENV, env=self.fixture_env(PROCESS_MATRIX_HEAD=recorded))
        self.assertEqual((33, []), (code, self.calls()))
        self.assertIn("recorded matrix commit", " ".join(err))
        fixture = runpy.run_path(os.path.join(ROOT, ".process", "project", "test_environment.py"))
        make_clone = fixture["make_clone"]
        with tempfile.TemporaryDirectory(dir=self.tmp) as folder, unittest.mock.patch.dict(
                make_clone.__globals__, git_step=unittest.mock.Mock(side_effect=[recorded, "", "", "different"])):
            with self.assertRaisesRegex(fixture["Stop"], "fixture clone does not match"):
                make_clone(folder, {"PROCESS_MATRIX_HEAD": recorded})
        git_step = unittest.mock.Mock(return_value=recorded)
        with tempfile.TemporaryDirectory(dir=self.tmp) as folder, unittest.mock.patch.dict(make_clone.__globals__, git_step=git_step):
            make_clone(folder, {})
            verify = ["-C", os.path.join(folder, "clone"), "rev-parse", "--verify", "HEAD^{commit}"]
            self.assertNotIn(unittest.mock.call(verify, {}), git_step.call_args_list)

    """Criterion 2: the command provisions the round fixture for its child with the project's own adapter."""

    def test_criterion_2_the_child_gets_the_three_round_variables_from_the_adapter(self):
        for number, mode in enumerate(("train", "daily-merge"), 1):  # the adapter numbers its provisions, one per run
            with self.subTest(mode=mode):
                code, out, err = self.command([mode] + PRINT_ENV, env=self.fixture_env())
                self.assertEqual((0, []), (code, err))
                child = json.loads(out.split("test-environment: end\n", 1)[1])
                self.assertEqual({name: "SECRET-VALUE-%d" % number for name in ROUND},
                                 {name: child.get(name) for name in ROUND})

    def test_criterion_2_the_adapter_is_run_as_its_cli_with_the_scratch_copy_and_the_run_folder_and_the_metadata_paths(self):
        run = self.run_folder("pool-1")
        self.command(["train"] + PRINT_ENV, env=self.fixture_env())
        self.assertEqual([("provision", run + "/clone", run + "/fixture", run + "/worker.json", run + "/repository.json"),
                          ("drop", run + "/clone", run + "/fixture", run + "/worker.json", run + "/repository.json")],
                         [(c["action"], c["repo"], c["output"], c["worker"], c["repository"]) for c in self.calls()])

    def test_criterion_2_the_block_names_the_round_variables_and_never_prints_their_values(self):
        for mode in ("train", "daily-merge"):
            with self.subTest(mode=mode):
                code, out, err = self.command([mode] + PRINT_ENV, env=self.fixture_env())
                lines = out.splitlines()
                self.assertEqual(self.block(mode, "pool-1", 1000, self.run_folder("pool-1"))[:-1]
                                 + ["%s=<set>" % name for name in ROUND + ("MULTIPLI_FIXTURE_RUN_DIRECTORY",)]
                                 + ["test-environment: end"], lines[:14])
                self.assertNotIn("SECRET-VALUE", "\n".join(lines[:14] + err))

    def test_the_child_gets_the_run_folder_of_its_fixture(self):
        code, out, err = self.command(["train"] + PRINT_ENV, env=self.fixture_env())
        child = json.loads(out.split("test-environment: end\n", 1)[1])
        self.assertEqual((0, self.run_folder("pool-1")), (code, child.get("MULTIPLI_FIXTURE_RUN_DIRECTORY")))

    def test_the_block_and_child_use_the_configured_fixture_directory_variable(self):
        self.write_project(dict(self.project, matrixFixture=dict(FIXTURE, runDirectoryVariable="EXAMPLE_FIXTURE")))
        code, out, err = self.command(["train"] + PRINT_ENV, env=self.fixture_env())
        block, child = out.split("test-environment: end\n", 1)
        self.assertEqual((0, True, self.run_folder("pool-1")),
                         (code, "EXAMPLE_FIXTURE=<set>" in block.splitlines(), json.loads(child).get("EXAMPLE_FIXTURE")))
# G5: L1123 -> L1124-L1126 ../test_environment.py:L665,L671-L672
    def test_the_block_lists_the_round_names_sorted_whatever_order_the_adapter_wrote_them(self):
        """Mutation-red (F5 M23): the block's round names don't follow the adapter's file order."""
        code, out, err = self.command(["train"] + PRINT_ENV, env=self.fixture_env(FIX_NAMES=json.dumps(ROUND[::-1])))
        self.assertEqual((0, ["%s=<set>" % name for name in sorted(ROUND) + ["MULTIPLI_FIXTURE_RUN_DIRECTORY"]]),
                         (code, out.splitlines()[9:13]))

    def test_criterion_2_the_fixture_is_dropped_after_the_command_and_before_the_lease_is_released(self):
        code, out, err = self.command(["train", sys.executable, "-I", "-c", "pass"], env=self.fixture_env())
        self.assertEqual((0, ["provision", "drop"], [True, True]),
                         (code, [c["action"] for c in self.calls()], [c["held"] for c in self.calls()]))
        self.assertNothingLeft()

    def test_criterion_2_the_fixture_is_dropped_after_a_command_that_fails(self):
        code, out, err = self.command(["train", sys.executable, "-I", "-c", "raise SystemExit(3)"],
                                      env=self.fixture_env())
        self.assertEqual((CODES["failed"], ["provision", "drop"]), (code, [c["action"] for c in self.calls()]))
        self.assertNothingLeft()

    def test_criterion_2_a_refused_provisioning_is_31_naming_the_refusal_with_nothing_left_and_no_command(self):
        marker = os.path.join(self.tmp, "ran")
        code, out, err = self.command(["train", sys.executable, "-I", "-c", "open(%r, 'w')" % marker],
                                      env=self.fixture_env(FIX_FAIL="provision"))
        self.assertEqual((CODES["fixture"], "", ["test-environment: fixture provisioning failed: " + REFUSAL]),
                         (code, out, err))
        self.assertEqual(["provision", "drop"], [c["action"] for c in self.calls()])  # a refusal can leave a part
        self.assertFalse(os.path.exists(marker))
        self.assertNothingLeft()

    def test_criterion_2_an_adapter_that_made_no_environment_is_31_and_is_dropped(self):
        code, out, err = self.command(["train"] + PRINT_ENV, env=self.fixture_env(FIX_FAIL="empty"))
        self.assertEqual((CODES["fixture"], ""), (code, out))
        self.assertEqual(1, len(err))
        self.assertRegex(err[0], r"^test-environment: fixture provisioning failed: ")
        self.assertEqual(["provision", "drop"], [c["action"] for c in self.calls()])
        self.assertNothingLeft()

    def test_criterion_4_a_failed_cleanup_is_32_naming_it_and_the_kept_records_and_still_releases_the_lease(self):
        run = self.run_folder("pool-1")
        code, out, err = self.command(["train"] + PRINT_ENV, env=self.fixture_env(FIX_FAIL="drop"))
        self.assertEqual((CODES["cleanup"], ["test-environment: fixture cleanup failed: remaining: "
                                             "suite/media/manifest.json; recovery records kept at " + run + "/fixture"]),
                         (code, err))
        self.assertIn("test-environment: end", out)
        self.assertEqual([], self.records())

    def test_criterion_4_a_failed_cleanup_keeps_only_the_private_fixture_folder_of_the_run(self):
        run = self.run_folder("pool-1")
        self.command(["train"] + PRINT_ENV, env=self.fixture_env(FIX_FAIL="drop"))
        self.assertEqual(["fixture"], os.listdir(run))
        self.assertEqual(0o700, stat.S_IMODE(os.lstat(run + "/fixture").st_mode))
        self.assertTrue(os.path.isfile(run + "/fixture/environment.json"))

    def test_criterion_4_a_failed_cleanup_that_left_no_fixture_folder_names_no_kept_records_and_removes_the_run(self):
        code, out, err = self.command(["train"] + PRINT_ENV, env=self.fixture_env(FIX_FAIL="dropclean"))
        self.assertEqual((CODES["cleanup"], ["test-environment: fixture cleanup failed: remaining: suite/media/manifest.json"]),
                         (code, err))
        self.assertNothingLeft()
# G5: L1181 -> L1182-L1187 ../test_environment.py:L739-L741,L766-L770
    def test_a_failed_cleanup_that_left_a_link_for_its_fixture_folder_keeps_no_records(self):
        """Mutation-red (F5 M28): a link at <run>/fixture is no recovery record, so it is never kept or named."""
        target = os.path.join(self.temporary, "elsewhere")
        os.makedirs(target)
        code, out, err = self.command(["train"] + PRINT_ENV, env=self.fixture_env(FIX_FAIL="droplink", FIX_LINK=target))
        self.assertEqual((CODES["cleanup"], ["test-environment: fixture cleanup failed: remaining: suite/media/manifest.json"]),
                         (code, err))
        self.assertNothingLeft()
# G5: L1190 -> L1191-L1197 ../test_environment.py:L757-L760,L766-L770
    def test_a_failed_cleanup_after_a_failed_command_tells_the_commands_failure_first(self):
        """Mutation-red (F5 M34): the cleanup's Stop replaces the command's, so the command's cause is told first."""
        run = self.run_folder("pool-1")
        code, out, err = self.command(["train", sys.executable, "-I", "-c", "raise SystemExit(3)"],
                                      env=self.fixture_env(FIX_FAIL="drop"))
        self.assertEqual((CODES["cleanup"], ["test-environment: the command exited with code 3",
                                             "test-environment: fixture cleanup failed: remaining: "
                                             "suite/media/manifest.json; recovery records kept at " + run + "/fixture"]),
                         (code, err))

    def test_criterion_4_the_next_run_of_the_pool_replaces_the_records_a_failed_cleanup_kept(self):
        self.command(["train"] + PRINT_ENV, env=self.fixture_env(FIX_FAIL="drop"))
        code, out, err = self.command(["train"] + PRINT_ENV, env=self.fixture_env())
        self.assertEqual((0, []), (code, err))
        self.assertNothingLeft()

    def test_criterion_3_a_missing_worker_metadata_file_is_31_naming_it_with_no_adapter_call(self):
        self.files = {"repository.json": "file"}
        marker = os.path.join(self.tmp, "ran")
        code, out, err = self.command(["train", sys.executable, "-I", "-c", "open(%r, 'w')" % marker], env=self.fixture_env())
        self.assertEqual((CODES["fixture"], "", ["test-environment: fixture provisioning failed: the SQL worker metadata "
                                                 "file for pool-1 is missing (the pool's SQL containers are not deployed)"]),
                         (code, out, err))
        self.assertEqual([], self.calls())
        self.assertFalse(os.path.exists(marker))
        self.assertNothingLeft()

    def test_criterion_3_a_missing_repository_metadata_file_is_31_naming_it_with_no_adapter_call(self):
        self.files = {"worker.json": "file"}
        code, out, err = self.command(["train"] + PRINT_ENV, env=self.fixture_env())
        self.assertEqual((CODES["fixture"], "", ["test-environment: fixture provisioning failed: the SQL repository "
                                                 "metadata file for pool-1 is missing (the pool's SQL containers are not "
                                                 "deployed)"]), (code, out, err))
        self.assertEqual([], self.calls())
        self.assertNothingLeft()

    def test_criterion_3_a_metadata_path_that_is_a_folder_counts_as_missing(self):
        self.files = {"worker.json": "dir", "repository.json": "file"}
        code, out, err = self.command(["train"] + PRINT_ENV, env=self.fixture_env())
        self.assertEqual((CODES["fixture"], [], 1), (code, self.calls(), len(err)))
        self.assertIn("the SQL worker metadata file for pool-1 is missing", err[0])

    def test_criterion_3_an_adapter_refusal_that_names_only_private_recovery_records_drops_that_phrase(self):
        env = self.fixture_env(FIX_FAIL="provision", FIX_REFUSAL="ValueError; inspect private recovery records")
        code, out, err = self.command(["train"] + PRINT_ENV, env=env)
        self.assertEqual((CODES["fixture"], ["test-environment: fixture provisioning failed: ValueError"]), (code, err))
        self.assertNothingLeft()

    def test_criterion_2_no_adapter_is_run_when_the_project_declares_none(self):
        self.write_project(PROJECT)
        code, out, err = self.command(["train"] + PRINT_ENV, env=self.fixture_env())
        self.assertEqual((0, [], []), (code, err, self.calls()))
        self.assertEqual(10 + 1, len(out.splitlines()))


class ScratchCopyTests(FixtureCase):
    """The adapter runs in a throwaway clone of the checkout's HEAD inside the run folder; the checkout is never written."""
    SETTINGS = ("shared/test/Shared.Tests/appsettings.local.json", "shared/test/Shared.Tests/appsettings.privacy.local.json")

    def status(self):
        return subprocess.run(["git", "-C", self.tmp, "status", "--porcelain", "--untracked-files=all"], check=True,
                              stdout=subprocess.PIPE, text=True,
                              env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")}).stdout

    def test_two_runs_in_a_row_both_succeed_and_leave_the_checkout_as_it_was(self):
        before, run = self.status(), self.run_folder("pool-1")
        for number in (1, 2):
            with self.subTest(run=number):
                code, out, err = self.command(["train"] + PRINT_ENV, env=self.fixture_env())
                self.assertEqual((0, []), (code, err))
                self.assertEqual(before, self.status())
                self.assertEqual([False, False], [os.path.lexists(os.path.join(self.tmp, name)) for name in self.SETTINGS])
                self.assertNothingLeft()
        self.assertEqual([run + "/clone"] * 4, [c["repo"] for c in self.calls()])
        self.assertNotIn(self.tmp, [c["repo"] for c in self.calls()])

    def test_the_adapter_sees_a_private_checked_out_copy_of_the_checkouts_head(self):
        self.command(["train"] + PRINT_ENV, env=self.fixture_env())
        self.assertEqual([("0o700", True)] * 2, [(c["mode"], c["tracked"]) for c in self.calls()])

    def test_the_clone_is_removed_after_a_failed_command_and_after_a_signal(self):
        code, out, err = self.command(["train", sys.executable, "-I", "-c", "raise SystemExit(3)"], env=self.fixture_env())
        self.assertEqual(CODES["failed"], code)
        self.assertNothingLeft()
        process, pid, env, release = self.hold(env=self.fixture_env())
        process.send_signal(signal.SIGTERM)
        code, out, err = self.finish(process)
        self.assertEqual((CODES["signal"], ["test-environment: interrupted by SIGTERM"]), (code, err))
        self.assertEqual(["provision", "drop", "provision", "drop"], [c["action"] for c in self.calls()])
        self.assertNothingLeft()

    def test_a_failed_cleanup_keeps_only_the_fixture_folder_and_not_the_clone(self):
        self.command(["train"] + PRINT_ENV, env=self.fixture_env(FIX_FAIL="drop"))
        self.assertEqual(["fixture"], os.listdir(self.run_folder("pool-1")))

    def test_a_scratch_copy_that_cannot_be_made_is_33_naming_git_s_cause_with_nothing_on_stdout(self):
        git(self.tmp, "update-ref", "-d", "HEAD")  # the checkout has no commit to copy
        marker = os.path.join(self.tmp, "ran")
        code, out, err = self.command(["train", sys.executable, "-I", "-c", "open(%r, 'w')" % marker],
                                      env=self.fixture_env())
        self.assertEqual((CODES["scratch"], "", 1), (code, out, len(err)))
        self.assertRegex(err[0], r"^test-environment: the scratch copy can't be made: \S")
        self.assertEqual([], self.calls())
        self.assertFalse(os.path.exists(marker))
        self.assertNothingLeft()


class MatrixThroughTheCommandTests(FixtureCase):
    """The train and daily-merge matrix route: the real qa-matrix.py is the command's child."""

    def setUp(self):
        super().setUp()
        spec = importlib.util.spec_from_file_location("matrix_tests", os.path.join(
            ROOT, ".process", "scripts", "tests", "run_qa_matrix.py"))
        self.kit = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.kit)
        scripts = os.path.join(self.tmp, ".process", "scripts")
        for name in ("heavy-lock.py", "launch-rules.py", "director_settings.py", "train_project.py", "ready-check.py",
                     "hot-files.py", "task_cap.py"):  # qa-matrix.py runs launch-rules.py, which loads the rest
            shutil.copy2(os.path.join(SCRIPTS, name), os.path.join(scripts, name))
        settings = os.path.join(self.tmp, ".process", "project.json")
        with open(settings) as stream:
            found = json.load(stream)
        found.setdefault("director", {}).setdefault("settings", {})["memoryFloorGiB"] = 0  # the full-matrix memory floor
        write_json(settings, found)
        self.fake = os.path.join(self.tmp, "fake")
        self.bin = os.path.join(self.fake, "bin")
        os.makedirs(self.bin)
        self.kit.executable(os.path.join(self.bin, "git"), self.kit.FAKE_GIT)
        self.kit.executable(os.path.join(self.bin, "gh"), self.kit.FAKE_GH)
        self.kit.executable(os.path.join(self.bin, "envrow"), ENV_ROW)
        head = os.path.join(self.fake, "head", ".process")
        os.makedirs(os.path.join(head, "project"))
        os.makedirs(os.path.join(head, "scripts"))
        self.kit.executable(os.path.join(head, "scripts", "heavy-lock"), self.kit.FAKE_LOCK)
        shutil.copy2(os.path.join(self.tmp, ".process", "project", "fake_fixture.py"), os.path.join(head, "project"))
        project = dict(self.kit.MINIMAL, matrix=[{"id": "envrow", "command": ["envrow"]}], matrixFixture=FIXTURE)
        base = os.path.join(self.fake, "base", ".process")  # the PR base's tree, whose project.json qa-matrix reads
        os.makedirs(base)
        for tree in (head, base):
            with open(os.path.join(tree, "project.json"), "w") as f:
                json.dump(project, f)
        for name, text in (("GH_VIEW", json.dumps({"headRefOid": self.kit.SHA, "baseRefOid": self.kit.BASE})),
                           ("GH_CHECKS", "")):
            with open(os.path.join(self.fake, name), "w") as f:
                f.write(text)

    def test_criterion_2_qa_matrix_run_by_the_command_gives_its_fixture_row_the_three_round_variables(self):
        path = os.pathsep.join([self.bin, os.path.dirname(sys.executable), "/usr/bin", "/bin"])
        qa_matrix = os.path.join(self.tmp, ".process", "scripts", "qa-matrix.py")
        run = self.run_folder("pool-1")
        # the fake git and gh are only qa-matrix's: the command itself runs with the real PATH (sql-lease needs real git)
        code, out, err = self.command(["train", "--task", "r7", "/usr/bin/env", "PATH=" + path, sys.executable, "-I",
                                       "-B", qa_matrix, "12"], env=self.fixture_env(FAKE_DIR=self.fake))
        self.assertEqual((0, []), (code, err), out)
        with open(os.path.join(self.fake, "seen.json")) as f:
            self.assertEqual(set(ROUND), {name for name, value in json.load(f).items() if value})
        calls = self.calls()
        # the command's own provision, then qa-matrix's, which reads the metadata paths the command set; each is dropped
        self.assertEqual([("provision", run + "/clone"), ("provision", None), ("drop", None), ("drop", run + "/clone")],
                         [(c["action"], c["repo"] if c["repo"] == run + "/clone" else None) for c in calls])
        self.assertEqual([run + "/worker.json"] * 4, [c["worker"] for c in calls])
        self.assertEqual([run + "/repository.json"] * 4, [c["repository"] for c in calls])
        self.assertNothingLeft()


def load_lease_tests():
    """The module of run_sql_lease.py: the one fake docker (FAKE_DOCKER), its server settings and its container states."""
    spec = importlib.util.spec_from_file_location("run_sql_lease", os.path.join(SCRIPTS, "tests", "run_sql_lease.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


LEASE_TESTS = load_lease_tests()
SERVED = dict(PROJECT, sqlPools=dict(PROJECT["sqlPools"], kinds=["worker", "repository"], server=LEASE_TESTS.SERVER))
NAMES = ("x-pool-1-worker", "x-pool-1-repository")
# Prints, once the command has started, the docker calls so far and each metadata file's text and mode, as one JSON line.
REPORT = [sys.executable, "-I", "-c", (
    "import json, os, stat\n"
    "calls = [json.loads(line)['args'] for line in open(os.environ['FAKE_DOCKER_CALLS'])]\n"
    "meta = {}\n"
    "for kind in ('WORKER', 'REPOSITORY'):\n"
    "    path = os.environ['MULTIPLI_SQL_%s_METADATA' % kind]\n"
    "    meta[kind] = [open(path).read(), stat.S_IMODE(os.stat(path).st_mode)]\n"
    "print(json.dumps({'calls': calls, 'meta': meta}))\n")]
QUIET = [sys.executable, "-I", "-c", "pass"]


class DeployCase(TreeCase):
    """A tree whose sqlPools names a server, with the one fake docker first on PATH (#2311)."""
    project = SERVED

    def setUp(self):
        super().setUp()
        self.bin = os.path.join(self.tmp, "docker-bin")
        os.mkdir(self.bin)
        with open(os.path.join(self.bin, "docker"), "w") as f:
            f.write("#!%s -I\n%s" % (sys.executable, LEASE_TESTS.FAKE_DOCKER))
        os.chmod(os.path.join(self.bin, "docker"), 0o755)
        self.state, self.calls, self.seen = (os.path.join(self.tmp, name) for name in ("state", "calls", "seen"))

    def docker_env(self, **extra):
        return self.env(PATH=self.bin + os.pathsep + os.environ.get("PATH", ""), FAKE_DOCKER_STATE=self.state,
                        FAKE_DOCKER_CALLS=self.calls, FAKE_DOCKER_SEEN=self.seen, **extra)

    def given(self, containers):
        write_json(self.state, containers)

    def deployed(self, command=QUIET, **extra):
        """(exit code, stdout, stderr lines) of a train run of `command`, with the fake docker."""
        return self.command(["train", "--task", "t1"] + command, self.docker_env(**extra))

    def containers(self):
        if not os.path.exists(self.state):
            return {}
        with open(self.state) as f:
            return json.load(f)

    def verbs(self):
        if not os.path.exists(self.calls):
            return []
        with open(self.calls) as f:
            return [json.loads(line)["args"][0] for line in f]

    def calls_of(self, verb, name):
        """How many fake docker calls of `verb` named `name` (or, for a removal by ID, an ID that holds the name)."""
        if not os.path.exists(self.calls):
            return 0
        with open(self.calls) as f:
            return sum(1 for line in f if json.loads(line)["args"][0] == verb
                       and any(name in arg for arg in json.loads(line)["args"]))

    def password_calls(self):
        """The fake docker calls whose environment held MSSQL_SA_PASSWORD, as {verb: how many}."""
        found = {}
        if os.path.exists(self.calls):
            with open(self.calls) as f:
                for line in f:
                    call = json.loads(line)
                    if call["password"]:
                        found[call["args"][0]] = found.get(call["args"][0], 0) + 1
        return found

    def pool_state(self, kind, running=True, stale=False):
        """The container as docker shows it; `stale` is a SQL server left by a killed run that never answers (the fake
        docker's probe fails for it until the container is made again)."""
        return dict(LEASE_TESTS.server_state("pool-1", kind, running=running), id="id-x-pool-1-" + kind,
                    **({"stale": True} if stale else {}))

    def passwords(self):
        if not os.path.exists(self.seen):
            return []
        with open(self.seen) as f:
            return [line.strip() for line in f]


class DeployTests(DeployCase):
    """Criteria 1, 2 and 6: the command deploys the pool's two containers and reuses them."""

    def test_criterion_1_absent_containers_are_created_for_the_leased_pool_and_ready_follows_both_probes(self):
        code, out, err = self.deployed(REPORT)
        made = self.containers()
        self.assertEqual((0, [], sorted(NAMES)), (code, err, sorted(made)))
        for kind in ("worker", "repository"):
            self.assertEqual({"x.sql-pool": "pool-1", "x.fixture": kind}, made["x-pool-1-" + kind]["labels"])
        head, report = out.split("test-environment: end\n", 1)
        self.assertTrue(head.startswith("test-environment: train ready\n"))
        probed = [call[1] for call in json.loads(report)["calls"] if call[0] == "exec"]
        self.assertEqual(sorted(NAMES), sorted(probed))  # both answered before the command, and so "ready", began

    def test_criterion_1_both_metadata_files_hold_container_port_and_memory_with_mode_0600_and_no_password(self):
        code, out, err = self.deployed(REPORT)
        made = self.containers()
        self.assertEqual((0, []), (code, err))
        meta = json.loads(out.split("test-environment: end\n", 1)[1])["meta"]
        for kind, name in (("WORKER", NAMES[0]), ("REPOSITORY", NAMES[1])):
            port = int(made[name]["ports"]["1433/tcp"][0]["HostPort"])
            self.assertEqual([{"container": name, "port": port, "memory_bytes": 8589934592}, 0o600],
                             [json.loads(meta[kind][0]), meta[kind][1]])
        self.assertEqual(2, len(self.passwords()))
        for password in self.passwords():
            self.assertNotIn(password, out + "".join(err) + meta["WORKER"][0] + meta["REPOSITORY"][0])

    def test_criterion_1_the_metadata_paths_hold_no_symlink_even_when_the_temporary_folder_is_a_link(self):
        link = os.path.join(self.tmp, "linked-temporary")
        os.symlink(self.temporary, link)  # as /var and /tmp are on macOS; the fixture refuses a path with a link in it
        code, out, err = self.command(["train", "--task", "t1"] + PRINT_ENV, self.docker_env(TMPDIR=link))
        child = json.loads(out.split("test-environment: end\n", 1)[1])
        paths = [child["MULTIPLI_SQL_WORKER_METADATA"], child["MULTIPLI_SQL_REPOSITORY_METADATA"]]
        self.assertEqual((0, paths), (code, [os.path.realpath(path) for path in paths]))

    def test_criterion_1_the_callers_sa_password_reaches_no_docker_call_but_the_two_runs_that_create(self):
        code, out, err = self.deployed(MSSQL_SA_PASSWORD="callers-own")
        self.assertEqual((0, [], {"run": 2}), (code, err, self.password_calls()))
        self.assertEqual(2, len(self.passwords()))
        for password in self.passwords():
            self.assertNotEqual("callers-own", password)  # each run was given a fresh one of its own

    def test_criterion_2_a_second_run_reuses_the_running_containers_and_prints_the_same_block(self):
        first = self.deployed()
        self.assertEqual(sorted(NAMES), sorted(self.containers()))
        before = len(self.verbs())
        second = self.deployed()
        self.assertEqual(first, second)
        self.assertEqual([], [verb for verb in self.verbs()[before:] if verb in ("run", "start", "rm")])

    def test_criterion_6_two_concurrent_runs_each_get_their_own_pool_and_deploy_its_containers(self):
        env = self.docker_env()
        process, pid, held, release = self.hold(("train", "--task", "a"), env)
        code, out, err = self.command(["train", "--task", "b"] + QUIET, env)
        self.assertEqual((0, [], "pool-1", True), (code, err, held["MULTIPLI_SQL_POOL"], "MULTIPLI_SQL_POOL=pool-2" in out))
        made = self.containers()
        self.assertEqual(["x-pool-1-repository", "x-pool-1-worker", "x-pool-2-repository", "x-pool-2-worker"], sorted(made))
        for name, state in made.items():
            self.assertEqual(name[2:8], state["labels"]["x.sql-pool"])  # x-<pool>-<kind>: each is labeled with its own pool


class ReviewTests(TreeCase):
    """#2489 criteria 1 and 3: the review mode runs on the reserved pool, codex, and leases no task pool."""

    def reviewed(self, env=None):
        """(exit code, the child's environment or None, stderr lines) of a review run of PRINT_ENV."""
        code, out, err = self.command(["review"] + PRINT_ENV, env)
        child = json.loads(out.split("test-environment: end\n", 1)[1]) if "test-environment: end\n" in out else None
        return code, child, err

    def test_a_review_runs_on_the_reserved_pool_with_its_fixed_block(self):
        code, out, err = self.command(["review"] + PRINT_ENV, env=self.env(**STALE))
        self.assertEqual((0, []), (code, err))
        expected = self.block("review", "codex", 10500, self.run_folder("codex"))
        lines = out.splitlines()
        self.assertEqual((expected, 11), (lines[:10], len(lines)))
        child = json.loads(lines[10])
        self.assertEqual("codex", child.get(VARIABLE))
        self.assertEqual(dict(line.split("=", 1) for line in expected[1:-1]), {name: child.get(name) for name in SET})
        self.assertEqual([], [name for name in REMOVED if name in child])

    def test_a_review_leases_no_task_pool(self):
        for number in range(1, 6):
            self.sql_lease_hold("task-%d" % number)
        code, child, err = self.reviewed()
        self.assertEqual((0, [], "codex"), (code, err, child and child.get(VARIABLE)))
        self.assertNotIn(child[VARIABLE], POOLS)
        self.assertEqual([], [found for found in self.records() if "review" in found[2]])
        for folder in (self.lease_dir, self.project_leases, self.common):
            self.assertFalse(os.path.exists(os.path.join(folder, "codex")))

    def test_a_review_ignores_reviewer_pool_settings(self):
        without = dict(PROJECT, sqlPools={key: value for key, value in PROJECT["sqlPools"].items() if key != "reviewerPool"})
        for name, project, settings in (("no reviewerPool", without, {"leaseDir": self.lease_dir}),
                                        ("settings reviewerPool", PROJECT,
                                         {"leaseDir": self.lease_dir, "reviewerPool": "pool-5"})):
            with self.subTest(name=name):
                self.write_project(project)
                write_json(os.path.join(self.settings_dir, "sql-lease.json"), settings)
                code, child, err = self.reviewed()
                self.assertEqual((0, [], "codex"), (code, err, child and child.get(VARIABLE)))

    def test_a_review_exports_nothing(self):
        code, out, err = self.finish(self.start(["review"] + PRINT_ENV, patch=dict(FREE, exported=list(SET))))
        self.assertEqual((0, ["[]"]), (code, err))
        self.assertTrue(out.startswith("test-environment: review ready\n"))

    def test_train_and_daily_merge_ignore_a_missing_reserved_key(self):
        self.write_project(dict(PROJECT, sqlPools={key: value for key, value in PROJECT["sqlPools"].items()
                                                   if key != "reserved"}))
        for mode in ("train", "daily-merge"):
            with self.subTest(mode=mode):
                code, out, err = self.command([mode] + PRINT_ENV)
                self.assertEqual((0, [], self.block(mode, "pool-1", 1000, self.run_folder("pool-1"))),
                                 (code, err, out.splitlines()[:10]))


# The synthetic project with the real containerPattern, so the codex pair has the names of .process/project.json.
REVIEW_SERVED = dict(SERVED, sqlPools=dict(SERVED["sqlPools"], containerPattern="multipli-<pool>-sql-<kind>"))
# Like REPORT, for a run that may make no docker call at all: the calls so far ([] when there were none) and each
# metadata file's text and mode, as one JSON line.
REVIEW_REPORT = [sys.executable, "-I", "-c", (
    "import json, os, stat\n"
    "path = os.environ['FAKE_DOCKER_CALLS']\n"
    "calls = [json.loads(line)['args'] for line in open(path)] if os.path.exists(path) else []\n"
    "meta = {}\n"
    "for kind in ('WORKER', 'REPOSITORY'):\n"
    "    path = os.environ['MULTIPLI_SQL_%s_METADATA' % kind]\n"
    "    meta[kind] = [open(path).read(), stat.S_IMODE(os.stat(path).st_mode)]\n"
    "print(json.dumps({'calls': calls, 'meta': meta}))\n")]


def load_fixture():
    """The module of shared/tools/sql_fixture.py, loaded by path: its CODEX_SERVERS and validate_server."""
    spec = importlib.util.spec_from_file_location("sql_fixture", FIXTURE_MODULE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ReviewDeployTests(DeployCase):
    """#2489 criteria 1 and 2: a review uses the fixed codex pair, deploys nothing, and a missing reserved key starts
    nothing."""
    project = REVIEW_SERVED

    def reviewed_metadata(self):
        """(the docker calls, {kind: [metadata text, mode]}) of a review of REVIEW_REPORT with the fake docker."""
        code, out, err = self.command(["review"] + REVIEW_REPORT, self.docker_env())
        self.assertEqual((0, []), (code, err))
        report = json.loads(out.split("test-environment: end\n", 1)[1])
        return report["calls"], report["meta"]

    def test_a_review_writes_the_codex_pairs_metadata_and_calls_no_docker(self):
        calls, meta = self.reviewed_metadata()
        self.assertEqual(([], []), (calls, self.verbs()))
        servers = load_fixture().CODEX_SERVERS
        for kind in ("worker", "repository"):
            with self.subTest(kind=kind):
                self.assertEqual([servers[kind], 0o600], [json.loads(meta[kind.upper()][0]), meta[kind.upper()][1]])

    def test_a_reviews_metadata_pass_the_sql_fixtures_validator_for_the_codex_pool(self):
        calls, meta = self.reviewed_metadata()
        fixture = load_fixture()
        fixture.select_pool("codex")  # as MULTIPLI_SQL_POOL=codex, the review's pool, selects it
        for kind in ("worker", "repository"):
            with self.subTest(kind=kind):
                self.assertEqual(fixture.CODEX_SERVERS[kind],
                                 fixture.validate_server(json.loads(meta[kind.upper()][0]), kind))

    def refused_review(self, project, key):
        """A review of a command that would make a marker file, under `project`, ends with 40 and the one line naming
        `key`, nothing on stdout, no docker call, no command, no run folder and no lease folder."""
        self.write_project(project)
        marker = os.path.join(self.tmp, "ran")
        code, out, err = self.command(["review", sys.executable, "-I", "-c", "open(%r, 'w')" % marker],
                                      self.docker_env())
        self.assertEqual((CODES["reserved"], "", ["test-environment: review needs %s in project.json; it is missing" % key]),
                         (code, out, err))
        self.assertEqual([], self.verbs())
        self.assertFalse(os.path.exists(marker))
        self.assertFalse(os.path.exists(os.path.join(self.temporary, "test-environment-%d" % os.getuid())))
        for folder in (self.lease_dir, self.project_leases, self.common):
            self.assertFalse(os.path.exists(folder), folder)

    def test_a_review_without_sqlpools_reserved_is_refused_naming_it(self):
        self.refused_review(dict(REVIEW_SERVED, sqlPools={key: value for key, value in REVIEW_SERVED["sqlPools"].items()
                                                          if key != "reserved"}), "sqlPools.reserved")

    def test_a_review_without_the_codex_entry_is_refused_naming_it(self):
        self.refused_review(dict(REVIEW_SERVED, sqlPools=dict(REVIEW_SERVED["sqlPools"], reserved={"other": "x"})),
                            "sqlPools.reserved.codex")

    def test_a_review_without_sqlpools_is_refused_naming_the_reserved_key(self):
        self.refused_review({key: value for key, value in REVIEW_SERVED.items() if key != "sqlPools"}, "sqlPools.reserved")


class FailureCodeTests(DeployCase):
    """Criteria 3 and 7: each cause that stops the deploy has its own code and one stderr line, and prints no stdout."""

    def test_criterion_3_docker_unavailable_is_34_naming_the_pool_containers_and_the_cause(self):
        self.assertEqual((CODES["docker"], "", ["test-environment: docker is unavailable for x-pool-1-worker and "
                                                  "x-pool-1-repository: docker is not running, so pool pool-1's servers "
                                                  "can't be made ready"]), self.deployed(FAKE_DOCKER_DOWN="1"))

    def test_criterion_3_a_container_that_cannot_be_created_is_35_naming_it(self):
        self.assertEqual((CODES["container"], "", ["test-environment: docker could not create x-pool-1-worker (exit 1)"]),
                         self.deployed(FAKE_DOCKER_RUN_FAILS="1"))

    def test_criterion_3_a_stopped_container_that_cannot_be_started_or_recreated_is_35_naming_it(self):
        self.given({name: self.pool_state(kind, running=False) for name, kind in zip(NAMES, ("worker", "repository"))})
        self.assertEqual((CODES["container"], "", ["test-environment: docker could not create x-pool-1-worker (exit 1)"]),
                         self.deployed(FAKE_DOCKER_START_FAILS="1", FAKE_DOCKER_RUN_FAILS="1"))

    def test_criterion_3_a_same_name_container_that_is_not_the_pools_is_37_naming_it_and_is_left_alone(self):
        given = {NAMES[0]: LEASE_TESTS.server_state("pool-1", "worker", labels={"x.sql-pool": "other"})}
        self.given(given)
        code, out, err = self.deployed()
        self.assertEqual((CODES["not the pool's"], "", ["test-environment: x-pool-1-worker exists but isn't pool pool-1's "
                                                       "worker server (its labels or port binding differ); it is left as "
                                                       "it is"]), (code, out, err))
        self.assertEqual((given, []), (self.containers(), [v for v in self.verbs() if v in ("run", "start", "rm")]))

    def test_criterion_7_a_container_that_never_answers_is_36_naming_it_and_the_timeout_with_nothing_on_stdout(self):
        self.assertEqual((CODES["not ready"], "", ["test-environment: x-pool-1-worker did not answer SQL within 1 s"]),
                         self.deployed(FAKE_DOCKER_NEVER_READY="1"))


class CleanupTests(DeployCase):
    """Criterion 4: a failed run releases the lease and leaves no container it made; a pool container it never changed
    stays; one that answered stays."""

    def assertReleased(self):
        self.assertNothingLeft()

    def test_criterion_4_a_failed_deploy_leaves_no_lease_record_no_run_folder_and_no_unanswered_container(self):
        code = self.deployed(FAKE_DOCKER_NEVER_READY="1")[0]
        self.assertEqual((CODES["not ready"], {}), (code, self.containers()))
        self.assertReleased()

    def test_criterion_4_a_foreign_sibling_ends_the_run_and_removes_the_container_it_created_but_not_the_foreign_one(self):
        given = {NAMES[1]: LEASE_TESTS.server_state("pool-1", "repository", labels={"x.sql-pool": "other"})}
        self.given(given)
        code = self.deployed()[0]
        self.assertEqual((CODES["not the pool's"], given), (code, self.containers()))
        self.assertReleased()

    def test_criterion_4_a_foreign_worker_ends_with_37_and_leaves_a_healthy_existing_repository_in_place(self):
        given = {NAMES[0]: LEASE_TESTS.server_state("pool-1", "worker", labels={"x.sql-pool": "other"}),
                 NAMES[1]: self.pool_state("repository")}
        self.given(given)
        code = self.deployed()[0]
        self.assertEqual((CODES["not the pool's"], given, []),
                         (code, self.containers(), [v for v in self.verbs() if v in ("run", "start", "rm")]))
        self.assertReleased()

    def test_criterion_4_a_docker_run_that_fails_after_creating_the_container_is_35_and_the_container_is_removed(self):
        code, out, err = self.deployed(FAKE_DOCKER_RUN_FAILS="leaves")
        self.assertEqual((CODES["container"], "", ["test-environment: docker could not create x-pool-1-worker (exit 1)"],
                          {}), (code, out, err, self.containers()))
        self.assertReleased()

    def test_criterion_4_a_signal_during_the_deploy_ends_with_17_and_leaves_no_container_and_no_lease(self):
        process = self.start(["train", "--task", "t1"] + QUIET, env=self.docker_env(),
                             patch={"kind": "ready", "signal": "SIGTERM"})
        self.assertEqual((CODES["signal"], "", ["test-environment: interrupted by SIGTERM"], {}),
                         self.finish(process) + (self.containers(),))
        self.assertReleased()
# G5: L1568-L1569 -> L1570-L1574 ../test_environment.py:L612-L613,L619-L623,L776-L784
    def test_a_signal_just_before_the_deploy_is_armed_ends_the_run_with_17_before_any_docker_call(self):
        """Mutation-red (F5 M09): the checkpoint right after arming sees a signal that came just before, so no docker
        call runs."""
        process = self.start(["train", "--task", "t1"] + QUIET, env=self.docker_env(),
                             patch={"kind": "arm", "signal": "SIGTERM"})
        self.assertEqual((CODES["signal"], "", ["test-environment: interrupted by SIGTERM"], []),
                         self.finish(process) + (self.verbs(),))
        self.assertReleased()

    def test_criterion_4_a_container_that_answered_stays_and_the_one_that_never_does_is_removed(self):
        code, out, err = self.deployed(FAKE_DOCKER_NEVER_READY=NAMES[1])
        self.assertEqual((CODES["not ready"], "", ["test-environment: x-pool-1-repository did not answer SQL within 1 s"],
                          [NAMES[0]]), (code, out, err, sorted(self.containers())))
        self.assertReleased()

    def test_criterion_4_a_recreated_container_that_still_never_answers_is_36_and_removed_and_the_unwaited_one_stays(self):
        self.given({name: self.pool_state(kind) for name, kind in zip(NAMES, ("worker", "repository"))})
        code, out, err = self.deployed(FAKE_DOCKER_NEVER_READY=NAMES[0])
        self.assertEqual((CODES["not ready"], "", ["test-environment: x-pool-1-worker did not answer SQL within 1 s"],
                          [NAMES[1]], [1, 2], [0, 0]),
                         (code, out, err, sorted(self.containers()),
                          [self.calls_of("run", NAMES[0]), self.calls_of("rm", NAMES[0])],
                          [self.calls_of("run", NAMES[1]), self.calls_of("rm", NAMES[1])]))
        self.assertReleased()

    def test_criterion_4_a_signal_during_the_cleanup_of_a_failed_deploy_leaves_no_container_and_ends_with_17(self):
        for what, extra in (("create fails", {"FAKE_DOCKER_RUN_FAILS": "leaves"}),
                            ("never ready", {"FAKE_DOCKER_NEVER_READY": "1"})):
            for signal_name in ("SIGTERM", "SIGINT"):
                with self.subTest(what=what, signal=signal_name):
                    if os.path.exists(self.state):
                        os.unlink(self.state)
                    for leftover in (self.state + ".killed", self.calls):
                        if os.path.exists(leftover):
                            os.unlink(leftover)
                    code, out, err = self.deployed(FAKE_DOCKER_KILL_ON_RM=signal_name, **extra)
                    self.assertEqual((CODES["signal"], "", ["test-environment: interrupted by %s" % signal_name], {}),
                                     (code, out, err, self.containers()))
                    for name in NAMES:  # the cleanup ran to its end, once: no rm was cut short and then repeated
                        self.assertLessEqual(self.calls_of("rm", name), 1, name)
                    self.assertReleased()

    def test_criterion_4_the_callers_sa_password_reaches_no_docker_call_but_run_after_a_failed_deploy(self):
        code = self.deployed(MSSQL_SA_PASSWORD="callers-own", FAKE_DOCKER_NEVER_READY="1")[0]
        self.assertEqual((CODES["not ready"], {"run": 2}), (code, self.password_calls()))
        self.assertReleased()

    def test_criterion_4_a_successful_run_keeps_the_pools_containers_and_releases_the_lease(self):
        code = self.deployed()[0]
        self.assertEqual((0, sorted(NAMES)), (code, sorted(self.containers())))
        self.assertReleased()


class RowAdmissionTests(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("test_environment_unit", os.path.join(PROJECT_DIR, "test_environment.py"))
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)

    def test_unavailable_system_git_blocks_the_row_before_it_starts(self):
        with unittest.mock.patch.object(shutil, "which", return_value=None) as lookup, \
                unittest.mock.patch.object(self.module, "run_command") as run, \
                self.assertRaisesRegex(self.module.Stop, "system git is unavailable"):
            self.module.run_verified_fixture(["row"], {}, [], "run", "recorded", os.path.join(SCRIPTS, "row-runner"))
        lookup.assert_called_once_with("git", path=os.defpath)
        run.assert_not_called()

    def test_the_two_row_entry_points_consult_the_timing_provider(self):
        with tempfile.TemporaryFile() as slot:
            expected = (slot.fileno(),)
            provider = {"slot_descriptors": lambda: expected}
            for command in ([os.path.join(SCRIPTS, "row-runner"), "on-fixture", "--", "row"],
                            [os.path.join(SCRIPTS, "row-timing"), "run"]):
                with self.subTest(command=command), unittest.mock.patch.object(self.module.runpy, "run_path",
                                                                              return_value=provider) as load:
                    self.assertEqual(expected, self.module.row_slot_descriptors(command))
                    load.assert_called_once_with(os.path.join(SCRIPTS, "row-timing.py"))

    def test_other_commands_do_not_load_the_timing_provider(self):
        for command in ([sys.executable, "--version"], [os.path.join(SCRIPTS, "row-runner"), "run"]):
            with self.subTest(command=command), unittest.mock.patch.object(self.module.runpy, "run_path") as load:
                self.assertEqual((), self.module.row_slot_descriptors(command))
                load.assert_not_called()

    def test_the_lease_runner_keeps_the_rows_heavy_slot_alongside_its_sql_lease(self):
        with tempfile.TemporaryFile() as slot, tempfile.TemporaryFile() as lease:
            probe = [sys.executable, "-c", "import os,sys; [os.fstat(int(fd)) for fd in sys.argv[1:]]",
                     str(lease.fileno()), str(slot.fileno())]
            with unittest.mock.patch.object(self.module, "row_slot_descriptors", return_value=(slot.fileno(),)):
                self.assertEqual(0, self.module.run_command(probe, dict(os.environ), [lease]))


class MetadataTests(unittest.TestCase):
    """Criterion 3: write_metadata ends the run with its own code when a container is no longer the pool's (37) or a file
    can't be written (38, a code of its own: 28's causes are the run folder's), with no file written for the first and
    the old file kept for the second."""

    def setUp(self):
        spec = importlib.util.spec_from_file_location("test_environment_unit", os.path.join(PROJECT_DIR, "test_environment.py"))
        self.command = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.command)
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.worker, self.repository = (os.path.join(self.tmp, name) for name in ("worker.json", "repository.json"))
        self.found = [("MULTIPLI_SQL_WORKER_METADATA", self.worker), ("MULTIPLI_SQL_REPOSITORY_METADATA", self.repository)]

    def written(self, shown):
        """(the code and message of the Stop write_metadata raises, else None) with an inspect that shows each container
        as `shown` says."""
        self.command.sql_lease.inspected = lambda name, environ: shown(name)
        try:
            self.command.write_metadata(SERVED["sqlPools"], "pool-1", {}, self.found)
        except self.command.Stop as stop:
            return stop.code, stop.message
        return None

    def test_criterion_3_a_container_that_is_no_longer_the_pools_is_37_and_writes_no_file(self):
        foreign = LEASE_TESTS.server_state("pool-1", "worker", labels={"x.sql-pool": "other"})
        for what, shown in (("gone", lambda name: None), ("foreign", lambda name: foreign)):
            with self.subTest(what=what):
                self.assertEqual((CODES["not the pool's"], "x-pool-1-worker is no longer pool pool-1's worker server"),
                                 self.written(shown))
                self.assertEqual([], os.listdir(self.tmp))

    def test_criterion_3_a_metadata_file_that_cannot_be_written_is_38_and_the_old_file_is_kept(self):
        with open(self.worker, "w") as f:
            f.write("old")
        code, message = self.written(lambda name: LEASE_TESTS.server_state("pool-1", name.split("-")[-1])) or (None, "")
        with open(self.worker) as f:
            self.assertEqual((CODES["metadata"], True, "old"), (code, message.startswith(self.worker + " can't be written"),
                                                             f.read()))
        self.assertNotEqual(CODES["run folder"], CODES["metadata"])


class DeployWindowTests(unittest.TestCase):
    """Criterion 4: a signal whose handler raises after the deploy failed and before the cleanup defers further signals
    (modelled by `defer` raising the signal's Stop first) still gets the cleanup, and ends the run with 17."""

    def setUp(self):
        spec = importlib.util.spec_from_file_location("test_environment_window", os.path.join(PROJECT_DIR, "test_environment.py"))
        self.command = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.command)

    def ended(self, raised_by_defer):
        """(the code of the Stop deploy raises, the containers handed to the cleanup, how many times it ran) for a
        deploy that made the worker, then failed to make the repository."""
        owed, command = [], self.command

        def ensure_pool(pools, pool, environ, changed, answered, recreate):
            changed.append("x-pool-1-worker")
            raise command.sql_lease.ContainerFailed("docker could not create x-pool-1-repository", "x-pool-1-repository")

        def defer():
            if raised_by_defer:
                raise command.Stop(command.EXIT["signal"], "interrupted by SIGTERM")

        command.sql_lease.ensure_pool = ensure_pool
        command.sql_lease.remove_unanswered = lambda pools, pool, environ, names: owed.append(list(names)) or []
        try:
            command.deploy(SERVED["sqlPools"], "pool-1", {}, defer, lambda: None)
        except command.Stop as stop:
            return stop.code, owed
        return None, owed

    def test_criterion_4_a_signal_raised_before_the_deferral_still_runs_the_cleanup_once_and_ends_with_17(self):
        self.assertEqual((CODES["signal"], [["x-pool-1-worker"]]), self.ended(True))

    def test_criterion_4_a_signal_raised_before_the_deferral_and_a_container_the_cleanup_leaves_end_with_39(self):
        self.command.sql_lease.remove_unanswered = lambda pools, pool, environ, names: ["x-pool-1-worker"]
        self.assertEqual((CODES["cleanup left"], True), self.stopped_by(True))

    def stopped_by(self, raised_by_defer):
        """(the code of the Stop deploy raises, whether its message names the worker and the signal's cause)."""
        command = self.command

        def ensure_pool(pools, pool, environ, changed, answered, recreate):
            changed.append("x-pool-1-worker")
            raise command.sql_lease.ContainerFailed("docker could not create x-pool-1-repository", "x-pool-1-repository")

        def defer():
            if raised_by_defer:
                raise command.Stop(command.EXIT["signal"], "interrupted by SIGTERM")

        command.sql_lease.ensure_pool = ensure_pool
        try:
            command.deploy(SERVED["sqlPools"], "pool-1", {}, defer, lambda: None)
        except command.Stop as stop:
            return stop.code, stop.message.startswith("x-pool-1-worker left behind") and "interrupted by SIGTERM" in stop.message
        return None, False

    def test_criterion_4_a_failure_with_no_such_signal_runs_the_cleanup_once_and_ends_with_its_own_code(self):
        self.assertEqual((CODES["container"], [["x-pool-1-worker"]]), self.ended(False))


class LeftoverTests(DeployCase):
    """Criterion 8: a container an earlier run left is reused or replaced by the stated rule."""

    def test_criterion_8_a_stopped_pool_container_is_started_and_reused_not_recreated(self):
        self.given({name: self.pool_state(kind, running=False) for name, kind in zip(NAMES, ("worker", "repository"))})
        code = self.deployed()[0]
        self.assertEqual((0, 2, 0, 0), (code, self.verbs().count("start"), self.verbs().count("run"),
                                        self.verbs().count("rm")))
        self.assertEqual([True, True], [self.containers()[name]["running"] for name in NAMES])

    def test_criterion_8_a_stopped_pool_container_that_cannot_start_is_removed_and_created_again_once(self):
        self.given({name: self.pool_state(kind, running=False) for name, kind in zip(NAMES, ("worker", "repository"))})
        code = self.deployed(FAKE_DOCKER_START_FAILS="1")[0]
        self.assertEqual((0, [1, 1], [1, 1]), (code, [self.calls_of("rm", name) for name in NAMES],
                                              [self.calls_of("run", name) for name in NAMES]))
        self.assertEqual([True, True], [self.containers()[name]["running"] for name in NAMES])

    def test_criterion_8_a_running_container_a_killed_run_left_that_never_answers_is_removed_created_again_once_and_ready(self):
        self.given({NAMES[0]: self.pool_state("worker", stale=True), NAMES[1]: self.pool_state("repository")})
        code, out, err = self.deployed()
        self.assertEqual((0, [], [1, 1], [0, 0]), (code, err, [self.calls_of("rm", NAMES[0]), self.calls_of("run", NAMES[0])],
                                                   [self.calls_of("rm", NAMES[1]), self.calls_of("run", NAMES[1])]))
        self.assertTrue(out.startswith("test-environment: train ready\n"))
        self.assertEqual([False, True], ["stale" in self.containers()[NAMES[0]], NAMES[1] in self.containers()])

    def test_criterion_8_a_stopped_container_that_starts_but_never_answers_is_removed_and_created_again_once(self):
        self.given({NAMES[0]: self.pool_state("worker", running=False, stale=True),
                    NAMES[1]: self.pool_state("repository")})
        code, out, err = self.deployed()
        self.assertEqual((0, [], [1, 1, 1]), (code, err, [self.calls_of("start", NAMES[0]), self.calls_of("rm", NAMES[0]),
                                                          self.calls_of("run", NAMES[0])]))

    def test_criterion_4_a_recreate_of_a_stale_container_that_docker_makes_and_then_fails_leaves_no_orphan(self):
        self.given({NAMES[0]: self.pool_state("worker", stale=True), NAMES[1]: self.pool_state("repository")})
        code = self.deployed(FAKE_DOCKER_RUN_FAILS="leaves")[0]
        self.assertEqual((CODES["container"], [NAMES[1]]), (code, sorted(self.containers())))

    def test_criterion_3_a_daemon_that_goes_down_while_a_reused_container_is_awaited_is_34_and_replaces_nothing(self):
        self.given({name: self.pool_state(kind) for name, kind in zip(NAMES, ("worker", "repository"))})
        code, out, err = self.deployed(FAKE_DOCKER_DIES_AT="exec:1")
        self.assertEqual((CODES["docker"], "", 1, []), (code, out, len(err), [v for v in self.verbs() if v in ("run", "rm")]))
        self.assertTrue(err[0].startswith("test-environment: docker is unavailable for x-pool-1-worker and "), err)

    def test_criterion_3_a_daemon_that_goes_down_before_the_metadata_is_read_is_34_not_37(self):
        code, out, err = self.deployed(FAKE_DOCKER_DIES_AT="inspect:3")
        self.assertEqual((CODES["docker"], ""), (code, out))
        self.assertTrue(err[0].startswith("test-environment: docker is unavailable for x-pool-1-worker"), err)
        self.assertNothingLeft()

    def test_criterion_3_a_daemon_that_goes_down_at_a_start_a_run_or_the_rm_before_a_replacement_replaces_nothing(self):
        stopped = {name: self.pool_state(kind, running=False) for name, kind in zip(NAMES, ("worker", "repository"))}
        stale = {NAMES[0]: self.pool_state("worker", stale=True), NAMES[1]: self.pool_state("repository")}
        # 34 when the run had changed no container, 39 (the cleanup can't verify the one it asked docker to make or
        # start) when it had
        for what, given, dies, code_name in (("start", stopped, "start:1", "cleanup left"), ("rm", stale, "rm:1", "docker"),
                                             ("run", {}, "run:1", "cleanup left")):
            with self.subTest(what=what):
                for leftover in (self.state, self.state + ".dead", self.state + ".counts", self.calls):
                    if os.path.exists(leftover):
                        os.unlink(leftover)
                self.given(given)
                code, out, err = self.deployed(FAKE_DOCKER_DIES_AT=dies)
                self.assertEqual((CODES[code_name], ""), (code, out))
                self.assertTrue(err[0].startswith("test-environment: " + (
                    "docker is unavailable for x-pool-1-worker and " if code_name == "docker" else "x-pool-1-worker")), err)
                # only the call that died: no replacement against the dead daemon
                self.assertEqual({"start": (0, 0), "rm": (1, 0), "run": (0, 1)}[what],
                                 (self.verbs().count("rm"), self.verbs().count("run")))
                self.assertNothingLeft()

    def rm_targets(self):
        """What each fake docker `rm` was asked to remove."""
        if not os.path.exists(self.calls):
            return []
        with open(self.calls) as f:
            return [json.loads(line)["args"][-1] for line in f if json.loads(line)["args"][0] == "rm"]

    def test_criterion_3_a_foreign_container_that_takes_the_name_during_the_wait_is_37_and_left_alone(self):
        self.given({NAMES[0]: self.pool_state("worker", stale=True), NAMES[1]: self.pool_state("repository")})
        code, out, err = self.deployed(FAKE_DOCKER_SWAP_ON_EXEC="1")
        self.assertEqual((CODES["not the pool's"], "", [], "foreign-id"),
                         (code, out, self.rm_targets(), self.containers()[NAMES[0]]["id"]))
        self.assertTrue(err[0].startswith("test-environment: " + NAMES[0] + " exists but isn't pool pool-1's"), err)

    def test_criterion_4_the_pool_container_is_removed_by_the_id_inspect_returned_so_a_foreign_one_taking_the_name_stays(self):
        self.given({NAMES[0]: self.pool_state("worker", stale=True), NAMES[1]: self.pool_state("repository")})
        code, out, err = self.deployed(FAKE_DOCKER_SWAP_ON_RM="1")
        made = self.containers()
        self.assertEqual((["id-x-pool-1-worker"], "foreign-id", 1), (self.rm_targets()[:1], made[NAMES[0]]["id"],
                                                                  self.verbs().count("rm")))
        self.assertEqual((CODES["cleanup left"], ""), (code, out))  # the name is the foreign one's: reported, not removed
        self.assertTrue(err[0].startswith("test-environment: " + NAMES[0]), err)

    def test_criterion_4_a_removal_that_fails_while_docker_answers_is_39_naming_each_container_left_and_the_cause(self):
        code, out, err = self.deployed(FAKE_DOCKER_NEVER_READY="1", FAKE_DOCKER_RM_FAILS="1")
        self.assertEqual((CODES["cleanup left"], "", 1, sorted(NAMES)), (code, out, len(err), sorted(self.containers())))
        for word in (NAMES[0], NAMES[1], "did not answer SQL within 1 s"):
            self.assertIn(word, err[0])
        self.assertNothingLeft()

    def test_criterion_4_containers_a_cleanup_cannot_verify_because_docker_stopped_answering_are_reported_as_39(self):
        code, out, err = self.deployed(FAKE_DOCKER_RUN_FAILS="leaves", FAKE_DOCKER_DIES_AT="rm:1")
        self.assertEqual((CODES["cleanup left"], "", [NAMES[0]]), (code, out, sorted(self.containers())))
        self.assertTrue(err[0].startswith("test-environment: " + NAMES[0]), err)
        self.assertNothingLeft()

    def test_criterion_4_a_signal_during_a_cleanup_that_leaves_a_container_ends_with_39_and_one_that_finishes_with_17(self):
        code, out, err = self.deployed(FAKE_DOCKER_NEVER_READY="1", FAKE_DOCKER_RM_FAILS="1", FAKE_DOCKER_KILL_ON_RM="SIGTERM")
        self.assertEqual((CODES["cleanup left"], ""), (code, out))  # a container left outranks the signal
        self.assertNothingLeft()

    def test_criterion_4_a_signal_during_the_metadata_inspection_cancels_a_hung_inspection_with_17(self):
        started = time.monotonic()
        code, out, err = self.deployed(FAKE_DOCKER_KILL_ON_INSPECT="3:SIGTERM:15")
        self.assertEqual((CODES["signal"], "", ["test-environment: interrupted by SIGTERM"], True),
                         (code, out, err, time.monotonic() - started < 12))
        self.assertNothingLeft()

    def test_criterion_4_a_signal_during_a_metadata_inspection_that_then_fails_ends_with_17_not_the_failure(self):
        code, out, err = self.deployed(FAKE_DOCKER_KILL_ON_INSPECT="3:SIGTERM:0.5", FAKE_DOCKER_INSPECT_FAILS_AFTER_KILL="1")
        self.assertEqual((CODES["signal"], "", ["test-environment: interrupted by SIGTERM"]), (code, out, err))
        self.assertNothingLeft()

    def test_criterion_4_a_signal_already_pending_when_the_metadata_inspection_would_fail_ends_with_17(self):
        process = self.start(["train", "--task", "t1"] + QUIET, env=self.docker_env(FAKE_DOCKER_DIES_AT="inspect:3"),
                             patch={"kind": "folder", "signal": "SIGTERM"})
        self.assertEqual((CODES["signal"], "", ["test-environment: interrupted by SIGTERM"]), self.finish(process))
        self.assertNothingLeft()

    def test_criterion_3_a_start_and_a_run_that_fail_while_docker_answers_are_35_after_one_replacement(self):
        self.given({name: self.pool_state(kind, running=False) for name, kind in zip(NAMES, ("worker", "repository"))})
        code, out, err = self.deployed(FAKE_DOCKER_START_FAILS="1", FAKE_DOCKER_RUN_FAILS="1")
        self.assertEqual((CODES["container"], "", [1, 1]), (code, out, [self.calls_of("rm", NAMES[0]), self.calls_of("run", NAMES[0])]))

    def test_criterion_8_a_container_this_run_created_again_after_a_failed_start_that_never_answers_is_not_created_a_third_time(self):
        self.given({name: self.pool_state(kind, running=False) for name, kind in zip(NAMES, ("worker", "repository"))})
        code = self.deployed(FAKE_DOCKER_START_FAILS="1", FAKE_DOCKER_NEVER_READY=NAMES[0])[0]
        self.assertEqual((CODES["not ready"], 1), (code, self.calls_of("run", NAMES[0])))

    def test_criterion_8_a_container_this_run_created_that_never_answers_is_not_created_again(self):
        code = self.deployed(FAKE_DOCKER_NEVER_READY=NAMES[0])[0]
        self.assertEqual((CODES["not ready"], [1, 1], {}), (code, [self.calls_of("run", NAMES[0]), self.calls_of("rm", NAMES[0])],
                                                           self.containers()))

    def test_criterion_8_a_container_a_failed_run_left_unanswered_is_removed_so_the_next_run_creates_it_fresh(self):
        self.assertEqual((CODES["not ready"], {}), (self.deployed(FAKE_DOCKER_NEVER_READY="1")[0], self.containers()))
        code, out, err = self.deployed()
        self.assertEqual((0, [], [1, 1]), (code, err, [self.calls_of("run", name) - 1 for name in NAMES]))
        self.assertEqual(sorted(NAMES), sorted(self.containers()))


class DocContainerTests(unittest.TestCase):
    """Criteria 3 and 8: the doc and the docstring say what the command now does."""
    DOC = InventoryAndSkillTests.DOC
    SCRIPT = os.path.join(PROJECT_DIR, "test_environment.py")

    def test_criterion_8_the_doc_states_the_container_rule_once_and_no_longer_says_it_calls_no_docker(self):
        with open(self.DOC) as f:
            text = f.read()
        self.assertNotIn("calls no docker itself", text)
        self.assertEqual(1, text.count("\n## SQL containers\n"))
        section = text.split("\n## SQL containers\n", 1)[1].split("\n## ", 1)[0]
        for words in ("started and reused", "removed and created again once", "fails its readiness wait is removed because this run created, recreated or started it",
                      "never touched", "kept between runs"):
            with self.subTest(words=words):
                self.assertIn(words, " ".join(section.split()))

    def test_criterion_3_the_docstring_names_codes_34_to_39(self):
        with open(self.SCRIPT) as f:
            text = f.read()
        for code in range(34, 40):
            with self.subTest(code=code):
                self.assertRegex(text, r"(?m)^  %d [a-z]" % code)


class SkillDockerTests(unittest.TestCase):
    """Criterion 5: a skill's reader runs no docker."""
    STATEMENT = "deploys the pool's SQL Server containers itself, so you run no docker"

    def test_criterion_5_both_skills_say_the_command_deploys_the_containers_and_have_no_docker_step(self):
        for path in InventoryAndSkillTests.SKILLS:
            with self.subTest(path=path), open(path) as f:
                text = f.read()
                self.assertIn(self.STATEMENT, text)
                self.assertNotRegex(text.replace(self.STATEMENT, ""), r"(?i)docker")


if __name__ == "__main__":
    unittest.main()
