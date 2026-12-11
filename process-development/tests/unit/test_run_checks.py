"""run-checks selects and runs a checkout's test runners and configured gate and end-to-end rows, logging each one."""
import contextlib
import io
import os
from pathlib import Path
import runpy
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from unittest.mock import patch

from kit.runtime import settings

SCRIPTS = Path(settings.__file__).resolve().parents[1] / "scripts"
PREFLIGHT = '''
import os, types
RUNNERS = "scripts/tests"
HOOK_RUNNER = "hook_runner.py"
KIT = [".process"]
RUNNER_INPUTS = {"scripts/tests/a.py": ["src"]}
state = types.SimpleNamespace(Failure=type("Failure", (Exception,), {}), SHORT_SHA=7)
def real_git_first():
    return "/real/git"
def git(*args):
    raise state.Failure("no git")
def runner_names(checkout, folder):
    path = os.path.join(checkout, folder)
    return sorted(os.listdir(path)) if os.path.isdir(path) else []
'''
RUNTIME = '''
NO_BYTECODE = "fixture"
ERROR = None
PROTECTION = None
class Failure(Exception):
    pass
def runner_environment(environ):
    return dict(environ, RUNNER_ENV="1")
def pin_command(command):
    return command
def check_tools():
    pass
def use_pool(pool, caller):
    return "%s refused pool %s" % (caller, pool) if pool == "bad" else ""
def use_port_offset(offset, pool, caller):
    return "%s refused offset %s" % (caller, offset) if offset == "bad" else ""
def protection_refusal():
    return PROTECTION
def terminated(number, frame):
    raise SystemExit(128 + number)
'''


class RunChecksBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.checkout = self.tmp / "co"
        (self.checkout / ".claude/scripts").mkdir(parents=True)
        (self.checkout / ".process/project").mkdir(parents=True)
        (self.checkout / ".claude/scripts/preflight.py").write_text(PREFLIGHT)
        (self.checkout / ".process/project/check_runtime.py").write_text(RUNTIME)
        environment = patch.dict(os.environ, PROCESS_PROJECT_ROOT=str(self.checkout), TMPDIR=str(self.tmp / "tmp"))
        environment.start()
        self.addCleanup(environment.stop)
        (self.tmp / "tmp").mkdir()
        with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
            self.rc = runpy.run_path(str(SCRIPTS / "run_checks.py"))
        self.globals = self.rc["main"].__globals__
        self.preflight, self.runtime, self.matrix = (self.globals[k] for k in ("preflight", "runtime", "matrix"))

    def patched(self, **values):
        return patch.dict(self.globals, values)

    def logs(self):
        folder = self.tmp / "logs"
        folder.mkdir(exist_ok=True)
        return str(folder)


