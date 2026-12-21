"""A Task's Done is handed to the tracker, which tells the project's own workflow's Done from the owner's; a parent's is kept."""
import unittest
from unittest.mock import Mock

from kit.runtime.backlog import settle_merged


class SettleTaskDoneTests(unittest.TestCase):
    def tracker(self):
        return Mock(read=Mock(return_value=("Task", "Merged")), dependents=Mock(return_value=[]))

    def test_a_tasks_done_goes_to_the_tracker_to_be_judged(self):
        tracker = self.tracker()
        settle_merged(tracker, "issue", "Done", "Task")
        tracker.set_merged.assert_called_once_with("issue", expected="Done")

    def test_a_requirements_done_and_any_merged_are_left_alone(self):
        for status, kind in (("Done", "Requirement"), ("Done", None), ("Merged", "Task")):
            with self.subTest(status=status, kind=kind):
                tracker = self.tracker()
                settle_merged(tracker, "issue", status, kind)
                tracker.set_merged.assert_not_called()
