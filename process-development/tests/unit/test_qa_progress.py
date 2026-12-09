import json
import subprocess
import tempfile
import unittest
from unittest.mock import Mock

from kit.runtime.qa_progress import command_state
from kit.runtime.worker_receipts import action_area


class QaCommandStateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.cfg = dict(checkoutRoot=temp.name, project="example/glory", workerImage="image")
        self.receipt = "a" * 64
        self.container = "b" * 64
        self.subject = dict(container=self.container, pid=413, run="12345678-1234-1234-1234-123456789abc")
        self.area = action_area(self.cfg, self.receipt)
        (self.area / "outbox").mkdir(parents=True)

    def test_an_unobserved_command_stays_unknown_without_contacting_docker(self):
        run = Mock(side_effect=AssertionError("no QA report exists"))
        self.assertEqual(command_state(self.cfg, self.receipt, run=run), {"state": "unknown"})

    def test_running_requires_a_matching_command_in_the_granted_container(self):
        report = dict(receipt=self.receipt, state="running", pid=self.subject["pid"], run=self.subject["run"])
        (self.area / "outbox" / f"test-{report['run']}.json").write_text(json.dumps(report))
        info = dict(Id=self.container, Image="image", State=dict(Running=True),
                    Mounts=[dict(Destination="/run/process-grant", Source=str(self.area / "grant"), RW=False)])
        run = Mock(side_effect=[Mock(stdout=self.container), Mock(stdout=json.dumps([info])), Mock(stdout="live")])
        self.assertEqual(command_state(self.cfg, self.receipt, run=run), dict(state="running", **self.subject))
        self.assertEqual(run.call_args.args[0][-3:], ["413", report["run"], self.receipt])

    def test_container_removed_during_inspection_is_confirmed_before_reporting_exit(self):
        for readback, expected in [("", dict(state="exited", **self.subject)), ("c"*64, dict(state="unknown"))]:
            with self.subTest(readback=readback):
                run = Mock(side_effect=[Mock(stdout=self.container), subprocess.CalledProcessError(1, "docker inspect"),
                                        Mock(stdout=readback)])
                self.assertEqual(command_state(self.cfg, self.receipt, self.subject, run=run), expected)
                self.assertEqual(run.call_args_list[0], run.call_args_list[-1])