class RunnerExecutionTests(RunChecksBase):
    def test_a_step_is_run_with_its_output_in_the_log_and_its_failure_to_start_explained(self):
        run_step = self.rc["run_step"]
        log = str(self.tmp / "step.log")
        self.assertTrue(run_step(["sh", "-c", "echo out; echo err >&2"], log, cwd=str(self.tmp)))
        self.assertEqual(sorted((self.tmp / "step.log").read_text().split()), ["err", "out"])
        self.assertFalse(run_step(["sh", "-c", "exit 3"], log, cwd=str(self.tmp)))
        self.assertFalse(run_step(["/nonexistent/tool"], log))
        self.assertIn("/nonexistent/tool can't be run:", (self.tmp / "step.log").read_text())
        pinned = []
        with patch.object(self.runtime, "pin_command", lambda command: ["sh", "-c", "echo pinned"]), \
                patch.object(self.runtime, "check_tools", lambda: pinned.append("checked")):
            self.assertTrue(run_step(["original"], log, cwd=str(self.tmp), project=True))
        self.assertEqual((pinned, (self.tmp / "step.log").read_text()), (["checked"], "pinned\n"))
        with patch.object(self.runtime, "pin_command", side_effect=self.runtime.Failure("tools not pinned")):
            self.assertFalse(run_step(["x"], log, project=True))
        self.assertEqual((self.tmp / "step.log").read_text(), "tools not pinned\n")

    def test_a_cancelled_step_is_not_started_or_is_terminated_while_running(self):
        run_step = self.rc["run_step"]
        log = str(self.tmp / "step.log")
        cancel = threading.Event()
        self.assertTrue(run_step(["true"], log, cwd=str(self.tmp), cancel=cancel))
        self.assertFalse(run_step(["sh", "-c", "exit 1"], log, cwd=str(self.tmp), cancel=cancel))
        cancel.set()
        self.assertFalse(run_step(["true"], log, cwd=str(self.tmp), cancel=cancel))
        cancel.clear()
        timer = threading.Timer(0.3, cancel.set)
        timer.start()
        self.addCleanup(timer.cancel)
        self.assertFalse(run_step(["sleep", "30"], log, cwd=str(self.tmp), cancel=cancel))

        class Stubborn:
            killed = False

            def __init__(self, *args, **options):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def wait(self, timeout=None):
                if timeout is not None:
                    raise subprocess.TimeoutExpired("x", timeout)
                return 0

            def terminate(self):
                pass

            def kill(self):
                Stubborn.killed = True
        with patch.object(subprocess, "Popen", Stubborn):
            cancel.clear()
            threading.Timer(0.2, cancel.set).start()
            self.assertFalse(run_step(["x"], log, cancel=cancel))
        self.assertTrue(Stubborn.killed)

    def test_a_runner_runs_in_a_test_slot_and_the_hook_runner_gets_the_real_git_first(self):
        run_runner = self.rc["run_runner"]
        calls = []
        with self.patched(run_step=lambda command, log, cancel=None, environ=None: calls.append((command, environ)) or True):
            self.assertTrue(run_runner("scripts/a.py", "/p/a.py", "/log", cancel="C"))
            self.assertTrue(run_runner("scripts/hook_runner.py", "/p/hook_runner.py", "/log"))
        plain, hook = calls
        self.assertEqual(plain[0], (self.globals["TEST_SLOT"], "--same-group", sys.executable, "-I", "-B", "-X", "fixture", "/p/a.py"))
        self.assertEqual(plain[1]["RUNNER_ENV"], "1")
        self.assertEqual(hook[0][:4], (self.globals["TEST_SLOT"], "--same-group", "env", "PATH=/real/git"))
        failing = self.tmp / "hook.log"

        def no_git():
            raise self.preflight.state.Failure("xcrun is missing")
        with patch.object(self.preflight, "real_git_first", no_git), \
                self.patched(run_step=lambda *a, **k: self.fail("a runner without the real git is not run")):
            self.assertFalse(run_runner("scripts/hook_runner.py", "/p/h.py", str(failing)))
        self.assertEqual(failing.read_text(), "xcrun is missing, so the real git can't be put first on PATH\n")

    def test_heavy_rows_go_through_the_matrix_admission_and_a_blocked_row_says_why(self):
        run_heavy, refuse = self.rc["run_heavy"], self.rc["refuse"]
        log = self.tmp / "e2e.log"
        seen = []
        for code, outcome in ((0, "PASS"), (3, "FAIL"), (None, "BLOCKED: folder sub isn't at the head")):
            def row(entry, command, clone, descriptor, folder, code=code, outcome=outcome):
                seen.append((entry, command, clone, folder))
                return code, None, outcome, 0
            with self.subTest(code=code), patch.object(self.matrix, "run_row", row):
                self.assertIs(run_heavy(["go", "test"], str(log), cwd=str(self.checkout / "sub")), code == 0)
        self.assertEqual(seen[0], ({"id": "e2e", "heavy": True, "cwd": "sub"}, ["go", "test"], str(self.checkout), str(self.tmp)))
        self.assertEqual(log.read_text(), "BLOCKED: folder sub isn't at the head\n")
        self.assertFalse(refuse("bad name", str(log)))
        self.assertEqual(log.read_text(), "'bad name' has a character outside [A-Za-z0-9_.-], so it isn't run\n")


