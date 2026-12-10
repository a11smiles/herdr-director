import unittest

from kit.runtime.dispatch import Refused
from kit.runtime.reviewer_launch import verify_existing_qa


class ExistingPrQaVerdictTests(unittest.TestCase):
    def setUp(self):
        self.action = dict(issue=413, existingPr=440, inputHead="a"*40, criteria=["Show the saved value"])
        self.row = dict(criterion="Show the saved value", result="unverified", evidence="The required check did not run")
        self.report = dict(issue=413, pr=440, head="a"*40, criteria=[self.row])

    def test_unverified_criterion_requires_revision(self):
        self.assertEqual(verify_existing_qa(self.action, self.report, "revision-required"),"recheck")
        with self.assertRaises(Refused):
            verify_existing_qa(self.action, self.report, "approved")

    def test_passing_label_without_evidence_cannot_approve_an_existing_pr(self):
        self.row.update(result="passed", evidence=" ")
        with self.assertRaises(Refused):
            verify_existing_qa(self.action, self.report, "approved")
