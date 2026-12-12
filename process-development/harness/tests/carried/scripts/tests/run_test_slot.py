"""Tests for ../test-slot and ../test_slot.py, the kit's test entry point: at most `slots` test suites run on the machine
at once and none while the load is above the ceiling; a waiting caller says so; a slot is freed by its runner ending,
however it ends. Every test runs the real wrappers as subprocesses. The lock folder, a fake load average and the
deterministic stop points are given by test-only variables in the subprocess environment (TEST_SLOT_DIR,
TEST_SLOT_LOAD and TEST_SLOT_PAUSE), never on a command line. Each test uses its own temporary lock folder, and every
process a test starts is killed when it ends.

Usage: python3 -I -B run_test_slot.py
"""
import ctypes
import functools
import importlib.util
import json
import os
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

here = os.path.dirname(os.path.abspath(__file__))
sys.dont_write_bytecode = True
SCRIPTS = os.path.realpath(os.path.join(here, ".."))
ROOT = os.path.dirname(os.path.dirname(SCRIPTS))
TEST_SLOT = os.path.join(SCRIPTS, "test-slot")
LIMIT = 25  # seconds any single wait in these tests may take
WAITING = "test-slot: waiting: 3 of 3 test suites running"
# Writes <name>.pid and <name>.started into <base>, then runs until <name>.release exists.
HOLDER = (
    "import os, sys, time\n"
    "if sys.argv[1:2] == ['--project-entry']: del sys.argv[1]  # the kit wrapper marks its project entry\n"
    "name, base = sys.argv[1], sys.argv[2]\n"
    "with open(os.path.join(base, name + '.pid'), 'w') as f:\n"
    "    f.write(str(os.getpid()))\n"
    "with open(os.path.join(base, name + '.started'), 'w') as f:\n"
    "    f.write(str(time.time()))\n"
    "while not os.path.exists(os.path.join(base, name + '.release')):\n"
    "    time.sleep(0.05)\n")
# Like HOLDER, but first starts two `sleep 300` children: one in its process group, one in a session of its own.
SPAWNER = (
    "import os, subprocess, sys, time\n"
    "if sys.argv[1:2] == ['--project-entry']: del sys.argv[1]  # the kit wrapper marks its project entry\n"
    "name, base = sys.argv[1], sys.argv[2]\n"
    "inside = subprocess.Popen(['sleep', '300'])\n"
    "outside = subprocess.Popen(['sleep', '300'], start_new_session=True)\n"
    "with open(os.path.join(base, name + '.kids'), 'w') as f:\n"
    "    f.write('%d %d' % (inside.pid, outside.pid))\n"
    "sys.argv = [sys.argv[0], name, base]\n"
    "exec(open(os.path.join(base, 'holder.py')).read())\n")
# Like HOLDER, but once <name>.go exists runs test-slot (argv[3]) as a nested command with TEST_SLOT_HELD set to the
# slot named in <base>/forge.name when that file exists (else the one test-slot passed down), then writes <name>.result.
NESTED = (
    "import os, subprocess, sys, time\n"
    "if sys.argv[1:2] == ['--project-entry']: del sys.argv[1]  # the kit wrapper marks its project entry\n"
    "name, base, entry = sys.argv[1], sys.argv[2], sys.argv[3]\n"
    "with open(os.path.join(base, name + '.pid'), 'w') as f:\n"
    "    f.write(str(os.getpid()))\n"
    "with open(os.path.join(base, name + '.started'), 'w') as f:\n"
    "    f.write(str(time.time()))\n"
    "while not os.path.exists(os.path.join(base, name + '.go')):\n"
    "    time.sleep(0.05)\n"
    "env = dict(os.environ)\n"
    "forged = os.path.join(base, 'forge.name')\n"
    "if os.path.exists(forged):\n"
    "    with open(forged) as f:\n"
    "        env['TEST_SLOT_HELD'] = f.read()\n"
    "marker = os.path.join(base, name + '.nested')\n"
    "nested = subprocess.Popen([entry, 'python3', '-I', '-B', '-c', 'open(%r, \"w\").close()' % marker], env=env)\n"
    "try:\n"
    "    nested.wait(timeout=8)\n"
    "    result = 'ran'\n"
    "except subprocess.TimeoutExpired:\n"
    "    result = 'waiting'\n"
    "    nested.kill()\n"
    "with open(os.path.join(base, name + '.result'), 'w') as f:\n"
    "    f.write(result)\n")