class SelectionTests(RunChecksBase):
    def test_changed_paths_come_from_committed_local_and_untracked_files_or_none_when_unknown(self):
        changed_files = self.rc["changed_files"]
        answers = {"merge-base": "abc\n", "diff-base": "a.py\0b.py", "diff-head": "c.py", "ls-files": "d.py\0"}

        def git(*args):
            if "merge-base" in args:
                return answers["merge-base"]
            if "ls-files" in args:
                return answers["ls-files"]
            return answers["diff-base"] if args[-1] == "abc...HEAD" else answers["diff-head"]
        with patch.object(self.preflight, "git", git):
            self.assertEqual(changed_files(), ["a.py", "b.py", "c.py", "d.py"])
        self.assertIsNone(changed_files())  # the fixture's git refuses

    def test_a_runner_is_kept_when_its_inputs_or_the_kit_changed_or_when_unknown(self):
        wanted = self.rc["wanted"]
        for runner, changed, expected in (("scripts/tests/a.py", None, True), ("scripts/tests/other.py", ["x.txt"], True),
                                          ("scripts/tests/a.py", ["x.txt"], False), ("scripts/tests/a.py", ["SRC/deep/f.py"], True),
                                          ("scripts/tests/a.py", ["srcs/f.py"], False), ("scripts/tests/a.py", [".process/x"], True),
                                          ("scripts/tests/a.py", [], False), ("scripts/tests/a.py", ["src"], True)):
            with self.subTest(runner=runner, changed=changed):
                self.assertIs(wanted(runner, changed), expected)

    def test_runner_cpu_count_respects_a_cgroup_quota(self):
        count = self.rc["runner_cpu_count"]
        quota = self.tmp / "cpu.max"
        with patch("os.cpu_count", return_value=8):
            self.assertEqual(count(str(self.tmp / "absent")), 8)
            for text, expected in (("max 100000", 8), ("150000 100000", 2), ("50000 100000", 1), ("2000000 100000", 8)):
                with self.subTest(text=text):
                    quota.write_text(text)
                    self.assertEqual(count(str(quota)), expected)
        with patch("os.cpu_count", return_value=None):
            self.assertEqual(count(str(self.tmp / "absent")), 1)


class ReportingTests(RunChecksBase):
    def test_a_check_line_names_its_result_log_and_a_sandbox_denial(self):
        check_result, report = self.rc["check_result"], self.rc["report"]
        logs = self.logs()

        def runner(passed, text=""):
            def run(log):
                Path(log).write_text(text)
                return passed
            return run
        for passed, text, safe, expected in ((True, "", True, "scripts/ok PASS 0s %s/scripts/ok.log"),
                                             (False, "boom", True, "scripts/ok FAIL 0s %s/scripts/ok.log"),
                                             (False, "mkdir: Operation NOT permitted", True, "scripts/ok FAIL 0s %s/scripts/ok.log sandbox"),
                                             (True, "Operation not permitted", True, "scripts/ok PASS 0s %s/scripts/ok.log"),
                                             (False, "", False, "'scripts/ok' FAIL 0s '%s/scripts/ok.log'")):
            with self.subTest(passed=passed, text=text, safe=safe):
                self.assertEqual(check_result("scripts/ok", logs, runner(passed, text), safe), (passed, expected % logs))
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertFalse(report("scripts/ok", logs, runner(False)))
        self.assertEqual(out.getvalue(), "scripts/ok FAIL 0s %s/scripts/ok.log\n" % logs)

    def test_runners_run_concurrently_but_report_in_discovery_order_with_the_benchmark_last(self):
        run_runners = self.rc["run_runners"]
        for folder, names in (("scripts/tests", ["a.py", "b.py", "c.py"]), (".claude/hooks/tests", []),
                              (".process/scripts/tests", ["run_githooks_notes.py", "bad name.py"])):
            (self.checkout / folder).mkdir(parents=True, exist_ok=True)
            for name in names:
                (self.checkout / folder / name).write_text("")
        ran = []

        def runner(check, path, log, cancel=None):
            ran.append(check)
            Path(log).write_text(check)
            return not check.endswith("b.py")
        logs = self.logs()
        with self.patched(run_runner=runner), contextlib.redirect_stdout(io.StringIO()) as out:
            failed = run_runners(logs, ["docs/x.md"])
        lines = out.getvalue().splitlines()
        self.assertEqual(lines[0], "scripts/a.py SKIP")  # only a.py declares inputs, and none changed
        self.assertTrue(lines[-1].startswith("runners wall time "))
        self.assertEqual(failed, [True, False, True, False])
        self.assertNotIn("scripts/a.py", ran)
        ran.clear()
        with self.patched(run_runner=runner), contextlib.redirect_stdout(io.StringIO()) as out:
            failed = run_runners(logs, None)
        lines = out.getvalue().splitlines()
        self.assertEqual([line.split(" ")[0] if "bad" not in line else "bad" for line in lines[:-1]][:3],
                         ["scripts/a.py", "scripts/b.py", "scripts/c.py"])
        self.assertEqual(failed, [False, True, False, True, False])
        self.assertEqual(ran[-1], "process/run_githooks_notes.py")  # the benchmark ran after every other runner
        refused = [line for line in lines if line.startswith("'process/bad name.py'")]
        self.assertEqual(len(refused), 1)
        self.assertIn("FAIL", refused[0])
        self.assertIn("has a character outside", (Path(logs) / "process/bad name.py.log").read_text())

    def test_nothing_selected_prints_only_the_wall_time_and_an_interrupt_cancels_the_rest(self):
        run_runners = self.rc["run_runners"]
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(run_runners(self.logs(), None), [])
        self.assertEqual([line.split()[0] for line in out.getvalue().splitlines()], ["runners"])
        (self.checkout / "scripts/tests").mkdir(parents=True)
        (self.checkout / "scripts/tests/a.py").write_text("")
        events = []

        def interrupted(check, path, log, cancel=None):
            events.append(cancel)
            Path(log).write_text("")
            raise KeyboardInterrupt
        with self.patched(run_runner=interrupted), contextlib.redirect_stdout(io.StringIO()), self.assertRaises(KeyboardInterrupt):
            run_runners(self.logs(), None)
        self.assertTrue(events[0].is_set())


