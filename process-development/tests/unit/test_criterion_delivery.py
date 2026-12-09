import unittest
from unittest.mock import Mock

from kit.runtime import requirement_review
from kit.runtime.dispatch import Refused


class CriterionDeliveryTests(unittest.TestCase):
    tasks = {8: {"criteria": ["Write the summary."]}}
    task_ref = {"task": 8, "criterion": 1}

    def assess(self, row, retired=(), verifier=None):
        return requirement_review.criterion_delivery_gaps(
            7, 1, row, self.tasks, retired, verifier or Mock())

    def test_implementation_and_verification_can_have_different_evidence_sources(self):
        proof = {"path": "verify.py", "quote": "summary"}
        row = {"criterion": 1, "expected": "Summary appears.", "implementation": [self.task_ref],
               "verification": [], "existing": {"implementation": [], "verification": [proof]}}
        verifier = Mock()
        self.assertEqual(self.assess(row, verifier=verifier), [])
        verifier.assert_called_once_with(proof)
        self.assertEqual(self.assess(row, retired={8}), [
            {"issue": 8, "reason": "retired aggregate cannot supply implementation for Requirement criterion 1"}])

    def test_reports_the_specific_missing_outcome_and_evidence(self):
        row = {"criterion": 1, "expected": "", "implementation": [], "verification": [],
               "existing": {"implementation": [], "verification": []}}
        self.assertEqual(self.assess(row), [
            {"issue": 7, "criterion": 1, "reason": reason} for reason in
            ("missing observable expected result", "missing implementation coverage", "missing verification coverage")])

    def test_refuses_invalid_or_repeated_child_criterion_references(self):
        row = {"criterion": 1, "expected": "Summary appears.", "implementation": [self.task_ref],
               "verification": [], "existing": {"implementation": [], "verification": []}}
        for refs in ([self.task_ref, self.task_ref], [{"task": 9, "criterion": 1}], [{"task": 8, "criterion": 2}]):
            with self.subTest(refs=refs), self.assertRaisesRegex(Refused, "direct Task criterion"):
                self.assess(dict(row, verification=refs))
