import unittest

from kit.runtime import assembly_worker
from kit.runtime.dispatch import Refused


class AssembledTrainMemberTests(unittest.TestCase):
    candidates = [{"pr": 11, "head": "a" * 40}, {"pr": 12, "head": "b" * 40}]

    def test_rejected_member_can_be_absent_from_the_assembled_train(self):
        assembly_worker.verify_members(self.candidates, [self.candidates[1]])

    def test_the_record_cannot_include_another_pr_or_an_unverified_head(self):
        for member in [{"pr": 99, "head": "b" * 40}, {"pr": 11, "head": "c" * 40}]:
            with self.subTest(member=member), self.assertRaises(Refused):
                assembly_worker.verify_members(self.candidates, [member])

    def test_the_receipt_preserves_selected_order_and_includes_each_pr_once(self):
        for sequence in ([self.candidates[0], self.candidates[0]], list(reversed(self.candidates))):
            with self.subTest(sequence=sequence), self.assertRaises(Refused):
                assembly_worker.verify_members(self.candidates, sequence)