class ConfiguredCheckTests(RunChecksBase):
    def project(self, value):
        return patch.object(self.matrix, "read_project", return_value=value)

    def test_configured_rows_are_validated_before_anything_runs(self):
        read_checks, Failure = self.rc["read_checks"], self.matrix.Failure
        row = {"id": "lint", "command": ["lint"]}
        e2e = {"id": "browser", "command": ["e2e"]}
        with self.project({"gate": [row], "e2e": e2e}):
            self.assertEqual(read_checks(True, True), ([row], [e2e]))
            self.assertEqual(read_checks(False, False), ([], []))
            self.assertEqual(read_checks(True, False), ([row], []))
        for project, message in (({"gate": {}}, "gate must be a list"), ({"gate": [{"id": "x"}]}, "project.json gate: command must"),
                                 ({"gate": [row, row]}, "id lint is a duplicate"), ({"gate": [row], "e2e": row}, "project.json e2e: id lint is a duplicate")):
            with self.subTest(message=message), self.project(project), self.assertRaisesRegex(Failure, message):
                read_checks(True, True)
        with self.project({"gate": [row]}), patch.object(self.runtime, "ERROR", "protection is missing"), \
                self.assertRaisesRegex(Failure, "protection is missing"):
            read_checks(True, False)
        with self.project({}), contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(read_checks(True, True), ([], []))
        self.assertEqual(err.getvalue().splitlines(), ["run-checks: skipped gate (not configured)", "run-checks: skipped e2e (not configured)"])

    def test_a_row_runs_in_its_cwd_through_the_heavy_route_only_when_it_needs_it(self):
        run_check = self.rc["run_check"]
        calls = []
        def step(command, log, cwd=None, project=False, **k):
            Path(log).write_text("")
            calls.append(("step", command, cwd, project))
            return True

        def heavy(command, log, cwd=None):
            Path(log).write_text("")
            calls.append(("heavy", command, cwd))
            return False
        runners = dict(run_step=step, run_heavy=heavy)
        logs = self.logs()
        with self.patched(**runners), contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertTrue(run_check({"id": "lint", "command": ["lint"], "cwd": "sub", "note": "be patient"}, logs))
            self.assertFalse(run_check({"id": "slow", "command": ["slow"], "heavy": True}, logs))
            self.assertFalse(run_check({"id": "e2e", "command": ["e2e"]}, logs, heavy=True))
        root = str(self.checkout)
        self.assertEqual(calls, [("step", ["lint"], os.path.join(root, "sub"), True), ("heavy", ["slow"], root + "/"),
                                 ("heavy", ["e2e"], root + "/")])
        self.assertEqual(err.getvalue(), "be patient\n")
        self.assertEqual([line.split()[:2] for line in out.getvalue().splitlines()], [["lint", "PASS"], ["slow", "FAIL"], ["e2e", "FAIL"]])


