import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from kit.runtime.dispatch import Refused
from kit.runtime.train_tracker import TrainTracker


class TrainProjectItemTests(unittest.TestCase):
    def setUp(self):
        run = Mock(config=SimpleNamespace(ready="Queued", merged="Shipped", done="Closed"))
        self.tracker = TrainTracker(run, "own-project", {"name": "Stage"})

    @staticmethod
    def row(item, project="own-project", archived=False):
        return {"id": item, "project": {"id": project}, "isArchived": archived,
                "value": {"name": "Shipped"}}

    def test_only_the_active_item_on_the_configured_board_supplies_the_status(self):
        self.tracker.pages = Mock(return_value=[
            ({"issueType": {"name": "Task"}}, [self.row("elsewhere", "another-project"),
                                               self.row("archived", archived=True)]),
            ({"issueType": {"name": "Task"}}, [self.row("active")])])
        self.assertEqual(self.tracker.item("issue"), ("Task", "Merged", "active"))

    def test_two_active_items_on_the_same_board_cannot_authorize_a_status_write(self):
        self.tracker.pages = Mock(return_value=[
            ({"issueType": {"name": "Task"}}, [self.row("first"), self.row("second")])])
        with self.assertRaisesRegex(Refused, "ambiguous"):
            self.tracker.item("issue")

    def test_changing_the_issue_type_between_project_pages_invalidates_the_observation(self):
        for first, second in [(None, "Task"), ("Task", None), ("Task", "Requirement")]:
            with self.subTest(first=first, second=second):
                self.tracker.pages = Mock(return_value=[
                    ({"issueType": {"name": first} if first else None}, []),
                    ({"issueType": {"name": second} if second else None}, [self.row("active")])])
                with self.assertRaisesRegex(Refused, "type changed"):
                    self.tracker.item("issue")
