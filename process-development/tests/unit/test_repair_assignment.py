import unittest

from kit.runtime import review_repair


class RepairAssignmentTests(unittest.TestCase):
    def setUp(self):
        self.pr = dict(pr=440, head="a" * 40)
        self.rejection = dict(record="b" * 64, train="train/2026-12-09-0130",
                              drop=dict(self.pr, reason="conflict", files=["model.md"]))
        self.state = dict(epoch=7, repairQueue=dict(epoch=7, routes=[
            dict(issue=413, next="verify-existing-pr", pulls=[self.pr], trainRejection=self.rejection)]))
        self.observation = dict(self.pr, issue=413, next="resume-existing-pr")

    def test_confirmed_drop_is_assigned_only_to_the_owning_issue_and_revision(self):
        self.assertEqual(review_repair.rejection_for_assignment(self.state, self.observation), self.rejection)
        for change in (dict(issue=414), dict(head="c" * 40), dict(pr=441)):
            with self.subTest(change=change):
                self.assertIsNone(review_repair.rejection_for_assignment(self.state, dict(self.observation, **change)))

    def test_old_director_epoch_cannot_assign_the_previous_owners_repair(self):
        self.state["epoch"] += 1
        self.assertIsNone(review_repair.rejection_for_assignment(self.state, self.observation))
