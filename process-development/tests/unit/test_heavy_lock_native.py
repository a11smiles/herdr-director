import os
import signal
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from test_heavy_lock_process_table import HeavyLockKernelCase

ISOLATED = ["-I", "-B", "-X"]


@unittest.skipUnless(sys.platform == "darwin", "the native adapters read macOS libproc here")
class HeavyLockNativeProcessTests(HeavyLockKernelCase):
    def test_native_inspection_reads_parent_lifetime_executable_argv_and_the_open_vnode_of_a_process(self):
        info, process = self.api["native_process_info"], self.api["native_process"]
        parent, lifetime, zombie = info(os.getpid())
        self.assertEqual((parent, zombie), (os.getppid(), False))
        self.assertEqual(len(lifetime), 2)
        with open(self.tmp / "slot", "w") as handle:
            found = process(os.getpid(), handle.fileno())
            stat = os.fstat(handle.fileno())
        self.assertTrue(found[1] and all(isinstance(word, str) for word in found[1]))
        self.assertEqual((found[2], found[3]), (parent, lifetime))
        self.assertTrue(os.path.isabs(found[0]))
        self.assertEqual(found[4][1], stat.st_ino)
        self.assertIsNone(process(os.getpid())[4])
        with self.assertRaises(OSError):
            info(2 ** 22 - 19)
        with self.assertRaises(OSError):
            process(2 ** 22 - 19)
        with self.assertRaises(OSError):
            process(os.getpid(), 9999)

    def test_a_launch_is_proven_only_for_the_exact_isolated_child_of_the_native_broker(self):
        launch, prefix = self.api["native_launch"], self.api["native_prefix"]()
        witness = str(self.tmp / "w")
        script = "/x/heavy-lock.py"
        interpreter = "/py"
        argv = [interpreter, *ISOLATED, "pycache_prefix=/nonexistent/heavy-lock-no-bytecode", script, "--native-admission"]
        broker_argv = prefix + [witness] + argv + ["extra"]
        child = (interpreter, argv + ["extra"], 50, (1, 1), None)
        parent = (os.path.realpath(prefix[0]), broker_argv, 40, (2, 2), None)
        table = {60: child, 50: parent}
        child = (interpreter, broker_argv[5:], 50, (1, 1), None)
        table = {60: child, 50: parent}
        functions = dict(native_process=lambda pid, descriptor=None: table[pid], trusted_interpreters=lambda candidate=None: {interpreter})
        with patch.dict(self.g, functions):
            proof = launch(60, script, "--native-admission", "heavy-lock")
            self.assertEqual(proof, (child, parent))
            self.assertIsNone(launch(60, "/other.py", "--native-admission", "heavy-lock"))
            self.assertIsNone(launch(60, script, "--native-matrix", "heavy-lock"))
            table[50] = (parent[0], ["x"] + broker_argv[1:], 40, (2, 2), None)
            self.assertIsNone(launch(60, script, "--native-admission", "heavy-lock"))
            table[50] = (parent[0], broker_argv[:11], 40, (2, 2), None)
            self.assertIsNone(launch(60, script, "--native-admission", "heavy-lock"))
            table[50] = (parent[0], broker_argv[:4] + ["rel"] + broker_argv[5:], 40, (2, 2), None)
            self.assertIsNone(launch(60, script, "--native-admission", "heavy-lock"))
            table[50] = ("/other/lockf", broker_argv, 40, (2, 2), None)
            self.assertIsNone(launch(60, script, "--native-admission", "heavy-lock"))
            table[50] = parent
            table[60] = ("/other", child[1], 50, (1, 1), None)
            self.assertIsNone(launch(60, script, "--native-admission", "heavy-lock"))
            table[60] = child
            with patch.dict(self.g, trusted_interpreters=lambda candidate=None: set()):
                self.assertIsNone(launch(60, script, "--native-admission", "heavy-lock"))
            changing = iter([child, parent, parent, child[:3] + ((9, 9), None)])
            with patch.dict(self.g, native_process=lambda pid, descriptor=None: next(changing)):
                self.assertIsNone(launch(60, script, "--native-admission", "heavy-lock"))
            stat = os.stat_result((0, 77, 5, 1, 0, 0, 0, 0, 0, 0))
            slot_child = child[:4] + ((5, 77),)
            table[60] = slot_child
            with patch.dict(self.g, native_launch=lambda *a: (slot_child, parent)):
                self.assertTrue(self.api["proves_launch"](60, 3, stat))
                self.assertFalse(self.api["proves_launch"](60, 3, os.stat_result((0, 78, 5, 1, 0, 0, 0, 0, 0, 0))))
            with patch.dict(self.g, native_launch=lambda *a: None):
                self.assertFalse(self.api["proves_launch"](60, 3, stat))

    def test_trusted_python_installations_are_fixed_per_platform_and_never_environment_chosen(self):
        paths = self.api["trusted_python_paths"]
        for platform, homebrew in (("darwin", True), ("linux", False), ("freebsd", False)):
            with self.subTest(platform=platform), patch.object(self.api["sys"], "platform", platform), \
                    patch.dict(os.environ, {"PATH": "/agent/bin"}):
                found = paths()
                self.assertEqual("/opt/homebrew/bin/python3" in found, homebrew)
                self.assertIn("/usr/bin/python3", found)
                self.assertTrue(all(os.path.isabs(path) and not path.startswith("/agent") for path in found))

    def test_the_trusted_interpreters_and_the_broker_command_are_fixed_installations(self):
        trusted, broker, prefix = self.api["trusted_interpreters"], self.api["broker_command"], self.api["native_prefix"]
        trusted.cache_clear()
        found = trusted()
        self.assertTrue(found and all(os.path.isabs(path) for path in found))
        self.assertTrue(trusted(next(iter(found))) <= found)
        self.assertEqual(prefix(), ["/usr/bin/lockf", "-k", "-t", "0"])
        trusted.cache_clear()
        command = broker(str(self.tmp / "w"), ["a", "b"])
        self.assertEqual(command[:4], prefix())
        self.assertEqual(command[4], str(self.tmp / "w"))
        self.assertEqual(command[6:9], ISOLATED)
        self.assertEqual(command[9:], ["pycache_prefix=/nonexistent/heavy-lock-no-bytecode", os.path.realpath(self.api["__file__"]), "--native-admission", "a", "b"])
        matrix = broker(str(self.tmp / "w"), ["row"], "/m/qa-matrix.py")
        self.assertEqual(matrix[9:], ["pycache_prefix=/nonexistent/qa-matrix-no-bytecode", "/m/qa-matrix.py", "--native-matrix", "row"])
        with patch.dict(self.g, trusted_interpreters=lambda candidate=None: set()), self.assertRaisesRegex(self.api["Failure"], "no verified admission interpreter"):
            broker("w", [])
        with patch.dict(self.g, trusted_interpreters=lambda candidate=None: {"/trusted/python"}):
            self.assertEqual(broker("w", [])[5], "/trusted/python")
        trusted.cache_clear()
        with patch("subprocess.run", return_value=subprocess.CompletedProcess([], 1, "", "")), patch("os.path.isfile", return_value=True), \
                self.assertRaisesRegex(self.api["Failure"], "cannot identify supported interpreter"):
            trusted()
        trusted.cache_clear()
        with patch("sys.platform", "linux"), patch("os.path.isfile", side_effect=lambda p: p == "/usr/local/bin/python3"), \
                patch("os.path.realpath", side_effect=lambda p: "/real" + p):
            self.assertEqual(trusted(), {"/real/usr/local/bin/python3"})
            self.assertEqual(self.api["native_prefix"](), ["/usr/bin/flock", "--exclusive", "--nonblock", "--close"])
        trusted.cache_clear()
        with patch("sys.platform", "freebsd"), self.assertRaisesRegex(self.api["Failure"], "unavailable on this platform"):
            self.api["native_prefix"]()
        with patch("sys.platform", "freebsd"), self.assertRaisesRegex(self.api["Failure"], "unavailable on this platform"):
            self.api["native_process_info"](1)


