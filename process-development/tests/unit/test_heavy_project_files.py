import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from kit.runtime.registration import install_tool_protections
from kit.runtime.config import Refused


class HeavyProjectFilesTests(unittest.TestCase):
    def test_stop_after_the_status_read_preserves_the_exit_and_following_report(self):
        import signal
        scripts = Path(__file__).resolve().parents[2] / "kit/scripts"
        kept = runpy.run_path(str(scripts / "heavy-lock.py"))["KeptCommand"]
        reader, writer = os.pipe()
        os.write(writer,b"S17\nK\n")
        os.close(writer)
        def stop(*_):
            raise InterruptedError("stop")
        previous=signal.signal(signal.SIGTERM,stop)
        self.addCleanup(signal.signal,signal.SIGTERM,previous)
        with os.fdopen(reader,"rb") as source:
            keeper=Mock()
            proc=kept(keeper,42,source)
            read=proc.line
            def interrupted(timeout=None):
                result=read(timeout)
                os.kill(os.getpid(),signal.SIGTERM)
                return result
            with patch.object(proc,"line",side_effect=interrupted),self.assertRaises(InterruptedError):
                proc.wait()
            self.assertEqual(proc.wait(0.1),17)
            self.assertEqual(proc.line(),b"K")
            keeper.wait.assert_not_called()

    def test_foreign_uid_never_discards_a_measured_workload_session(self):
        import struct
        scripts = Path(__file__).resolve().parents[2] / "kit/scripts"
        inspect = runpy.run_path(str(scripts / "heavy-lock.py"))["inspect_process"]
        record = bytearray(648)
        struct.pack_into("qi", record, 0, 57, 8)
        struct.pack_into("i", record, 40, 101)
        for offset in (392, 396, 420):
            struct.pack_into("I", record, offset, 9001)
        struct.pack_into("i", record, 564, 77)
        denied = Mock(side_effect=PermissionError())
        with patch.dict(inspect.__globals__, kernel_sysctl=denied, snapshot_records=lambda _: record):
            with patch("os.getsid", return_value=42):
                self.assertEqual(inspect(101), (42, (57, 8)))
            with patch("os.getsid", side_effect=[PermissionError(), 42]), patch("os.getpgid", return_value=77):
                self.assertEqual(inspect(101), (42, (57, 8)))
            with patch("os.getsid", side_effect=PermissionError()), self.assertRaises(PermissionError):
                inspect(101)
            with patch("os.getsid", side_effect=[PermissionError(), ProcessLookupError()]), self.assertRaises(PermissionError):
                inspect(101)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux keeper admission")
    def test_pidfd_failure_cannot_start_the_payload(self):
        import errno
        import time
        scripts = Path(__file__).resolve().parents[2] / "kit/scripts"
        keep = runpy.run_path(str(scripts / "heavy-lock.py"))["keep_session"]
        reader, writer = os.pipe()
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "command-started"
            def refuse(_):
                time.sleep(0.25)
                raise OSError(errno.ENOTSUP, "unavailable")
            keeper = os.fork()
            if not keeper:
                os.close(reader)
                with patch("os.pidfd_open", side_effect=refuse):
                    os._exit(keep([str(writer), "", "--", "/bin/sh", "-c", 'touch "$1"', "_", str(marker)]))
            os.close(writer)
            with os.fdopen(reader, "rb") as channel:
                reports = channel.read()
            self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(keeper, 0)[1]), 127)
            self.assertFalse(marker.exists())
            self.assertEqual(reports, b"E%d\n" % errno.ENOTSUP)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux pidfd identity")
    def test_linux_keeper_authenticates_only_the_child_its_pidfd_names(self):
        scripts = Path(__file__).resolve().parents[2] / "kit/scripts"
        lock = SimpleNamespace(**runpy.run_path(str(scripts / "heavy-lock.py")))
        verify = runpy.run_path(str(scripts / "heavy_lane.py"))["launcher_admission"]
        admission = os.getpid()
        ready, writer = os.pipe()
        channel, stop = os.pipe()
        keeper = os.fork()
        if keeper == 0:
            try:
                os.close(ready)
                os.close(stop)
                os.setsid()
                children = []
                for _ in range(2):
                    child = os.fork()
                    if child == 0:
                        os.close(writer)
                        os.read(channel, 1)
                        os._exit(0)
                    os.setpgid(child, child)
                    children.append(child)
                handle = os.pidfd_open(children[0])
                os.write(writer, ("%d %d" % tuple(children)).encode())
                os.close(writer)
                for child in children:
                    os.waitpid(child, 0)
                os.close(handle)
                os._exit(0)
            except BaseException:
                os._exit(1)
        os.close(writer)
        os.close(channel)
        try:
            child, other = map(int, os.read(ready, 128).split())
            with patch.dict(verify.__globals__, admission=lambda _, pid: pid == admission):
                self.assertEqual(verify(lock, keeper, child), admission)
                self.assertIsNone(verify(lock, keeper, other))
        finally:
            os.close(ready)
            os.close(stop)
            self.assertEqual(os.waitpid(keeper, 0)[1], 0)

    def test_owner_follows_inline_and_test_slot_launchers_to_the_exact_admission(self):
        scripts = Path(__file__).resolve().parents[2] / "kit/scripts"
        route = runpy.run_path(str(scripts / "heavy_lane.py"))["run_owner"]
        lock = Mock()
        lock.Failure = ValueError
        lock.native_process_info.return_value = (31, 1, False)
        for slot in (True, False):
            with self.subTest(slot=slot):
                parents = {31: ("wrapper", [], 29 if slot else 20), 29: ("slot", [], 20)}
                lock.native_process.side_effect = parents.__getitem__
                verified = Mock(side_effect=lambda _, parent, child: 10 if (parent, child) ==
                                (20, 29 if slot else 31) else None)
                functions = dict(lock_module=lambda: lock, launcher_admission=verified,
                                 runs_script=lambda _, proc, want: proc[0] == ("slot" if want == "test_slot.py" else "wrapper"),
                                 session_of=lambda pid, *_: pid)
                with patch.dict(route.__globals__, functions), patch("os.getpgid", return_value=45):
                    self.assertEqual(route(45, "/test"), 10)

    def test_cancel_reports_group_disappearance_without_waiting_for_an_unrelated_reap(self):
        scripts = Path(__file__).resolve().parents[2] / "kit/scripts"
        loop = runpy.run_path(str(scripts / "heavy-lock.py"))["reap_until_empty"]
        wait = Mock(side_effect=[(42, 0), (0, 0), ChildProcessError()])
        report = Mock()
        with patch.dict(loop.__globals__, group_gone=Mock(side_effect=[False, True])):
            loop(wait, report, 42)
        self.assertEqual([call.args for call in report.call_args_list], [(42, 0), (0, 0)])
        self.assertEqual([call.args[1] for call in wait.call_args_list], [0, os.WNOHANG, 0])

    def test_native_wrapper_holds_the_slot_after_its_process_is_killed(self):
        scripts = Path(__file__).resolve().parents[2] / "kit/scripts"
        with tempfile.TemporaryDirectory() as directory:
            kit = Path(directory) / ".process"
            runner = kit / "scripts/tests/run_heavy_lock.py"
            runner.parent.mkdir(parents=True)
            (kit / "project.json").write_text(json.dumps({"heavyRuns": {"wrapper": "tools/heavy-lane.sh"}}))
            for name in ("heavy-lock", "heavy-lock.py", "tests/run_heavy_lock.py"):
                shutil.copy2(scripts / name, kit / "scripts" / name)
            result = subprocess.run([sys.executable, "-IB", str(runner), "WrapperKilledTests"],
                                    cwd=directory, capture_output=True, text=True, timeout=140)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_authorized_project_can_supervise_the_outer_entry_once(self):
        scripts = Path(__file__).resolve().parents[2] / "kit/scripts"
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"PROCESS_PROJECT_ROOT": directory}):
            main = runpy.run_path(str(scripts / "heavy_lane.py"))["main"]
        supervise = Mock(return_value=17)
        admit = Mock(side_effect=SystemExit(47))
        functions = dict(ERROR=None, SKIPPED=[], heavy=lambda args: True, suite_refusal=lambda *args: None,
                         protection_refusal=lambda: None, check_tools=lambda: None, holds_lock=lambda: False,
                         hook=lambda name: supervise if name == "supervise_entry" else None, through_lock=admit)
        with patch.dict(main.__globals__, functions):
            self.assertEqual(main(["test-command"], lock=True, project_entry=True), 17)
            with self.assertRaises(SystemExit) as stop:
                main(["test-command"], lock=True)
            self.assertEqual(stop.exception.code, 47)
        supervise.assert_called_once_with(["test-command"])
        admit.assert_called_once()

    def test_registered_worker_paths_require_kernel_readonly_flags(self):
        from kit.runtime.instruction_sources import protected_files
        from kit.runtime.workspace import mount_checkout
        source = Path(__file__).resolve().parents[2] / "kit/scripts/heavy_lane.py"
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            callback = project / "tools/callback.py"
            callback.parent.mkdir()
            callback.touch()
            rules = {"instructionSources":{"rules":{"protectedPaths":{"value":["./tools/callback.py"]}}}}
            args = mount_checkout(["docker","run","image"], "image", project, writable=True,
                                  protected=protected_files(rules))
            self.assertIn(f"type=bind,source={callback},target=/workspace/tools/callback.py,readonly", args)
            with patch.dict(os.environ, {"PROCESS_PROJECT_ROOT": str(project)}):
                fn = runpy.run_path(str(source))["readonly_worker_files"]
            with patch.dict(fn.__globals__, {"SCRIPT_FOLDER":"/run/process-kit/scripts", "KIT":"/workspace/.process",
                             "SCRIPT":"tools/callback.py", "COMMANDS":(), "WRITE_PROTECTED":["./tools/callback.py"],
                             "EXTRA_PROTECTED":()}):
                with patch("os.statvfs", return_value=SimpleNamespace(f_flag=os.ST_RDONLY)):
                    self.assertTrue(fn())
                with patch("os.statvfs", side_effect=lambda path: SimpleNamespace(
                        f_flag=0 if path.endswith("callback.py") else os.ST_RDONLY)):
                    self.assertFalse(fn())

    def test_all_consumers_resolve_the_same_installed_wrapper_or_explicit_override(self):
        scripts = Path(__file__).resolve().parents[2] / "kit/scripts"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            project_file = root / ".process/project.json"
            project_file.parent.mkdir()
            lock = runpy.run_path(str(scripts / "heavy-lock.py"))["load_project"]
            rows = runpy.run_path(str(scripts / "row-runner.py"))["read_project"]
            split = runpy.run_path(str(scripts / "suite-split.py"))["read_project"]
            with patch.dict(lock.__globals__, {"project_root": lambda: str(root)}):
                for runs, expected in (({"commands":[["bash","tools/check.sh"]]}, str(scripts / "heavy-lane.sh")),
                                       ({"wrapper": "tools/custom.sh"}, "tools/custom.sh")):
                    project_file.write_text(json.dumps({"heavyRuns": runs}))
                    self.assertEqual(lock(str(project_file))["wrapper"], expected)
                    self.assertEqual(rows(str(root))["heavyRuns"]["wrapper"], expected)
                    self.assertEqual(split(str(root))["heavyRuns"]["wrapper"], expected)
                project_file.write_text("{}")
                self.assertNotIn("wrapper", lock(str(project_file)))
                self.assertNotIn("heavyRuns", rows(str(root)))
                self.assertNotIn("heavyRuns", split(str(root)))
                project_file.write_text('{"heavyRuns":{"slots":3}}')
                self.assertNotIn("wrapper", lock(str(project_file)))
                self.assertNotIn("wrapper", rows(str(root))["heavyRuns"])
                self.assertNotIn("wrapper", split(str(root))["heavyRuns"])

    def test_relocated_callback_requires_protected_local_settings_and_exact_file_rules(self):
        source = Path(__file__).resolve().parents[2] / "kit/scripts/heavy_lane.py"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            kit = root / ".process"
            kit.mkdir()
            (root / "tools").mkdir()
            callback = root / "tools/callback.py"
            callback.write_text("MARKER = 47\n")
            command = root / "tools/task.sh"
            command.touch()
            conf = {"heavyRuns": {"projectScript": "tools/callback.py", "commands": [["bash", "tools/task.sh"]]}}
            settings = root / ".claude/settings.json"
            settings.parent.mkdir()
            local = settings.with_name("settings.local.json")
            local.write_text('{"custom": true}')
            with patch.dict("os.environ", {"PROCESS_PROJECT_ROOT": str(root)}):
                api = runpy.run_path(str(source))
            scope = api["protection_refusal"].__globals__
            scope.update(KIT=str(kit), SCRIPT="tools/callback.py", COMMANDS=conf["heavyRuns"]["commands"],
                         WRITE_PROTECTED=[], EXTRA_PROTECTED=[])
            pairs = api["required"]()
            base = {"sandbox": {"enabled": True, "failIfUnavailable": True, "filesystem": {
                "denyWrite": [entry for entry, _ in pairs]}}, "permissions": {"deny": [rule for _,rule in pairs]}}
            settings.write_text(json.dumps(base))
            self.assertTrue(install_tool_protections(root, conf))
            previous = local.read_bytes()
            self.assertTrue(json.loads(previous)["custom"])
            self.assertFalse(install_tool_protections(root, conf))
            self.assertEqual(previous, local.read_bytes())
            self.assertIn("tools/callback.py", api["protection_refusal"]())
            base["sandbox"]["filesystem"]["denyWrite"].append("./.claude/settings.local.json")
            base["permissions"]["deny"].append("Edit(/.claude/settings.local.json)")
            settings.write_text(json.dumps(base))
            self.assertIsNone(api["protection_refusal"]())
            self.assertEqual(api["load_hooks"](api["script_name"]("tools/callback.py"))["MARKER"], 47)
            callback.unlink()
            callback.symlink_to(command)
            with self.assertRaises(api["Failure"]):
                api["load_hooks"]("tools/callback.py")
            with self.assertRaises(Refused):
                install_tool_protections(root, conf)
