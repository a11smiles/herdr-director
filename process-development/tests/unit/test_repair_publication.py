import unittest
from unittest.mock import Mock

from kit.runtime.dispatch import Refused
from kit.runtime import review_repair


class RepairPublicationTests(unittest.TestCase):
    def setUp(self):
        self.action = dict(issue=413, repairPr=440, inputHead="a"*40, head="b"*40)
        self.pull = dict(pr=440, head=self.action["inputHead"], state="OPEN", branch="task-413",
                         base="main", headRepository="owner/r", baseRepository="owner/r")
        self.binding = dict(slug="owner/r", branch="main", project=dict(train=dict(branchPrefix="train/")))

    def test_repaired_commit_updates_only_its_original_pr_ref_then_checks_readback(self):
        observed = Mock(side_effect=[dict(pulls=[self.pull]), dict(pulls=[dict(self.pull, head="b"*40)])])
        push = Mock()
        review_repair.publish_repair(self.binding, self.action, observed, push)
        push.assert_called_once_with("refs/heads/task-413", "a"*40, "b"*40)
        self.assertEqual(observed.call_count, 2)

    def test_replayed_publication_accepts_the_already_verified_head(self):
        push = Mock()
        review_repair.publish_repair(self.binding, self.action,
                                     lambda *_:dict(pulls=[dict(self.pull, head="b"*40)]), push)
        push.assert_not_called()

    def test_changed_or_protected_target_refuses_publication(self):
        for change in (dict(head="c"*40), dict(branch="main"), dict(branch="train/example"),
                       dict(headRepository="fork/r")):
            with self.subTest(change=change), self.assertRaises(Refused):
                review_repair.publish_repair(self.binding, self.action,
                    lambda *_:dict(pulls=[dict(self.pull, **change)]), lambda *_: self.fail("unexpected push"))