class HeavyLockQaMatrixTests(HeavyLockKernelCase):
    def test_only_a_row_of_the_native_matrix_issuer_with_identical_bytes_receives_qa_admission(self):
        reviewer = self.api["is_reviewer"]
        here = self.api["HERE"]
        matrix_script = os.path.join(here, "qa-matrix.py")
        argv = ["/py", *ISOLATED, "pycache_prefix=/nonexistent/qa-matrix-no-bytecode", matrix_script, "--native-matrix", "42"]
        matrix = ("/py", argv, 10, (3, 3), None)
        me = ("/py", ["/py"], 20, (4, 4), None)
        table = {os.getpid(): me, 20: matrix}
        launches = {}

        def native_launch(pid, script, marker, cache, descriptor=None):
            return launches.get((pid, marker))
        fakes = dict(native_process=lambda pid, descriptor=None: table[pid], native_launch=native_launch,
                     same_script=lambda candidate, expected: True, trusted_interpreters=lambda candidate=None: {"/py"})
        with patch.dict(self.g, fakes):
            launches[(20, "--native-matrix")] = True
            self.assertTrue(reviewer({}, {}))
            self.assertEqual(reviewer({}, {}, os.getpid()), True)
            with patch.dict(self.g, same_script=lambda candidate, expected: False), self.assertRaisesRegex(self.api["Failure"], "matrix issuer implementation does not match"):
                reviewer({}, {})
            with patch.dict(self.g, same_script=Mock(side_effect=OSError)), self.assertRaisesRegex(self.api["Failure"], "does not match"):
                reviewer({}, {})
            launches.clear()
            self.assertFalse(reviewer({}, {}))
            launches[(20, "--native-matrix")] = True
            table[20] = ("/py", argv[:-1], 10, (3, 3), None)
            self.assertFalse(reviewer({}, {}))
            table[20] = ("/py", argv[:-1] + ["042"], 10, (3, 3), None)
            self.assertFalse(reviewer({}, {}))
            table[20] = matrix
            for error in (OSError, ValueError, IndexError, TypeError, self.api["Failure"]):
                with patch.dict(self.g, native_process=Mock(side_effect=error)):
                    self.assertFalse(reviewer({}, {}))

        child = ("/py", ["/py"], 31, (6, 6), None)
        broker = ("/lockf", ["/lockf"], 32, (5, 5), None)
        heavy_lock = os.path.realpath(self.api["__file__"])
        supervisor = ("/py", ["/py", *ISOLATED, "pycache_prefix=/nonexistent/heavy-lock-no-bytecode", heavy_lock], 10, (7, 7), None)
        table = {os.getpid(): child, 31: broker, 32: supervisor, 10: matrix}
        launches = {(os.getpid(), "--native-admission"): True, (10, "--native-matrix"): True}
        with patch.dict(self.g, fakes, native_process=lambda pid, descriptor=None: table[pid], native_launch=native_launch):
            self.assertTrue(reviewer({}, {}))  # admission -> broker -> supervisor -> matrix
            table[32] = ("/untrusted",) + supervisor[1:]
            self.assertFalse(reviewer({}, {}))
            table[32] = ("/py", ["/py", "-X"], 10, (7, 7), None)
            self.assertFalse(reviewer({}, {}))

    def test_a_matrix_script_is_identical_only_when_absolute_real_regular_and_byte_equal(self):
        same = self.api["same_script"]
        one, two, other = self.tmp / "one.py", self.tmp / "two.py", self.tmp / "other.py"
        one.write_text("a = 1\n")
        two.write_text("a = 1\n")
        other.write_text("a = 2\n")
        link = self.tmp / "link.py"
        link.symlink_to(one)
        big = self.tmp / "big.py"
        big.write_bytes(b"x" * (4 * 1024 * 1024 + 1))
        real = lambda path: str(Path(path).resolve())
        self.assertTrue(same(real(one), str(two)))
        self.assertFalse(same(real(one), str(other)))
        self.assertFalse(same("one.py", str(two)))
        self.assertFalse(same(str(link), str(two)))
        self.assertFalse(same(real(big), str(two)))
        self.assertFalse(same(real(one), real(big)))
        with self.assertRaises(OSError):
            same(real(one), str(self.tmp / "missing"))


