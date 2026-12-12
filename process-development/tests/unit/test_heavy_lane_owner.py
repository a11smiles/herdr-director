import io
import os
import pwd
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from test_heavy_lane_ledger import RunCase

WRAPPER_FLAGS = ["-I", "-B", "-X"]


class HeavyLaneOwnerTests(RunCase):
    def process(self, script, interpreter="/py", parent=20, lifetime=(5, 6)):
        argv = [interpreter, *WRAPPER_FLAGS, "pycache_prefix=/nonexistent/c", script]
        return (interpreter, argv, parent, lifetime, None)

    def fake_lock(self, **kwargs):
        lock = SimpleNamespace(Failure=ValueError, trusted_interpreters=lambda executable: {"/py"},
                               native_launch=Mock(return_value=None), native_process=Mock(), native_process_info=Mock(),
                               ADMISSION="--native-admission", __file__=str(self.kit / "scripts/heavy-lock.py"))
        lock.__dict__.update(kwargs)
        return lock

    def test_session_binaries_are_files_of_the_account_or_codex_install_and_scripts_are_exact(self):
        lane = self.api
        home = self.root / "home"
        versions = home / ".local/share/claude/versions"
        versions.mkdir(parents=True)
        (versions / "2.0").write_text("")
        codex = self.root / "codex/1.2/bin"
        codex.mkdir(parents=True)
        (codex / "codex").write_text("")
        (self.root / "elsewhere").write_text("")
        (versions / "nested").mkdir()
        (versions / "nested/x").write_text("")
        with patch.dict(self.g, CODEX_ROOT=str(self.root / "codex")):
            for path, expected in ((versions / "2.0", True), (codex / "codex", True), (self.root / "elsewhere", False),
                                   (versions / "nested/x", False)):
                with self.subTest(path=path.name):
                    self.assertEqual(lane["session_binary"](str(path), str(home)), expected)
        for platform, expected in (("darwin", True), ("linux", False)):
            with self.subTest(platform=platform), patch.dict(self.g, CODEX_ROOT=None, CODEX_ROOTS={"darwin": (str(self.root / "codex"),)}), \
                    patch.object(lane["sys"], "platform", platform):
                self.assertEqual(lane["session_binary"](str(codex / "codex"), str(home)), expected)
        system = self.root / "usr/bin"
        system.mkdir(parents=True)
        (system / "codex").write_text("")
        os.chmod(system / "codex", 0o755)
        for protected, expected in ((True, True), (False, False)):
            with self.subTest(protected=protected), patch.dict(self.g, CODEX_ROOT=[], system_protected=lambda path: protected), \
                    patch.dict(os.environ, {"PATH": str(system)}), patch.object(lane["sys"], "platform", "linux"):
                self.assertEqual(lane["session_binary"](str(system / "codex"), str(home)), expected)
                self.assertFalse(lane["session_binary"](str(system / "other"), str(home)))
        self.assertFalse(lane["system_protected"](str(self.root)))  # the test's own folder belongs to this account
        self.assertFalse(lane["system_protected"](str(self.root / "missing")))
        scripts = lane["trusted_scripts"]()
        self.assertIn(os.path.realpath(str(self.kit / "scripts/heavy_lane.py")), scripts)
        self.assertIn(os.path.realpath(str(self.kit / "scripts/test_slot.py")), scripts)
        wrapper = os.path.realpath(str(self.kit / "scripts/heavy_lane.py"))
        lock = self.fake_lock()
        self.assertTrue(lane["runs_script"](lock, self.process(wrapper), "heavy_lane.py"))
        self.assertFalse(lane["runs_script"](lock, self.process(wrapper), "test_slot.py"))
        self.assertFalse(lane["runs_script"](lock, self.process("/elsewhere/heavy_lane.py"), "heavy_lane.py"))
        self.assertFalse(lane["runs_script"](lock, self.process("heavy_lane.py"), "heavy_lane.py"))
        self.assertFalse(lane["runs_script"](lock, self.process(wrapper, interpreter="/other"), "heavy_lane.py"))
        bad = ("/py", ["/py", "-I", "-B", "-X", "pycache_prefix=/tmp/x", wrapper], 1, 1, None)
        self.assertFalse(lane["runs_script"](lock, bad, "heavy_lane.py"))
        self.assertFalse(lane["runs_script"](lock, ("/py", ["/py"], 1, 1, None), "heavy_lane.py"))
        self.assertEqual(lane["account_home"](), pwd.getpwuid(os.getuid()).pw_dir)

    def test_the_session_is_the_nearest_session_binary_above_a_process_and_inspection_errors_mean_none(self):
        lane = self.api
        table = {10: ("/bin/worker", [], 9, (1, 1), None), 9: ("/bin/shell", [], 8, (1, 1), None),
                 8: ("/sessions/claude", [], 1, (4, 2), None)}
        lock = self.fake_lock(native_process=lambda pid: table[pid], native_process_info=lambda pid: (table[pid][2], 1, False))
        with patch.dict(self.g, session_binary=lambda executable, home: executable.startswith("/sessions")):
            self.assertEqual(lane["session_of"](10, "/h", lock), (8, [4, 2], "/sessions/claude"))
            table[8] = ("/sessions/claude", [], 1, 77, None)
            self.assertEqual(lane["session_of"](10, "/h", lock), (8, [77], "/sessions/claude"))
            table[8] = ("/bin/other", [], 1, 77, None)
            self.assertIsNone(lane["session_of"](10, "/h", lock))
            with patch.dict(self.g, lock_module=lambda: lock):
                table[8] = ("/sessions/claude", [], 1, 77, None)
                self.assertEqual(lane["kernel_owner"](10, "/h"), (8, [77], "/sessions/claude"))
                lock.native_process = Mock(side_effect=OSError)
                self.assertIsNone(lane["kernel_owner"](10, "/h"))
                lock.native_process = Mock(side_effect=ValueError)
                self.assertIsNone(lane["kernel_owner"](10))
            with patch.dict(self.g, lock_module=lambda: None):
                self.assertIsNone(lane["kernel_owner"](10, "/h"))

    def test_start_time_is_read_natively_and_a_zombie_or_unreadable_process_has_none(self):
        lane = self.api
        lock = self.fake_lock(native_process_info=Mock(return_value=(1, (5, 6), False)))
        with patch.dict(self.g, lock_module=lambda: lock):
            self.assertEqual(lane["start_time"](9), [5, 6])
            lock.native_process_info.return_value = (1, 12345, False)
            self.assertEqual(lane["start_time"](9), [12345])
            lock.native_process_info.return_value = (1, 12345, True)
            self.assertIsNone(lane["start_time"](9))
            for error in (OSError, ValueError, IndexError, TypeError, OverflowError):
                lock.native_process_info = Mock(side_effect=error)
                self.assertIsNone(lane["start_time"](9))
        with patch.dict(self.g, lock_module=lambda: None):
            self.assertIsNone(lane["start_time"](9))
        self.assertIsNotNone(lane["start_time"](os.getpid()))

    def test_a_launcher_is_an_admission_directly_or_through_a_linux_keeper_holding_the_childs_pidfd(self):
        lane = self.api
        lock = self.fake_lock(native_launch=Mock(return_value=("c", "p")), __file__=str(self.kit / "scripts/heavy-lock.py"))
        self.assertTrue(lane["admission"](lock, 5))
        lock.native_launch.assert_called_with(5, os.path.realpath(lock.__file__), "--native-admission", "heavy-lock")
        lock.native_launch.return_value = None
        self.assertFalse(lane["admission"](lock, 5))
        with patch.dict(self.g, admission=lambda lock, pid: pid == 7):
            self.assertEqual(lane["launcher_admission"](lock, 7, 8), 7)
            with patch("sys.platform", "darwin"):
                self.assertIsNone(lane["launcher_admission"](lock, 6, 8))
            keeper = ("/k", [], 7, (1, 1), None)
            self.pidfd_cases(lane, lock, keeper)

    def pidfd_cases(self, lane, lock, keeper):
        issuer = ("/k", [], 1, (1, 1), None)
        listing = {"3": "anon_inode:[pidfd]", "4": "socket:[1]"}
        lock.native_process = Mock(side_effect=lambda pid: keeper if pid == 6 else issuer)
        info_lifetime = {"value": (7, (1, 1))}
        lock.native_process_info = Mock(side_effect=lambda pid: (info_lifetime["value"][0], info_lifetime["value"][1], False))

        def run(child_pid=8, sid=(6, 6, 6), pgid=8, readlink=None, text=None, parent_admission=7):
            files = {"/proc/6/fdinfo/3": text or "pos:\t0\nPid:\t%d\n" % child_pid}
            def opener(path, *a, **k):
                if path not in files:
                    raise FileNotFoundError(path)
                return io.StringIO(files[path])
            with patch.dict(self.g, admission=lambda lock, pid: pid == parent_admission), patch("os.getsid", side_effect=lambda pid: {6: sid[0], 8: sid[2]}[pid]), \
                    patch("os.getpgid", return_value=pgid), patch("os.listdir", return_value=["4", "3"]), \
                    patch("os.readlink", side_effect=readlink or (lambda path: listing[os.path.basename(path)])), \
                    patch("builtins.open", opener), patch("sys.platform", "linux"):
                return lane["launcher_admission"](lock, 6, 8)
        self.assertEqual(run(), 7)
        self.assertIsNone(run(child_pid=9))
        self.assertIsNone(run(parent_admission=0))
        self.assertIsNone(run(pgid=3))
        self.assertIsNone(run(sid=(2, 2, 2)))
        self.assertIsNone(run(readlink=lambda path: (_ for _ in ()).throw(FileNotFoundError(path))))
        info_lifetime["value"] = (1, (1, 1))
        self.assertIsNone(run())
        info_lifetime["value"] = (7, (1, 1))
        lock.native_process = Mock(side_effect=lambda pid: keeper if pid == 6 else ("/other", [], 1, (1, 1), None))
        self.assertIsNone(run())

    def test_run_owner_refuses_every_shape_that_is_not_admission_wrapper_or_slot_wrapper(self):
        lane = self.api
        wrapper = os.path.realpath(str(self.kit / "scripts/heavy_lane.py"))
        lock = self.fake_lock(native_process_info=Mock(return_value=(31, 1, False)))
        proc = {31: self.process(wrapper, parent=29), 29: self.process("slot", parent=20)}
        lock.native_process = lambda pid: proc[pid]
        runs = {"heavy_lane.py": True, "test_slot.py": True}
        launchers = {}
        functions = dict(lock_module=lambda: lock, runs_script=lambda lk, p, name: runs[name] and (p is proc[31] or name == "test_slot.py"),
                         launcher_admission=lambda lk, launcher, child: launchers.get((launcher, child)),
                         session_of=lambda pid, home, lk: ("owner", pid))
        with patch.dict(self.g, functions), patch("os.getpgid", return_value=45):
            launchers.clear()
            self.assertIsNone(lane["run_owner"](45, "/h"))  # neither a direct admission nor a test-slot one
            launchers[(20, 29)] = 10
            self.assertEqual(lane["run_owner"](45, "/h"), ("owner", 10))
            runs["test_slot.py"] = False
            self.assertIsNone(lane["run_owner"](45, "/h"))
            runs["heavy_lane.py"] = False
            self.assertIsNone(lane["run_owner"](45, "/h"))
            runs.update({"heavy_lane.py": True, "test_slot.py": True})
            launchers[(29, 31)] = 29
            self.assertEqual(lane["run_owner"](45, "/h"), ("owner", 29))
            lock.native_process_info = Mock(side_effect=OSError)
            self.assertIsNone(lane["run_owner"](45, "/h"))
        with patch.dict(self.g, functions), patch("os.getpgid", return_value=46):
            self.assertIsNone(lane["run_owner"](45, "/h"))  # not its own group's leader
        with patch.dict(self.g, functions, lock_module=lambda: None):
            self.assertIsNone(lane["run_owner"](45, "/h"))
        with patch.dict(self.g, functions, account_home=lambda: "/acct"), patch("os.getpgid", return_value=45):
            launchers[(29, 31)] = 29
            lock.native_process_info = Mock(return_value=(31, 1, False))
            self.assertEqual(lane["run_owner"](45), ("owner", 29))


if __name__ == "__main__":
    unittest.main()
