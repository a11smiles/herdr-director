import subprocess
import unittest
from unittest.mock import Mock

from kit.runtime.dispatch import Refused
from kit.runtime.pull_review import review_qa_gate


class PullQAGateTests(unittest.TestCase):
    binding = {"project":{"gate":{}}, "root":"/registered/project"}
    head = "a"*40

    def test_project_without_a_gate_does_not_dispatch_a_qa_check(self):
        run=Mock()
        self.assertEqual(review_qa_gate({"project":{}},440,self.head,run=run),{"required":False})
        run.assert_not_called()

    def test_failed_measurement_cannot_supply_an_independent_qa_verdict(self):
        run=Mock(return_value=subprocess.CompletedProcess([],2,stdout="tool unavailable"))
        with self.assertRaisesRegex(Refused,"could not measure QA gates"):
            review_qa_gate(self.binding,440,self.head,run=run)