class HeavyLockAdmissionPolicyTests(HeavyLockKernelCase):
    def test_wait_arguments_and_the_issuers_expected_slots_come_from_pinned_policy(self):
        wait, load_requested, expected = self.api["argument_wait"], self.api["load_requested"], self.api["expected_slots"]
        self.assertEqual(wait(["x"]), (None, ["x"]))
        self.assertEqual(wait(["--wait", "7", "x"]), (7, ["x"]))
        for args in (["--wait"], ["--wait", "x"], ["--wait", "-1", "x"], ["--wait", "٣", "x"]):
            self.assertEqual(wait(args), (None, []), args)
        argv = ["/py", *ISOLATED, "pycache", "script", "--native-admission", "--wait", "5", "--load", "go"]
        proof = (("c", argv, 1, (1, 1), None), None)
        home = self.tmp / "home"
        (home / ".config/director").mkdir(parents=True)
        (home / ".config/director/heavy-lock.json").write_text('{"slots": 4}')
        base = dict(native_launch=lambda *a: proof, load_project=lambda: {"wrapper": "w"}, is_reviewer=lambda runs, env, pid: False,
                    account_home=lambda: str(home))
        with patch.dict(self.g, base):
            self.assertEqual(expected(7), {"slot-1", "slot-2", "slot-3"})
            self.assertEqual(expected(7, require_load=True), {"slot-1", "slot-2", "slot-3"})
            with patch.dict(self.g, is_reviewer=lambda runs, env, pid: True):
                self.assertIsNone(expected(7))
            with patch.dict(self.g, load_project=lambda: {}):
                self.assertIsNone(expected(7))
                with self.assertRaisesRegex(self.api["Failure"], "no load grant"):
                    expected(7, require_load=True)
            with patch.dict(self.g, native_launch=lambda *a: None), self.assertRaisesRegex(self.api["Failure"], "issuer is unavailable"):
                expected(7)
        self.assertTrue(load_requested(["--load", "x"], {"wrapper": "w"}))
        self.assertFalse(load_requested(["--wait", "x", "--load"], {"wrapper": "w"}))
        self.assertTrue(os.path.isabs(self.api["account_home"]()))


