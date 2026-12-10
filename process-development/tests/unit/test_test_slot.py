"""test-slot admits a test command into one of the machine's slots, runs it as a supervised runner and frees the slot."""
import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import signal
import stat
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from kit.runtime import settings

SCRIPTS = Path(settings.__file__).resolve().parents[1] / "scripts"


class TestSlotBase(unittest.TestCase):
    def setUp(self):
        with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
            self.slot = runpy.run_path(str(SCRIPTS / "test_slot.py"))
        self.info = self.slot["native_info"]()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.lock = self.tmp / "lock"
        self.lock.mkdir(mode=0o700)
        self.folder = os.open(self.lock, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, self.folder)
        saved = {number: signal.getsignal(number) for number in self.slot["STOPPING"]}
        self.addCleanup(lambda: [signal.signal(number, handler) for number, handler in saved.items()])

    def globals(self, **values):
        return patch.dict(self.slot["main"].__globals__, values)

    def stderr(self):
        return patch.object(sys, "stderr", io.StringIO())


class SettingsAndFolderTests(TestSlotBase):
    def test_settings_come_from_the_project_with_defaults_and_refuse_bad_values(self):
        load = self.slot["load_settings"]
        project = self.tmp / ".process" / "project.json"
        project.parent.mkdir()
        cases = [(None, (3, 30)),
                 ('{"testSuites": {"slots": 2, "loadCeiling": 1.5}}', (2, 1.5)),
                 ('{}', (3, 30)),
                 ('{bad', "can't be used"), ('[]', "can't be used"),
                 ('{"testSuites": []}', "testSuites must be an object"),
                 ('{"testSuites": {"slots": 0}}', "slots must be a whole number"),
                 ('{"testSuites": {"slots": true}}', "slots must be a whole number"),
                 ('{"testSuites": {"loadCeiling": -1}}', "loadCeiling must be a number"),
                 ('{"testSuites": {"loadCeiling": "9"}}', "loadCeiling must be a number")]
        for text, expected in cases:
            with self.subTest(text=text), patch.dict(os.environ, PROCESS_PROJECT_ROOT=str(self.tmp)):
                project.unlink(missing_ok=True)
                if text is not None:
                    project.write_text(text)
                if isinstance(expected, tuple):
                    self.assertEqual(load(), expected)
                else:
                    with self.assertRaisesRegex(self.slot["Failure"], expected):
                        load()

    def test_a_repository_local_kit_reads_the_project_beside_it(self):
        scripts = self.tmp / ".process" / "scripts"
        scripts.mkdir(parents=True)
        (self.tmp / ".process" / "project.json").write_text('{"testSuites": {"slots": 4}}')
        with self.globals(HERE=str(scripts), PROJECT=str(self.tmp / ".process" / "project.json")):
            self.assertEqual(self.slot["load_settings"](), (4, 30))

    def test_the_lock_folder_is_made_private_and_unsafe_ones_are_refused(self):
        open_folder, Failure = self.slot["open_folder"], self.slot["Failure"]
        made = self.tmp / "parent" / "made"
        descriptor = open_folder(str(made))
        os.close(descriptor)
        self.assertEqual(stat.S_IMODE(made.stat().st_mode), 0o700)
        open_folder(str(made))  # an existing private folder is used as it is
        loose = self.tmp / "loose"
        loose.mkdir(mode=0o755)
        os.chmod(loose, 0o755)
        link = self.tmp / "link"
        link.symlink_to(made)
        blocker = self.tmp / "blocker"
        blocker.write_text("")
        for path, message in ((loose, "is open to other users"), (link, "can't be opened as a folder"),
                              (blocker / "inner", "can't be made|can't be opened")):
            with self.subTest(path=path.name), self.assertRaisesRegex(Failure, message):
                open_folder(str(path))
        with patch("os.getuid", return_value=os.getuid() + 1), self.assertRaisesRegex(Failure, "isn't this user's"):
            open_folder(str(made))
        with patch("os.mkdir", side_effect=PermissionError(13, "Permission denied")), \
                self.assertRaisesRegex(Failure, "can't be made: Permission denied"):
            open_folder(str(self.tmp / "denied"))

    def test_load_and_pause_come_from_the_environment(self):
        current_load, pause = self.slot["current_load"], self.slot["pause"]
        self.assertEqual(current_load({"TEST_SLOT_LOAD": "2.5"}), 2.5)
        with self.assertRaisesRegex(self.slot["Failure"], "isn't a number"):
            current_load({"TEST_SLOT_LOAD": "high"})
        with patch("os.getloadavg", return_value=(7.0, 1.0, 1.0)):
            self.assertEqual(current_load({}), 7.0)
        with patch("os.kill") as kill:
            pause("child-before-exec", {"TEST_SLOT_PAUSE": "child-before-record"})
            kill.assert_not_called()
            pause("child-before-exec", {"TEST_SLOT_PAUSE": "child-before-exec"})
            kill.assert_called_once_with(os.getpid(), signal.SIGSTOP)


