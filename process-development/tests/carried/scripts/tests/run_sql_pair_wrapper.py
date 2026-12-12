"""Focused wrapper cancellation contracts for the protected SQL-pair operator; no resources."""
import importlib.util
import os
import runpy
from pathlib import Path
import select
import signal
import subprocess
import sys
import time
import unittest
import unittest.mock as mock

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parents[3] / "kit" / "scripts"  # the staged kit
PROJECT = runpy.run_path(str(HERE / "sql_pair_project.py"))["install"]()  # PROCESS_PROJECT_ROOT, before any module loads
KIT = HERE.parents[3] / "kit"  # the staged kit


def load():
    spec = importlib.util.spec_from_file_location("pair_heavy", KIT / "scripts/heavy_lane.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class CancellationTests(unittest.TestCase):
    def exercise(self, selected, grace_error=None):
        module = load()
        events = []
        process = mock.Mock(pid=98765)
        count = [0]

        def wait(timeout=None):
            events.append(("wait", timeout))
            count[0] += 1
            if count[0] == 1:
                raise KeyboardInterrupt
            if timeout is not None and grace_error:
                raise grace_error
            return 0

        process.wait.side_effect = wait
        module.HOOKS = {"graceful_cancellation": lambda command: events.append(("select", tuple(command))) or selected}
        module.SCRIPT = "project/synthetic.py"  # a project script is in use, so its hooks are consulted
        with mock.patch.object(module, "check_tools"), mock.patch.object(module.subprocess, "Popen", return_value=process), \
                mock.patch.object(module.os, "killpg", side_effect=lambda pid, sig: events.append(("signal", sig))):
            before = signal.pthread_sigmask(signal.SIG_BLOCK, [])
            with self.assertRaises(KeyboardInterrupt):
                module.run_group(["operator"], [], ["operator"])
            self.assertEqual(before, signal.pthread_sigmask(signal.SIG_BLOCK, []))
        return events

    def test_selected_cleanup_gets_term_then_fixed_grace_then_final_kill(self):
        self.assertEqual([("select", ("operator",)), ("wait", None), ("signal", signal.SIGTERM),
                          ("wait", 2), ("signal", signal.SIGKILL), ("wait", None)], self.exercise(True))

    def test_selected_timeout_still_kills_and_reaps(self):
        self.assertEqual([("select", ("operator",)), ("wait", None), ("signal", signal.SIGTERM),
                          ("wait", 2), ("signal", signal.SIGKILL), ("wait", None)],
                         self.exercise(True, subprocess.TimeoutExpired("synthetic", 2)))

    def test_other_commands_keep_immediate_kill(self):
        events = self.exercise(False)
        self.assertEqual([("wait", None), ("signal", signal.SIGKILL), ("wait", None)],
                         [event for event in events if event[0] != "select"])

    def test_term_resistant_owned_process_is_killed_after_two_seconds_and_reaped(self):
        module = load()
        module.HOOKS = {"graceful_cancellation": lambda command: True}
        module.SCRIPT = "project/synthetic.py"
        real_popen = subprocess.Popen
        children = []
        elapsed = []

        def launch(*args, **kwargs):
            child = real_popen(*args, **kwargs)
            children.append(child)
            real_wait = child.wait
            first = [True]

            def wait(timeout=None):
                if first[0]:
                    first[0] = False
                    self.assertTrue(select.select([child.stdout], [], [], 3)[0], "child ready")
                    self.assertEqual(b"ready\n", child.stdout.readline())
                    elapsed.append(time.monotonic())
                    raise KeyboardInterrupt
                return real_wait(timeout=timeout)

            child.wait = wait
            return child

        command = [sys.executable, "-I", "-B", "-c",
                   "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); " +
                   "print('ready', flush=True); time.sleep(8)"]
        before = signal.pthread_sigmask(signal.SIG_BLOCK, [])
        try:
            with mock.patch.object(module.subprocess, "Popen", side_effect=launch):
                with self.assertRaises(KeyboardInterrupt):
                    module.run_group(command, [], command, stdout=subprocess.PIPE)
            self.assertGreaterEqual(time.monotonic() - elapsed[0], 1.9)
            self.assertLess(time.monotonic() - elapsed[0], 5)
            self.assertEqual(-signal.SIGKILL, children[0].returncode)
            self.assertEqual(before, signal.pthread_sigmask(signal.SIG_BLOCK, []))
            with self.assertRaises(ChildProcessError):
                os.waitpid(children[0].pid, os.WNOHANG)
        finally:
            for child in children:
                if child.poll() is None:
                    child.kill()
                child.wait(timeout=3)
                child.stdout.close()

    def test_cleanup_errors_restore_mask_and_keep_unconditional_finalization(self):
        for graceful, failure in ((False, "none"), (True, "term-gone"), (True, "kill-gone"),
                                  (True, "grace-timeout"), (True, "grace-error"), (True, "reap-error")):
            with self.subTest(graceful=graceful, failure=failure):
                module = load()
                events = []
                process = mock.Mock(pid=98765)
                before = signal.pthread_sigmask(signal.SIG_BLOCK, [])

                def kill(pid, number):
                    blocked = signal.pthread_sigmask(signal.SIG_BLOCK, [])
                    expected_mask = before | {signal.SIGINT, signal.SIGTERM, signal.SIGHUP} if graceful else before
                    self.assertEqual(expected_mask, blocked)
                    events.append(("signal", number))
                    if (failure == "term-gone" and number == signal.SIGTERM or
                            failure == "kill-gone" and number == signal.SIGKILL):
                        raise ProcessLookupError

                def wait(timeout=None):
                    events.append(("wait", timeout))
                    if failure == "grace-timeout" and timeout is not None:
                        raise subprocess.TimeoutExpired("synthetic", 2)
                    if (failure == "grace-error" and timeout is not None or
                            failure == "reap-error" and timeout is None):
                        raise RuntimeError("synthetic wait error")

                process.wait.side_effect = wait
                try:
                    with mock.patch.object(module.os, "killpg", side_effect=kill):
                        caught = None
                        try:
                            module.cancel_group(process, graceful)
                        except RuntimeError as error:
                            caught = error
                        if failure in ("grace-error", "reap-error"):
                            self.assertIsInstance(caught, RuntimeError)
                            self.assertEqual("synthetic wait error", str(caught))
                        else:
                            self.assertIsNone(caught)
                    self.assertEqual(before, signal.pthread_sigmask(signal.SIG_BLOCK, []))
                    expected = [("signal", signal.SIGTERM), ("wait", 2)] if graceful else []
                    self.assertEqual(expected + [("signal", signal.SIGKILL), ("wait", None)], events)
                finally:
                    signal.pthread_sigmask(signal.SIG_SETMASK, before)

    def test_selection_is_optional_captured_before_launch_and_errors_prevent_launch(self):
        for selection in (None, True, "error"):
            with self.subTest(selection=selection):
                module = load()
                process = mock.Mock(pid=98765)
                process.wait.side_effect = [KeyboardInterrupt(), 0, 0]
                events = []

                def choose(command):
                    events.append("select")
                    if selection == "error":
                        raise ValueError("synthetic selection")
                    return True

                def launch(*args, **kwargs):
                    events.append("launch")
                    module.HOOKS = {"graceful_cancellation": lambda command: False}
                    return process

                module.SCRIPT = "project/synthetic.py"
                module.HOOKS = {} if selection is None else {"graceful_cancellation": choose}
                before = signal.pthread_sigmask(signal.SIG_BLOCK, [])
                with mock.patch.object(module.subprocess, "Popen", side_effect=launch), mock.patch.object(
                        module.os, "killpg", side_effect=lambda pid, number: events.append(number)):
                    caught = None
                    try:
                        module.run_group(["operator"], [], ["operator"])
                    except (KeyboardInterrupt, ValueError) as error:
                        caught = error
                    self.assertIsInstance(caught, ValueError if selection == "error" else KeyboardInterrupt)
                self.assertEqual(before, signal.pthread_sigmask(signal.SIG_BLOCK, []))
                expected = {None: ["launch", signal.SIGKILL],
                            True: ["select", "launch", signal.SIGTERM, signal.SIGKILL], "error": ["select"]}
                self.assertEqual(expected[selection], events)


if __name__ == "__main__":
    unittest.main(verbosity=2)