class HeavyLockSupervisorTests(HeavyLockKernelCase):
    def test_a_supervised_entry_runs_the_broker_through_run_and_cleans_its_scratch_up(self):
        supervised = self.api["supervised"]
        seen = {}

        def run(command, environ, broker=False):
            seen.update(command=command, broker=broker, scratch=os.path.dirname(command[4]), exists=os.path.isdir(os.path.dirname(command[4])))
            return 5
        with patch.dict(self.g, run=run, broker_command=lambda witness, args, script=None: ["lockf", "-k", "-t", "0", witness] + list(args) + ([script] if script else [])):
            self.assertEqual(supervised(["a"], {}), 5)
            self.assertEqual((seen["broker"], seen["command"][5:], seen["exists"]), (True, ["a"], True))
            self.assertFalse(os.path.exists(seen["scratch"]))
            self.assertEqual(supervised(["a"], {}, "/m.py"), 5)
            self.assertEqual(seen["command"][5:], ["a", "/m.py"])
            self.assertTrue(all(signal.getsignal(n) is self.api["terminated"] for n in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)))
        with patch.dict(self.g, broker_command=Mock(side_effect=RuntimeError("no broker"))), self.assertRaises(RuntimeError):
            supervised(["a"], {})
        self.assertEqual(signal.pthread_sigmask(signal.SIG_BLOCK, []) & {signal.SIGINT, signal.SIGTERM}, set())


if __name__ == "__main__":
    unittest.main()