class SlotAdmissionTests(TestSlotBase):
    def write_record(self, number, record):
        (self.lock / ("slot-%d.runner" % number)).write_text(record if isinstance(record, str) else json.dumps(record))

    def mine(self):
        return {"pid": os.getpid(), "start": self.slot["lifetime"](self.info(os.getpid()))}

    def test_runner_records_are_parsed_judged_for_life_and_cleared(self):
        record_of, runs, clear = self.slot["record_of"], self.slot["runs"], self.slot["clear"]
        self.assertIsNone(record_of(self.folder, 1))
        for text, expected in (("{broken", False), ("[1]", False), ('{"pid": 4}', {"pid": 4})):
            with self.subTest(text=text):
                self.write_record(1, text)
                self.assertEqual(record_of(self.folder, 1), expected)
        live = {1: (0, [5, 6], False), 2: (0, [5, 6], True)}

        def info(pid):
            if pid == 90:
                raise ProcessLookupError()
            if pid == 91:
                raise PermissionError()
            return live[pid]
        for record, expected in (({"pid": 1, "start": [5, 6]}, True), ({"pid": 1, "start": [9, 9]}, False),
                                 ({"pid": 2, "start": [5, 6]}, False), ({"pid": 90}, False), ({"pid": 91}, True),
                                 ({"pid": 0}, False), ({"pid": "1"}, False), ({}, False)):
            with self.subTest(record=record):
                self.assertIs(runs(record, info), expected)
        names = ["slot-1.runner", "slot-1.runner.5.tmp", "slot-2.runner", "slot-10.runner.9.tmp", "slot-1"]
        for name in names:
            (self.lock / name).write_text("x")
        clear(self.folder, 1, True)
        self.assertEqual(sorted(os.listdir(self.lock)), ["slot-1", "slot-1.runner", "slot-10.runner.9.tmp", "slot-2.runner"])
        clear(self.folder, 1, False)
        self.assertEqual(sorted(os.listdir(self.lock)), ["slot-1", "slot-10.runner.9.tmp", "slot-2.runner"])

    def test_a_slot_is_taken_by_one_caller_and_refused_for_load_a_live_runner_or_a_bad_file(self):
        attempt, Failure = self.slot["attempt"], self.slot["Failure"]
        info = self.info
        self.assertEqual(attempt(self.folder, 2, 30, {"TEST_SLOT_LOAD": "31"}, info), (None, "load 31 above 30"))
        first, why = attempt(self.folder, 2, 30, {"TEST_SLOT_LOAD": "0"}, info)
        second, _ = attempt(self.folder, 2, 30, {"TEST_SLOT_LOAD": "0"}, info)
        self.assertEqual((first[1], second[1], why), (1, 2, None))
        self.assertEqual(attempt(self.folder, 2, 30, {"TEST_SLOT_LOAD": "0"}, info), (None, "2 of 2 test suites running"))
        for held in (first, second):
            os.close(held[0])
        self.write_record(1, self.mine())
        (self.lock / "slot-2.runner.77.tmp").write_text("leftover")
        taken, _ = attempt(self.folder, 2, 30, {"TEST_SLOT_LOAD": "0"}, info)
        self.assertEqual(taken[1], 2)
        self.assertTrue((self.lock / "slot-1.runner").exists())
        self.assertFalse((self.lock / "slot-2.runner.77.tmp").exists())
        os.close(taken[0])
        self.write_record(1, {"pid": os.getpid(), "start": [0, 0]})  # a record for another life is free
        taken, _ = attempt(self.folder, 1, 30, {"TEST_SLOT_LOAD": "0"}, info)
        self.assertEqual(taken[1], 1)
        self.assertFalse((self.lock / "slot-1.runner").exists())
        os.close(taken[0])
        for label, make, message in (("a folder", os.mkdir, "slot-1 can't be opened"),
                                     ("a pipe", os.mkfifo, "slot-1 is not an ordinary file")):
            odd = self.tmp / label.replace(" ", "-")
            odd.mkdir(mode=0o700)
            make(odd / "slot-1")
            descriptor = os.open(odd, os.O_RDONLY | os.O_DIRECTORY)
            self.addCleanup(os.close, descriptor)
            with self.subTest(label), self.assertRaisesRegex(Failure, message):
                attempt(descriptor, 3, 30, {"TEST_SLOT_LOAD": "0"}, info)

    def test_admit_waits_saying_each_reason_once_and_reports_the_wait(self):
        admit = self.slot["admit"]
        answers = iter([(None, "load 50 above 30"), (None, "load 50 above 30"), (None, "1 of 1 test suites running"),
                        ((7, 1), None)])
        sleeps = []
        with self.globals(attempt=lambda *args: next(answers)), self.stderr() as err, \
                patch.object(time, "sleep", sleeps.append), patch.object(time, "monotonic", side_effect=[10.0, 14.0]):
            self.assertEqual(admit(self.folder, 1, 30, {}, self.info), (7, 1))
        self.assertEqual(err.getvalue().splitlines(), [
            "test-slot: waiting: load 50 above 30", "test-slot: waiting: 1 of 1 test suites running",
            "test-slot: started after waiting 4 s"])
        self.assertEqual(sleeps, [self.slot["RETRY"]] * 3)
        with self.globals(attempt=lambda *args: ((3, 2), None)), self.stderr() as err:
            self.assertEqual(admit(self.folder, 1, 30, {}, self.info), (3, 2))
        self.assertEqual(err.getvalue(), "")

    def test_a_nested_caller_is_admitted_only_inside_the_slot_its_ancestor_holds(self):
        inside = self.slot["inside_a_held_slot"]
        me = os.getpid()
        chain = {me: (9001, [1, 1], False), 9001: (1, [2, 2], False)}
        zombie = {**chain, 9001: (1, [2, 2], True)}

        def info(table):
            def look(pid):
                if pid not in table:
                    raise ProcessLookupError()
                return table[pid]
            return look
        held = {"TEST_SLOT_HELD": "slot-1"}
        cases = [("no variable", {}, None, chain, False), ("bad name", {"TEST_SLOT_HELD": "slot-x"}, {"pid": me}, chain, False),
                 ("no record", held, None, chain, False), ("record without pid", held, {"start": 1}, chain, False),
                 ("itself", held, {"pid": me, "start": [1, 1]}, chain, True),
                 ("itself restarted", held, {"pid": me, "start": [8, 8]}, chain, False),
                 ("ancestor", held, {"pid": 9001, "start": [2, 2]}, chain, True),
                 ("ancestor zombie", held, {"pid": 9001, "start": [2, 2]}, zombie, False),
                 ("stranger", held, {"pid": 4242, "start": [2, 2]}, chain, False),
                 ("unreadable ancestor", held, {"pid": 9001, "start": [2, 2]}, {me: (9001, [1, 1], False)}, False)]
        for label, environ, record, table, expected in cases:
            with self.subTest(label):
                (self.lock / "slot-1.runner").unlink(missing_ok=True)
                if record is not None:
                    self.write_record(1, record)
                self.assertIs(inside(self.folder, environ, info(table)), expected)

    def test_publish_writes_the_runner_record_once_atomically(self):
        publish = self.slot["publish"]
        publish(self.folder, 3, self.info)
        record = json.loads((self.lock / "slot-3.runner").read_text())
        self.assertEqual(record, self.mine())
        self.assertEqual([name for name in os.listdir(self.lock) if name.endswith(".tmp")], [])
        (self.lock / ("slot-3.runner.%d.tmp" % os.getpid())).write_text("stale")
        with self.assertRaises(FileExistsError):
            publish(self.folder, 3, self.info)
        (self.lock / ("slot-3.runner.%d.tmp" % os.getpid())).unlink()
        with patch.dict(os.environ, TEST_SLOT_PAUSE="child-before-replace"), patch("os.kill") as kill:
            publish(self.folder, 3, self.info)
        kill.assert_called_once_with(os.getpid(), signal.SIGSTOP)


