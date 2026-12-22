from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from kit.runtime.dispatch import Refused
from kit.runtime.train_tracker import PROJECT_AUTOMATION, TrainTracker


class TrainMergedStatusTests(unittest.TestCase):
    def setUp(self):
        self.run = Mock(config=SimpleNamespace(ready="Ready", merged="Merged", done="Done"))
        self.field = {"name": "Status"}
        self.tracker = TrainTracker(self.run, "project", self.field)
        self.write = self.run.tools.status_write.write_status

    def test_verified_merge_writes_only_the_registered_merged_status_for_its_item(self):
        for status, creator in (("Ready", "a11smiles"), ("Ready", PROJECT_AUTOMATION)):
            with self.subTest(status=status):
                self.write.reset_mock()
                self.tracker.detail = Mock(return_value=("Task", status, "item", creator))
                self.tracker.set_merged("issue", "Ready")
                self.tracker.detail.assert_called_once_with("issue")
                self.write.assert_called_once_with(self.run.gh, "project", "item", self.field, "Merged")

    def test_repeat_promotion_preserves_merged_and_the_owners_done_status(self):
        for status, creator in (("Merged", PROJECT_AUTOMATION), ("Done", "a11smiles"), ("Done", None), ("Done", PROJECT_AUTOMATION)):
            with self.subTest(status=status, creator=creator):
                self.tracker.detail = Mock(return_value=("Task", status, "item", creator))
                self.tracker.set_merged("issue", "Ready")
                self.write.assert_not_called()

    def test_owner_status_change_after_the_train_read_prevents_an_overwrite(self):
        self.tracker.detail = Mock(return_value=("Task", ("other", "Not Ready"), "item", None))
        with self.assertRaisesRegex(Refused, "status changed"):
            self.tracker.set_merged("issue", "Ready")
        self.write.assert_not_called()
