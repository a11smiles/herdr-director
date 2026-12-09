import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from kit.runtime.dispatch import Refused
from kit.runtime.train_tracker import TrainTracker


class TrainParentLookupTests(unittest.TestCase):
    def setUp(self):
        self.github = Mock(config=SimpleNamespace(ready="Ready", merged="Merged", done="Done"))
        self.tracker = TrainTracker(self.github, "project", {"name": "Status"})

    def answer(self, issue, parent):
        self.github.call.return_value = {"data": {"node": {"id": issue, "parent": parent}}}

    def test_rollup_follows_the_direct_parent_reported_for_the_merged_issue(self):
        self.answer("task", {"id": "requirement"})
        self.assertEqual(self.tracker.read_parent("task"), "requirement")
        self.assertIn("id=task", self.github.call.call_args.args)

    def test_rollup_ends_when_the_verified_issue_has_no_parent(self):
        self.answer("feature", None)
        self.assertIsNone(self.tracker.read_parent("feature"))

    def test_another_issues_parent_cannot_be_used_for_rollup(self):
        self.answer("unrelated-task", {"id": "unrelated-requirement"})
        with self.assertRaisesRegex(Refused, "identity changed"):
            self.tracker.read_parent("task")
