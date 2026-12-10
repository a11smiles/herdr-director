"""promotion_matrix.run_native_matrix, copy_native_archive refusals and hosted scanning inventory."""
import json
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from kit.runtime import promotion_matrix as pm
from kit.runtime.dispatch import Refused


class NativeRunTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.job = Path(folder.name)
        self.kit = self.job / "process"
        self.launched = []

    def popen(self, outcome):
        test = self

        class Child:
            pid = 4242

            def __init__(self, command, **options):
                test.launched.append((command, options))
                options["stdout"].write(b"native log")

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def wait(self, timeout=None):
                if isinstance(outcome, BaseException):
                    if timeout == 10 and test.second:
                        raise test.second
                    raise outcome
                return outcome
        return Child

    def run_matrix(self, outcome, platform="darwin", second=None):
        self.second = second
        with patch.object(pm.sys, "platform", platform), \
                patch.object(pm, "export_worker_payload", side_effect=lambda src, dest: Path(dest).mkdir() or Path(dest)), \
                patch.object(pm.subprocess, "Popen", self.popen(outcome)), patch.object(pm.os, "killpg") as kill, \
                patch.dict(pm.os.environ, {"DOCKER_HOST": "unix:///run/docker.sock"}):
            try:
                return pm.run_native_matrix(self.job, ("o/r", "sha256:" + "1" * 64), dict(matrix=[]), ["--rows", "unit"]), kill
            except BaseException as error:
                return error, kill

    def test_the_isolated_job_is_prepared_launched_in_its_own_session_and_returns_its_exit_and_log(self):
        (code, log), kill = self.run_matrix(1)
        self.assertEqual((code, log), (1, b"native log"))
        kill.assert_not_called()
        command, options = self.launched[0]
        self.assertEqual(command[:3], [self.kit / "scripts/test-slot", "--same-group", sys.executable])
        self.assertEqual(command[-5:], [self.job, "o/r", "sha256:" + "1" * 64, "--rows", "unit"])
        self.assertTrue(options["start_new_session"])
        self.assertEqual(options["env"]["DOCKER_HOST"], "unix:///run/docker.sock")
        self.assertEqual(options["env"]["PROCESS_PROJECT_ROOT"], str(self.job / "registration"))
        self.assertEqual(json.loads((self.job / "registration/.process/project.json").read_text()), dict(matrix=[]))
        for name in ("exectmp", "home", "tools"):
            self.assertEqual((self.job / name).stat().st_mode & 0o777, 0o700)
        found, _ = self.run_matrix(0, platform="linux")
        self.assertIsInstance(found, Refused)
        self.assertIn("requires macOS", str(found))

    def test_an_interrupted_wait_terminates_the_whole_job_session_and_reraises(self):
        self.job = self.job / "a"
        self.job.mkdir()
        error, kill = self.run_matrix(KeyboardInterrupt())
        self.assertIsInstance(error, KeyboardInterrupt)
        kill.assert_called_once_with(4242, signal.SIGTERM)
        self.job = self.job.parent / "b"
        self.job.mkdir()
        error, kill = self.run_matrix(KeyboardInterrupt(), second=subprocess.TimeoutExpired("x", 10))
        self.assertIsInstance(error, KeyboardInterrupt)
        self.assertEqual([c.args[1] for c in kill.call_args_list], [signal.SIGTERM, signal.SIGKILL])
        self.job = self.job.parent / "c"
        self.job.mkdir()
        error, kill = self.run_matrix(KeyboardInterrupt(), second=ProcessLookupError())
        self.assertIsInstance(error, KeyboardInterrupt)
        self.assertEqual(kill.call_count, 1)


class CopyArchiveRefusalTests(unittest.TestCase):
    def copy(self, created, waits):
        process = Mock()
        with tempfile.TemporaryDirectory() as folder:
            destination = Path(folder) / "archive"
            def wait(timeout):
                step = waits.pop(0)
                if isinstance(step, BaseException):
                    destination.write_bytes(destination.read_bytes() + b"+" if destination.exists() else b"+")
                    raise step
                return step
            process.wait.side_effect = wait
            with patch.object(pm.subprocess, "run", return_value=created) as docker, \
                    patch.object(pm.subprocess, "Popen") as launch:
                launch.return_value.__enter__.return_value = process
                try:
                    pm.copy_native_archive("sha256:" + "1" * 64, destination)
                except Refused as error:
                    return error, process, docker
                return None, process, docker

    def test_an_unavailable_image_a_failed_copy_or_a_two_hour_transfer_is_refused_and_the_container_removed(self):
        for created in (subprocess.CompletedProcess([], 1, "a" * 64, ""), subprocess.CompletedProcess([], 0, "not-an-id", "")):
            error, _, docker = self.copy(created, [])
            self.assertIn("commissioned isolated executor image", str(error))
            docker.assert_called_once()
        good = subprocess.CompletedProcess([], 0, "a" * 64, "")
        error, process, docker = self.copy(good, [1])
        self.assertIn("lacks its dependency archive", str(error))
        self.assertEqual(docker.call_args.args[0][:2], ["docker", "rm"])
        slow = [subprocess.TimeoutExpired("cp", 600)] * 12
        error, process, docker = self.copy(good, slow)
        self.assertIn("exceeded two hours", str(error))
        process.kill.assert_called_once()
        self.assertEqual(docker.call_args.args[0][:2], ["docker", "rm"])


class ScanningInventoryTests(unittest.TestCase):
    def test_an_unavailable_or_empty_hosted_check_inventory_is_refused(self):
        train = dict(pr=12, base="b" * 40, head="a" * 40)
        identity = dict(headRefOid=train["head"], baseRefOid=train["base"], headRepository=dict(nameWithOwner="Example/Repo"))
        for name, reply in (("exit", Mock(returncode=4, stdout="x")), ("empty", Mock(returncode=0, stdout=" \n"))):
            with self.subTest(name), self.assertRaisesRegex(Refused, "inventory is unavailable"):
                pm.scanning_receipt("example/repo", train, read=Mock(return_value=identity), run=Mock(return_value=reply))
        pending = pm.scanning_receipt("example/repo", train, read=Mock(return_value=identity),
                                      run=Mock(return_value=Mock(returncode=8, stdout="Analyze\tpending\n")))
        self.assertEqual(pending["exit"], 8)
        other = dict(identity, headRepository=None)
        with self.assertRaisesRegex(Refused, "different train revision"):
            pm.scanning_receipt("example/repo", train, read=Mock(return_value=other), run=Mock())
