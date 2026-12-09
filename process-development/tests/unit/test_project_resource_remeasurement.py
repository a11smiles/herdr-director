import unittest
from unittest.mock import Mock

from kit.runtime.admission import LaunchHeld
from kit.runtime.broker import require_project_resources


class ProjectResourceRemeasurementTests(unittest.TestCase):
    def setUp(self):
        self.current = {"policy": "launch-rules", "hotFiles": [], "writeFiles": ["app.py"]}
        self.task = {}
        self.state = {"tasks": {"7": self.task}}
        self.measure = Mock(return_value=self.current)

    def test_development_refreshes_a_legacy_claim_without_write_scope(self):
        self.task["launchAdmission"] = {"policy": "launch-rules", "hotFiles": []}
        require_project_resources(self.state, 7, "development", self.measure, None)
        self.measure.assert_called_once_with(self.state, 7)
        self.assertEqual(self.task["launchAdmission"], self.current)

    def test_an_existing_current_claim_carries_into_qa_without_acquiring_another_slot(self):
        self.task["launchAdmission"] = self.current
        capacity = Mock()
        require_project_resources(self.state, 7, "qa", self.measure, capacity)
        self.measure.assert_not_called()
        capacity.assert_not_called()

    def test_a_held_reassessment_keeps_the_request_pending_for_recovery(self):
        self.task.update(launchAdmission=self.current, recheckClaims=True)
        self.measure.side_effect = LaunchHeld("launch held by free memory")
        with self.assertRaises(LaunchHeld):
            require_project_resources(self.state, 7, "development", self.measure, None)
        self.assertEqual(self.task, {"launchAdmission": self.current, "recheckClaims": True})