class RunnerSupervisionTests(TestSlotBase):
    def test_signals_are_forwarded_to_the_runner_or_end_the_wait(self):
        forward, Ending = self.slot["forward"], self.slot["Ending"]
        with self.assertRaises(Ending) as ended:
            forward(signal.SIGTERM, None)
        self.assertEqual(ended.exception.code, 128 + signal.SIGTERM)
        with self.globals(RUNNER=4321, SAME_GROUP=False), patch("os.killpg") as killpg, patch("os.kill") as kill:
            forward(signal.SIGINT, None)
            killpg.assert_called_once_with(4321, signal.SIGINT)
            kill.assert_not_called()
        with self.globals(RUNNER=4321, SAME_GROUP=True), patch("os.killpg") as killpg, patch("os.kill") as kill:
            forward(signal.SIGHUP, None)
            kill.assert_called_once_with(4321, signal.SIGHUP)
            killpg.assert_not_called()
        with self.globals(RUNNER=4321, SAME_GROUP=False), patch("os.killpg", side_effect=ProcessLookupError):
            forward(signal.SIGINT, None)  # a runner already gone is not an error

    def test_a_group_is_ended_with_term_then_kill_and_only_while_alive(self):
        alive, end_group = self.slot["group_alive"], self.slot["end_group"]
        for error, expected in ((None, True), (ProcessLookupError(), False), (PermissionError(), True)):
            with self.subTest(error=error), patch("os.killpg", side_effect=error):
                self.assertIs(alive(55), expected)
        calls = []
        def killpg(group, number):
            calls.append(number)
            if isinstance(failure, OSError):
                raise failure
        for label, states, failure, expected in (
                ("gone at once", [False], None, []),
                ("ended by TERM", [True, False], None, [signal.SIGTERM]),
                ("needs KILL", [True, True, True, False, False], None, [signal.SIGTERM, signal.SIGKILL]),
                ("unsignalable", [True], PermissionError(), [signal.SIGTERM])):
            calls.clear()
            queue = iter(states + [False] * 6)
            with self.subTest(label), self.globals(group_alive=lambda group: next(queue), GROUP_GRACE=0), \
                    patch("os.killpg", killpg):
                end_group(55)
            self.assertEqual(calls, expected)

    def test_the_command_runs_under_its_slot_and_its_exit_code_is_returned(self):
        run = self.slot["run"]
        out = self.tmp / "out"
        env = dict(os.environ, TEST_SLOT_HELD="slot-1")
        script = 'echo "$TEST_SLOT_HELD $$" > "$1/out"; cat "$1/lock/slot-1.runner" > "$1/record"; exit 7'
        self.assertEqual(run(self.folder, 1, ["sh", "-c", script, "sh", str(self.tmp)], env, self.info), 7)
        held, pid = out.read_text().split()
        record = json.loads((self.tmp / "record").read_text())
        self.assertEqual((held, record["pid"]), ("slot-1", int(pid)))
        self.assertFalse((self.lock / "slot-1.runner").exists())
        self.assertIsNone(self.slot["main"].__globals__["RUNNER"])
        with self.stderr() as err:
            self.assertEqual(run(self.folder, 1, ["sh", "-c", "kill -9 $$"], env, self.info), 128 + 9)
            self.assertEqual(run(self.folder, 1, ["/nonexistent/test-slot-command"], env, self.info), 127)
        self.assertIn("/nonexistent/test-slot-command: can't be started", err.getvalue())
        with self.globals(SAME_GROUP=True):
            self.assertEqual(run(self.folder, 1, ["sh", "-c", "exit 0"], env, self.info), 0)
        with self.globals(SAME_GROUP=True), patch("os.waitpid", side_effect=ChildProcessError):
            self.assertEqual(run(self.folder, 1, ["sh", "-c", "exit 0"], env, self.info), 127)

    def test_what_the_runner_leaves_behind_in_its_group_is_ended_when_it_ends(self):
        run = self.slot["run"]
        pid_file = self.tmp / "sleeper"
        script = 'trap "" TERM; sleep 60 & echo $! > "$1"; exit 0'
        sleeper = None
        try:
            with self.globals(GROUP_GRACE=0.2):
                self.assertEqual(run(self.folder, 1, ["sh", "-c", script, "sh", str(pid_file)], dict(os.environ), self.info), 0)
            sleeper = int(pid_file.read_text())
            for _ in range(100):
                try:
                    os.kill(sleeper, 0)
                except ProcessLookupError:
                    sleeper = None
                    break
                time.sleep(0.05)
            self.assertIsNone(sleeper, "the escaped member of the runner's group was not ended")
        finally:
            if sleeper:
                os.kill(sleeper, signal.SIGKILL)