class ArgumentAndMainTests(RunChecksBase):
    def test_arguments_allow_each_flag_and_option_once_in_any_order(self):
        read_arguments = self.rc["read_arguments"]
        self.assertEqual(read_arguments([]), (None, None, []))
        self.assertEqual(read_arguments(["--e2e", "--pool", "p", "--gate", "--port-offset", "7"]), ("p", "7", ["--e2e", "--gate"]))
        for bad in (["--gate", "--gate"], ["--pool"], ["--pool", "a", "--pool", "b"], ["--port-offset"], ["extra"], ["--bogus"]):
            with self.subTest(bad=bad):
                self.assertIsNone(read_arguments(bad))

    def run_main(self, args, **values):
        defaults = dict(read_checks=lambda gate, e2e: ([], []), run_runners=lambda logs, changed: [],
                        changed_files=lambda: None)
        defaults.update(values)
        git = patch.object(self.preflight, "git", lambda *a: "abc1234\n")
        with self.patched(**defaults), git, contextlib.redirect_stdout(io.StringIO()) as out, \
                contextlib.redirect_stderr(io.StringIO()) as err:
            return self.rc["main"](args), out.getvalue(), err.getvalue()

    def test_a_refused_invocation_exits_2_with_one_line_and_runs_nothing(self):
        row = {"id": "slow", "command": ["x"], "heavy": True}
        runs = Path(os.environ["TMPDIR"]) / "run-checks"
        runs.mkdir()
        (runs / ("abc1234-%d" % os.getpid())).mkdir()
        link = self.tmp / "linked"
        link.mkdir()
        (link / "run-checks").symlink_to(runs)
        cases = [(["--bogus"], {}, "usage: run-checks.sh"), (["--pool", "bad"], {}, "run-checks refused pool bad"),
                 (["--pool", "ok", "--port-offset", "bad"], {}, "run-checks refused offset bad"),
                 (["--gate"], dict(read_checks=lambda *a: (_ for _ in ()).throw(self.matrix.Failure("gate broken"))), "run-checks: gate broken"),
                 (["--e2e"], dict(read_checks=lambda *a: ([], [row])), "run-checks: no protection"),
                 (["--gate"], dict(read_checks=lambda *a: ([row], [])), "run-checks: no protection"),
                 ([], {}, "already exists")]
        for args, values, message in cases:
            with self.subTest(args=args), patch.object(self.runtime, "PROTECTION", "no protection"):
                code, out, err = self.run_main(args, **values)
                self.assertEqual((code, out), (2, ""))
                self.assertIn(message, err)
        with patch.dict(os.environ, TMPDIR="relative"):
            self.assertIn("TMPDIR is not an absolute folder", self.run_main([])[2])
        with patch.dict(os.environ):
            os.environ.pop("TMPDIR")
            self.assertIn("TMPDIR is not an absolute folder", self.run_main([])[2])
        with patch.dict(os.environ, TMPDIR=str(link)):
            self.assertIn("is a link", self.run_main([])[2])
        with patch.object(self.preflight, "git", side_effect=self.preflight.state.Failure("x")), \
                self.patched(read_checks=lambda *a: ([], [])), contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(self.rc["main"]([]), 2)
        self.assertIn("git can't read the checkout's commit", err.getvalue())

    def test_a_run_counts_runner_and_configured_results_and_exits_1_when_any_failed(self):
        gate = {"id": "lint", "command": ["lint"]}
        slow = {"id": "slow", "command": ["slow"], "heavy": True}
        end = {"id": "e2e", "command": ["e2e"]}
        order = []

        def run_check(entry, logs, heavy=False):
            order.append((entry["id"], heavy))
            return entry["id"] != "slow"
        signals = []
        values = dict(read_checks=lambda gate_on, e2e_on: ([gate, slow] if gate_on else [], [end] if e2e_on else []),
                      run_runners=lambda logs, changed: [False, True], run_check=run_check,
                      changed_files=lambda: ["changed.py"])
        with patch.object(signal, "signal", lambda number, handler: signals.append(number)):
            code, out, _ = self.run_main(["--gate", "--e2e", "--pool", "ok", "--port-offset", "3"], **values)
        self.assertEqual((code, out), (1, "3 passed, 2 failed\n"))
        self.assertEqual(order, [("lint", False), ("slow", False), ("e2e", True)])
        self.assertEqual(signals, [signal.SIGTERM, signal.SIGHUP])
        order.clear()
        signals.clear()
        shutil.rmtree(Path(os.environ["TMPDIR"]) / "run-checks")
        with patch.object(signal, "signal", lambda number, handler: signals.append(number)):
            code, out, _ = self.run_main([], **dict(values, run_runners=lambda logs, changed: [False, False]))
        self.assertEqual((code, out, order, signals), (0, "2 passed, 0 failed\n", [], []))
        self.assertTrue(any(name.startswith("abc1234-") for name in os.listdir(Path(os.environ["TMPDIR"]) / "run-checks")))


if __name__ == "__main__":
    unittest.main()
