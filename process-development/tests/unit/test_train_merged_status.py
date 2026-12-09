from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from kit.runtime.dispatch import Refused
from kit.runtime.train_tracker import TrainTracker


class TrainMergedStatusTests(unittest.TestCase):
    def setUp(self):
        self.run = Mock(config=SimpleNamespace(ready="Ready", merged="Merged", done="Done"))
        self.field = {"name": "Status"}
        self.tracker = TrainTracker(self.run, "project", self.field)
        self.write = self.run.tools.status_write.write_status

    def test_verified_merge_writes_only_the_registered_merged_status_for_its_item(self):
        self.tracker.item = Mock(return_value=("Task", "Ready", "item"))
        self.tracker.set_merged("issue", "Ready")
        self.tracker.item.assert_called_once_with("issue")
        self.write.assert_called_once_with(self.run.gh, "project", "item", self.field, "Merged")

    def test_repeat_promotion_preserves_merged_and_manual_done_statuses(self):
        for status in ("Merged", "Done"):
            with self.subTest(status=status):
                self.tracker.item = Mock(return_value=("Task", status, "item"))
                self.tracker.set_merged("issue", "Ready")
                self.write.assert_not_called()

    def test_owner_status_change_after_the_train_read_prevents_an_overwrite(self):
        self.tracker.item = Mock(return_value=("Task", ("other", "Not Ready"), "item"))
        with self.assertRaisesRegex(Refused, "status changed"):
            self.tracker.set_merged("issue", "Ready")
        self.write.assert_not_called()
