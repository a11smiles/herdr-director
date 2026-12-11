import json
import unittest
from subprocess import CompletedProcess
from unittest.mock import MagicMock, Mock, patch

from kit.runtime.build_checks import run_container, run_train_step
from kit.runtime.dispatch import Refused
from kit.runtime.worker import worker_argv


class TrainContainerResultTests(unittest.TestCase):
    identity = "a"*64
    image = "sha256:" + "b"*64

    def setUp(self):
        self.commands = []
        self.state = dict(Status="exited", Error="", OOMKilled=False, ExitCode=1)
        def run(argv, **kwargs):
            self.commands.append(argv)
            stdout = {"create": self.identity, "logs": b"test failed"}.get(argv[1], "")
            return CompletedProcess(argv, 0, stdout=stdout)
        waiter = MagicMock(returncode=0)
        waiter.poll.return_value = 0
        waiter.communicate.return_value = ("1", "")
        process = MagicMock()
        process.__enter__.return_value = waiter
        for name, replacement in [
            ("run", run), ("Popen", Mock(return_value=process)),
            ("check_output", lambda *args, **kwargs: json.dumps(self.state).encode()),
        ]:
            mocked = patch("kit.runtime.build_checks.subprocess."+name, new=replacement)
            mocked.start()
            self.addCleanup(mocked.stop)

    def build(self):
        command = ["verify"]
        return run_container(worker_argv(self.image, command), self.image, command)

    def test_a_normal_failed_build_returns_the_recorded_exit_code_and_log_then_removes_the_container(self):
        self.assertEqual(self.build(), (1, b"test failed"))
        self.assertEqual(self.commands[-1], ["docker", "rm", "--force", "--volumes", self.identity])

    def test_a_memory_killed_build_cannot_report_an_ordinary_test_result(self):
        self.state["OOMKilled"] = True
        with self.assertRaisesRegex(Refused, "normal command exit"):
            self.build()
        self.assertEqual(self.commands[-1], ["docker", "rm", "--force", "--volumes", self.identity])

    def test_stopping_the_director_after_container_creation_prevents_start_and_cleans_the_container(self):
        with self.assertRaisesRegex(Refused, "Director stopped"):
            run_train_step(Mock(side_effect=["launch-one", False]), self.build)
        self.assertEqual([cmd[1] for cmd in self.commands], ["create", "rm"])
        self.assertEqual(self.commands[-1][-1], self.identity)