class MainTests(TestSlotBase):
    def setUp(self):
        super().setUp()
        patcher = patch.dict(os.environ, PROCESS_PROJECT_ROOT=str(self.tmp))
        patcher.start()
        self.addCleanup(patcher.stop)

    def environ(self, **extra):
        found = dict(os.environ, PROCESS_PROJECT_ROOT=str(self.tmp), TEST_SLOT_DIR=str(self.tmp / "slots"),
                     TEST_SLOT_LOAD="0")
        found.update(extra)
        return found

    def test_unusable_invocations_run_nothing_and_exit_2(self):
        main = self.slot["main"]
        (self.tmp / ".process").mkdir()
        (self.tmp / ".process" / "project.json").write_text('{"testSuites": {"slots": 0}}')
        loose = self.tmp / "loose"
        loose.mkdir(mode=0o755)
        os.chmod(loose, 0o755)
        cases = [([], self.environ(), "usage: test-slot"), (["-x"], self.environ(), "usage: test-slot"),
                 (["--same-group"], self.environ(), "usage: test-slot"),
                 (["true"], self.environ(), "slots must be a whole number")]
        for argv, environ, message in cases:
            with self.subTest(argv=argv), self.stderr() as err:
                self.assertEqual(main(argv, environ), 2)
                self.assertIn(message, err.getvalue())
        (self.tmp / ".process" / "project.json").write_text("{}")
        with self.stderr() as err:
            self.assertEqual(main(["true"], self.environ(TEST_SLOT_DIR=str(loose))), 2)
        self.assertIn("is open to other users", err.getvalue())

    def test_the_command_runs_with_its_slot_and_the_callers_own_variables_kept(self):
        main = self.slot["main"]
        out = self.tmp / "env"
        script = 'echo "$TEST_SLOT_HELD|$TEST_SLOT_CALLER_HELD|$TEST_SLOT_CALLER_PAUSE|$TEST_SLOT_CALLER_HELD_1" > "$1"; exit 5'
        for label, extra, expected in (
                ("plain", {"TEST_SLOT_HELD": "slot-x", "TEST_SLOT_PAUSE": "never"}, "slot-1|slot-x|never|"),
                ("name taken", {"TEST_SLOT_HELD": "slot-y", "TEST_SLOT_CALLER_HELD": "mine"}, "slot-1|mine||slot-y")):
            with self.subTest(label):
                self.assertEqual(main(["--same-group", "sh", "-c", script, "sh", str(out)], self.environ(**extra)), 5)
                self.assertEqual(out.read_text().strip(), expected)
        self.assertTrue(self.slot["main"].__globals__["SAME_GROUP"])
        self.assertFalse(os.path.exists(self.tmp / "slots" / "slot-1.runner"))
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
        self.assertEqual(main(["true"], self.environ()), 0)
        self.assertEqual(self.slot["main"].__globals__["IGNORED"], {signal.SIGHUP})
        self.assertIs(signal.getsignal(signal.SIGINT), self.slot["main"].__globals__["forward"])

    def test_nesting_endings_and_unstartable_commands_have_their_own_exits(self):
        main, Ending = self.slot["main"], self.slot["Ending"]
        with self.globals(inside_a_held_slot=lambda *args: True), patch("os.execvpe") as execute:
            main(["tool", "arg"], self.environ())
        self.assertEqual(execute.call_args.args[:2], ("tool", ["tool", "arg"]))
        with self.globals(admit=lambda *args: (_ for _ in ()).throw(Ending(130))):
            self.assertEqual(main(["true"], self.environ()), 130)
        with self.globals(admit=lambda *args: (_ for _ in ()).throw(OSError(2, "No such file"))), self.stderr() as err:
            self.assertEqual(main(["true"], self.environ()), 127)
        self.assertIn("true can't be started: No such file", err.getvalue())
        unused = self.slot["unused"]
        self.assertEqual(unused({"A": 1}, "B"), "B")
        self.assertEqual(unused({"B": 1, "B_1": 1}, "B"), "B_2")


if __name__ == "__main__":
    unittest.main()
