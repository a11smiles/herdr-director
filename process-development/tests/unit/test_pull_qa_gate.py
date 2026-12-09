import subprocess
import unittest
from pathlib import Path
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

    def test_required_check_reports_its_verdict_for_the_assigned_revision(self):
        for code,passed in ((0,True),(1,False)):
            with self.subTest(exit_code=code):
                run=Mock(return_value=subprocess.CompletedProcess([],code,stdout="QA gate report"))
                result=review_qa_gate(self.binding,440,self.head,run=run)
                command=run.call_args.args[0]
                self.assertEqual(Path(command[0]).name,"qa-gate-check")
                self.assertEqual(command[1:],["--expected-head",self.head,"440","--no-delivery-check"])
                self.assertEqual(run.call_args.kwargs["cwd"],self.binding["root"])
                self.assertEqual(result,dict(required=True,passed=passed,report="QA gate report"))

    def test_failed_measurement_cannot_supply_an_independent_qa_verdict(self):
        run=Mock(return_value=subprocess.CompletedProcess([],2,stdout="tool unavailable"))
        with self.assertRaisesRegex(Refused,"could not measure QA gates"):
            review_qa_gate(self.binding,440,self.head,run=run)
