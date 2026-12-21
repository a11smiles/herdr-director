import json
import subprocess
import unittest
from unittest.mock import Mock

from kit.runtime.dispatch import Refused
from kit.runtime.pull_review import review_trunk


from launched import past_interpreter  # noqa: E402


class TrunkReviewTests(unittest.TestCase):
    binding={"root":"/project","project":{"review":{"noStackSince":"2026-01-01"}}}
    head="a"*40

    def test_projects_without_the_trunk_policy_do_not_launch_a_trunk_check(self):
        run=Mock()
        self.assertEqual(review_trunk({"project":{}},413,440,self.head,run=run),{"required":False})
        run.assert_not_called()

    def test_trunk_verdict_uses_the_assigned_task_pr_and_revision_and_refuses_another_revision(self):
        report=dict(task=413,pr=440,head=self.head)
        for code in (0,2,4):
            with self.subTest(code=code):
                run=Mock(return_value=subprocess.CompletedProcess([],code,json.dumps(dict(report,details="worker output"))))
                verdict=review_trunk(self.binding,413,440,self.head,run=run)
                self.assertEqual(verdict,dict(required=True,passed=code==0,exit=code,report=report))
                self.assertEqual(past_interpreter(run.call_args.args[0])[1:],["440","--task","413","--json"])

        # Success on a previous revision cannot satisfy the current trunk gate.
        report=dict(task=413,pr=440,head="b"*40)
        run=Mock(return_value=subprocess.CompletedProcess([],0,json.dumps(report)))
        with self.assertRaisesRegex(Refused,"another Task, PR or head"):
            review_trunk(self.binding,413,440,self.head,run=run)