# Records its start and end times in <log> (one appended line each) and runs for a second.
TIMED = (
    "import os, sys, time\n"
    "log = sys.argv[1]\n"
    "def note(word):\n"
    "    descriptor = os.open(log, os.O_WRONLY | os.O_APPEND | os.O_CREAT)\n"
    "    os.write(descriptor, ('%s %f\\n' % (word, time.time())).encode())\n"
    "    os.close(descriptor)\n"
    "note('start')\n"
    "time.sleep(1)\n"
    "note('end')\n")


def read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return ""


@functools.lru_cache(maxsize=None)
def native():
    """heavy-lock's kernel process inspection (ps is refused inside the agents' sandbox, so no test uses it)."""
    spec = importlib.util.spec_from_file_location("heavy_lock_for_tests", os.path.join(SCRIPTS, "heavy-lock.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.native_process_info


def alive(pid):
    """Whether the process exists and isn't a zombie."""
    try:
        return not native()(pid)[2]
    except (ProcessLookupError, FileNotFoundError):  # gone: macOS ESRCH, Linux a vanished /proc entry
        return False
    except OSError:
        return True


def is_stopped(pid):
    """Whether the process is stopped (SIGSTOP): its BSD status is SSTOP (4) on macOS, its state T on Linux."""
    if sys.platform.startswith("linux"):
        with open("/proc/%d/stat" % pid, "rb") as f:
            return f.read().rpartition(b") ")[2].split()[0] == b"T"
    data = ctypes.create_string_buffer(136)
    size = ctypes.CDLL("/usr/lib/libproc.dylib").proc_pidinfo(pid, 3, 0, data, len(data))
    return size == len(data) and struct.unpack_from("I", data.raw, 4)[0] == 4


def children(pid):
    """The processes whose parent is `pid`."""
    found = []
    if sys.platform.startswith("linux"):
        for name in os.listdir("/proc"):
            if name.isdigit():
                try:
                    with open("/proc/%s/stat" % name, "rb") as f:
                        if int(f.read().rpartition(b") ")[2].split()[1]) == pid:
                            found.append(int(name))
                except (OSError, ValueError):
                    pass
        return found
    buffer = (ctypes.c_int * 1024)()
    size = ctypes.CDLL("/usr/lib/libproc.dylib").proc_listpids(6, pid, buffer, ctypes.sizeof(buffer))  # PROC_PPID_ONLY
    return [buffer[index] for index in range(max(size, 0) // 4) if buffer[index] > 0]


class Arena:
    """One lock folder, one folder of markers and every process started in them."""

    def __init__(self, parent, kit=None):
        self.base = os.path.join(parent, "markers")
        self.locks = os.path.join(parent, "locks")
        self.work = os.path.join(parent, "work")
        for folder in (self.base, self.work, os.path.join(parent, "home")):
            os.makedirs(folder)
        self.home = os.path.join(parent, "home")
        self.kit = kit or SCRIPTS
        self.procs = []
        self.files = {}
        for name, text in (("holder.py", HOLDER), ("spawner.py", SPAWNER), ("nested.py", NESTED), ("timed.py", TIMED)):
            self.files[name] = os.path.join(self.base, name)
            with open(self.files[name], "w", encoding="utf-8") as f:
                f.write(text)

    def env(self, **extra):
        path = os.pathsep.join([os.path.dirname(sys.executable), "/usr/bin", "/bin"])
        env = {"PATH": path, "HOME": self.home, "TEST_SLOT_DIR": self.locks, "TEST_SLOT_LOAD": "0"}
        env.update(extra)
        return env

    def spawn(self, name, argv, cwd=None, **extra):
        """Starts `argv` (its stderr in <name>.err) and returns the process."""
        err = open(os.path.join(self.base, name + ".err"), "w")
        process = subprocess.Popen(argv, cwd=cwd or self.work, env=self.env(**extra), stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=err)
        err.close()
        self.procs.append(process)
        return process

    def suite(self, name, script="holder.py", cwd=None, entry=None, **extra):
        """A test suite through test-slot (or the wrapper `entry`), running one of the scripts."""
        if entry is None:
            argv = [os.path.join(self.kit, "test-slot"), "python3", "-I", "-B", self.files[script], name, self.base]
        else:
            argv = [entry, name, self.base]
        return self.spawn(name, argv, cwd=cwd, **extra)

    def err(self, name):
        return read(os.path.join(self.base, name + ".err"))

    def started(self, name):
        return os.path.exists(os.path.join(self.base, name + ".started"))

    def pid(self, name):
        return int(read(os.path.join(self.base, name + ".pid")))

    def release(self, name):
        with open(os.path.join(self.base, name + ".release"), "w"):
            pass

    def until(self, check, what, limit=LIMIT):
        end = time.time() + limit
        while time.time() < end:
            if check():
                return
            time.sleep(0.05)
        raise AssertionError("timed out waiting for %s" % what)

    def running(self, *names, **options):
        """Starts each named suite and waits until it runs; returns the processes."""
        found = []
        for name in names:
            found.append(self.suite(name, **options))
            self.until(lambda name=name: self.started(name), "%s to start" % name)
        return found

    def holds_for(self, name, seconds):
        """Whether `name` never started in `seconds`."""
        end = time.time() + seconds
        while time.time() < end:
            if self.started(name):
                return False
            time.sleep(0.1)
        return True

    def slot_of(self, name):
        pid = self.pid(name)
        for entry in sorted(os.listdir(self.locks)):
            if entry.endswith(".runner"):
                try:
                    if json.loads(read(os.path.join(self.locks, entry)))["pid"] == pid:
                        return entry[:-len(".runner")]
                except (ValueError, KeyError):
                    pass
        raise AssertionError("no runner record names %s" % name)

    def close(self):
        for entry in os.listdir(self.base):
            if entry.endswith(".kids"):
                for pid in read(os.path.join(self.base, entry)).split():
                    kill(int(pid))
            elif entry.endswith(".pid"):
                kill(int(read(os.path.join(self.base, entry)) or 0))
        for process in self.procs:
            if process.poll() is None:
                process.kill()
            process.wait()


def kill(pid):
    if pid > 1:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


def suite_entries():
    with open(os.path.join(ROOT, ".process", "project.json"), encoding="utf-8") as source:
        runs = json.load(source)["heavyRuns"]
    wrapper, module = runs["wrapper"], runs["admissionModule"]
    kit = os.path.join(".process", "scripts")
    return (("kit wrapper", os.path.join(kit, os.path.basename(wrapper)), os.path.join(kit, module)),
            ("project wrapper", wrapper, os.path.join(os.path.dirname(wrapper), module)))


class SlotCase(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.count = 0

    def arena(self, kit=None):
        self.count += 1
        parent = os.path.join(self.tmp, "arena-%d" % self.count)
        os.makedirs(parent)
        arena = Arena(parent, kit)
        self.addCleanup(arena.close)
        return arena

    def kit_arena(self, runner="holder.py"):
        """An arena whose kit is a copy of the entry points, each starting a fake runner (one of the arena's scripts)
        in place of the real one; returns it with the path of each entry point by label."""
        arena = self.arena()
        root = os.path.join(self.tmp, "kit-%d" % self.count)
        entries = suite_entries()
        for relative in (".process/scripts/test-slot", ".process/scripts/test_slot.py", ".process/scripts/heavy-lock.py",
                         ".process/project.json",
                         *[entry for _, entry, _ in entries]):
            os.makedirs(os.path.dirname(os.path.join(root, relative)), exist_ok=True)
            shutil.copy2(os.path.join(ROOT, relative), os.path.join(root, relative))
        for _, _, target in entries:
            shutil.copy(arena.files[runner], os.path.join(root, target))
        arena.kit = os.path.join(root, ".process", "scripts")
        return arena, dict((label, os.path.join(root, entry)) for label, entry, _ in entries)


class AdmissionTests(SlotCase):
    def test_a_fourth_runner_waits_says_so_once_and_starts_when_one_exits(self):
        arena = self.arena()
        other = os.path.join(self.tmp, "other-folder")
        os.makedirs(other)
        arena.running("a", "b")
        arena.running("c", cwd=other)
        arena.suite("d")
        arena.until(lambda: WAITING in arena.err("d"), "the waiting line")
        self.assertFalse(arena.started("d"))
        arena.release("a")
        arena.until(lambda: arena.started("d"), "d to start")
        self.assertEqual(arena.err("d").count(WAITING), 1)
        self.assertIn("test-slot: started after waiting", arena.err("d"))

    def test_a_load_above_the_ceiling_waits_and_a_load_at_it_starts(self):
        arena = self.arena()
        arena.suite("high", TEST_SLOT_LOAD="31")
        arena.until(lambda: "test-slot: waiting: load 31 above 30" in arena.err("high"), "the load line")
        arena.running("low", TEST_SLOT_LOAD="30")
        self.assertFalse(arena.started("high"))
        self.assertNotIn("waiting", arena.err("low"))

    def test_the_runners_exit_code_is_returned_unchanged_and_a_signal_gives_128_plus_it(self):
        arena = self.arena()
        for code, source in ((7, "import sys; sys.exit(7)"), (0, "pass"), (137, "import os; os.kill(os.getpid(), 9)")):
            done = subprocess.run([TEST_SLOT, "python3", "-I", "-B", "-c", source], env=arena.env(), cwd=arena.work,
                                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  universal_newlines=True, timeout=LIMIT)
            self.assertEqual((done.returncode, done.stderr), (code, ""))

    def test_six_runners_started_at_once_never_run_more_than_three_together(self):
        arena = self.arena()
        log = os.path.join(arena.base, "timed.log")
        for name in "abcdef":
            arena.spawn(name, [TEST_SLOT, "python3", "-I", "-B", arena.files["timed.py"], log])
        for process in arena.procs:
            self.assertEqual(process.wait(timeout=LIMIT * 2), 0)
        events = sorted((float(line.split()[1]), line.split()[0]) for line in read(log).splitlines())
        self.assertEqual(len(events), 12)
        running = most = 0
        for when, word in events:
            running += 1 if word == "start" else -1
            most = max(most, running)
        self.assertEqual(most, 3)

    def test_six_runners_started_together_on_a_fresh_lock_folder_all_exit_0_in_every_round(self):
        for number in range(40):
            arena = self.arena()
            for name in "abcdef":
                arena.spawn(name, [TEST_SLOT, "true"])
            for name, process in zip("abcdef", arena.procs):
                self.assertEqual(process.wait(timeout=LIMIT), 0, "round %d, %s: %s" % (number, name, arena.err(name)))
                self.assertNotIn("can't be opened", arena.err(name))
            arena.procs.clear()

    def test_a_missing_command_or_an_unsafe_lock_folder_exits_2_and_runs_nothing(self):
        arena = self.arena()
        for argv, prepare in (([TEST_SLOT], None), ([TEST_SLOT, "-c", "x"], None),
                              ([TEST_SLOT, "true"], lambda: os.makedirs(arena.locks, 0o755)),
                              ([TEST_SLOT, "true"], lambda: (shutil.rmtree(arena.locks), os.symlink(arena.work, arena.locks)))):
            if prepare:
                prepare()
            done = subprocess.run(argv, env=arena.env(), cwd=arena.work, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=LIMIT)
            self.assertEqual(done.returncode, 2, done.stderr)
            self.assertTrue(done.stderr.startswith("test-slot: "), done.stderr)

    def test_a_record_naming_a_live_process_with_another_start_time_counts_as_free(self):
        arena = self.arena()
        os.makedirs(arena.locks, 0o700)
        for number in (1, 2, 3):
            with open(os.path.join(arena.locks, "slot-%d.runner" % number), "w", encoding="utf-8") as f:
                json.dump({"pid": os.getpid(), "start": "Thu Jan  1 00:00:00 1970"}, f)
        arena.running("a")
        self.assertNotIn("waiting", arena.err("a"))


class EntryPointTests(SlotCase):
    def test_every_kit_entry_point_waits_while_three_light_suites_run(self):
        for label, _, _ in suite_entries():
            with self.subTest(entry=label):
                arena, entries = self.kit_arena()
                arena.running("a", "b", "c")
                arena.suite("w", entry=entries[label])
                arena.until(lambda: WAITING in arena.err("w"), "the waiting line")
                self.assertTrue(arena.holds_for("w", 1))
                arena.release("a")
                arena.until(lambda: arena.started("w"), "w to start")

    def test_a_light_suite_waits_while_three_runs_hold_slots_through_each_entry_point(self):
        for label, _, _ in suite_entries():
            with self.subTest(entry=label):
                arena, entries = self.kit_arena()
                for name in ("a", "b", "c"):
                    arena.suite(name, entry=entries[label])
                    arena.until(lambda name=name: arena.started(name), "%s to start" % name)
                arena.suite("w")
                arena.until(lambda: WAITING in arena.err("w"), "the waiting line")
                self.assertTrue(arena.holds_for("w", 1))
                arena.release("a")
                arena.until(lambda: arena.started("w"), "w to start")


class NestingTests(SlotCase):
    def nested_suite(self, arena, name):
        arena.spawn(name, [TEST_SLOT, "python3", "-I", "-B", arena.files["nested.py"], name, arena.base, TEST_SLOT])
        arena.until(lambda: arena.started(name), "%s to start" % name)

    def finished(self, arena, name):
        arena.until(lambda: os.path.exists(os.path.join(arena.base, name + ".result")), "%s's result" % name, 30)
        return read(os.path.join(arena.base, name + ".result"))

    def go(self, arena, name):
        with open(os.path.join(arena.base, name + ".go"), "w"):
            pass

    def test_a_test_slot_inside_a_held_slot_starts_at_once_and_takes_no_second_slot(self):
        arena = self.arena()
        self.nested_suite(arena, "a")
        arena.running("b", "c")
        self.go(arena, "a")
        self.assertEqual(self.finished(arena, "a"), "ran")
        self.assertTrue(os.path.exists(os.path.join(arena.base, "a.nested")))
        self.assertNotIn("waiting", arena.err("a"))

    def test_a_slot_named_for_another_suite_or_an_unrelated_process_bypasses_nothing(self):
        arena = self.arena()
        self.nested_suite(arena, "a")
        arena.running("b", "c")
        with open(os.path.join(arena.base, "forge.name"), "w") as f:
            f.write(arena.slot_of("b"))
        for number, held in (("x", "slot-1"), ("y", "slot-9")):
            arena.spawn(number, [TEST_SLOT, "python3", "-I", "-B", "-c", "open(%r, 'w').close()" % os.path.join(arena.base, number)],
                        TEST_SLOT_HELD=held)
        arena.until(lambda: all(WAITING in arena.err(n) for n in "xy"), "both waiting lines")
        self.go(arena, "a")
        time.sleep(6)  # longer than one retry, shorter than the 8 seconds a's nested command waits, so a still holds its slot
        self.assertFalse(any(os.path.exists(os.path.join(arena.base, n)) for n in "xy"))
        self.assertEqual(self.finished(arena, "a"), "waiting")
        self.assertFalse(os.path.exists(os.path.join(arena.base, "a.nested")))


class ReleaseTests(SlotCase):
    def test_a_runner_that_leaves_a_child_behind_frees_its_slot_when_it_exits_or_is_killed(self):
        for label in ("test-slot", "kit wrapper"):
            for ending in ("exits", "is killed"):
                with self.subTest(entry=label, ending=ending):
                    arena, entries = self.kit_arena("spawner.py")
                    arena.running("a", script="spawner.py", entry=entries.get(label))
                    arena.running("b", "c", script="holder.py")
                    arena.suite("d", script="holder.py")
                    arena.until(lambda: WAITING in arena.err("d"), "the waiting line")
                    inside, outside = [int(p) for p in read(os.path.join(arena.base, "a.kids")).split()]
                    if ending == "exits":
                        arena.release("a")
                    else:
                        os.kill(arena.pid("a"), signal.SIGKILL)
                    arena.until(lambda: arena.started("d"), "d to start", 12)
                    arena.until(lambda: not alive(inside), "the child in the runner's group to end")
                    self.assertTrue(alive(outside))


class KilledSupervisorTests(SlotCase):
    def test_killing_a_supervisor_never_frees_a_slot_while_its_runner_runs(self):
        arena = self.arena()
        first, = arena.running("a")
        arena.running("b", "c")
        os.kill(first.pid, signal.SIGKILL)
        first.wait()
        arena.suite("d")
        arena.until(lambda: WAITING in arena.err("d"), "the waiting line")
        end = time.time() + 15
        while time.time() < end:
            self.assertFalse(arena.started("d"))
            self.assertTrue(all(alive(arena.pid(n)) for n in "abc"))
            time.sleep(0.5)
        os.kill(arena.pid("a"), signal.SIGKILL)
        arena.until(lambda: arena.started("d"), "d to start", 12)


class HandoffTests(SlotCase):
    POINTS = ("child-before-record", "child-before-replace", "child-before-exec", "parent-after-exec")

    def stopped(self, root):
        for pid in [root] + children(root):
            if is_stopped(pid):
                return pid
        return None

    def test_a_supervisor_killed_at_each_point_of_the_handoff_never_frees_the_slot(self):
        for point in self.POINTS:
            with self.subTest(point=point):
                arena = self.arena()
                arena.running("a", "b")
                supervisor = arena.suite("c", TEST_SLOT_PAUSE=point)
                found = []
                arena.until(lambda: found.append(self.stopped(supervisor.pid)) or found[-1], "%s to stop" % point)
                stopped = found[-1]
                os.kill(supervisor.pid, signal.SIGKILL)
                supervisor.wait()
                arena.suite("d")
                arena.until(lambda: WAITING in arena.err("d"), "the waiting line")
                self.assertTrue(arena.holds_for("d", 15))
                if stopped != supervisor.pid:
                    os.kill(stopped, signal.SIGCONT)
                arena.until(lambda: arena.started("c"), "the runner to start")
                self.assertTrue(arena.holds_for("d", 6))
                arena.release("c")
                arena.until(lambda: arena.started("d"), "d to start", 12)
                arena.until(lambda: not alive(arena.pid("c")), "the child to be gone")


class DepartedProcessTests(unittest.TestCase):
    """A /proc entry that is gone (FileNotFoundError, as Linux reports a reaped process) is a departed process; any other
    error from inspecting one keeps it alive."""

    @staticmethod
    def raising(error):
        def inspect(pid):
            raise error
        return inspect

    def test_a_runner_whose_proc_entry_is_gone_has_departed_and_any_other_error_keeps_its_slot(self):
        spec = importlib.util.spec_from_file_location("test_slot_under_test", os.path.join(SCRIPTS, "test_slot.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        record = {"pid": 4242, "start": [1, 2]}
        self.assertFalse(module.runs(record, self.raising(FileNotFoundError(2, "no such file"))))
        self.assertFalse(module.runs(record, self.raising(ProcessLookupError(3, "no such process"))))
        self.assertTrue(module.runs(record, self.raising(PermissionError(1, "not permitted"))))

    def test_the_tests_own_alive_agrees(self):
        with mock.patch.object(sys.modules[__name__], "native",
                               return_value=self.raising(FileNotFoundError(2, "no such file"))):
            self.assertFalse(alive(4242))
        with mock.patch.object(sys.modules[__name__], "native",
                               return_value=self.raising(PermissionError(1, "not permitted"))):
            self.assertTrue(alive(4242))


class SettingsTests(unittest.TestCase):
    def test_project_json_and_its_schema_document_the_suite_limits_and_the_session_cap(self):
        with open(os.path.join(ROOT, ".process", "project.json"), encoding="utf-8") as f:
            project = json.load(f)
        with open(os.path.join(ROOT, ".process", "project.schema.json"), encoding="utf-8") as f:
            schema = json.load(f)["properties"]
        self.assertEqual(project["testSuites"], {"slots": 3, "loadCeiling": 30})
        self.assertEqual(sorted(schema["testSuites"]["properties"]), ["loadCeiling", "slots"])
        self.assertEqual(project["director"]["settings"]["sessionCap"], 3)
        self.assertEqual(schema["director"]["properties"]["settings"]["properties"]["sessionCap"]["default"], 3)
        self.assertIn("testSuites", project["sources"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
