import hashlib
import json
import tempfile
import unittest

from kit.runtime.dispatch import Refused
from kit.runtime.plan_limit import feedback
from kit.runtime.worker_receipts import action_area


class PlanLimitFindingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.cfg = dict(project="org/project", checkoutRoot=temp.name)
        self.action = "f" * 64
        self.area = action_area(self.cfg, self.action)
        self.area.mkdir()

    def finding(self, rows):
        data = json.dumps({"kind": "plan-findings", "findings": rows}).encode()
        digest = hashlib.sha256(data).hexdigest()
        path = self.area / ("finding-" + digest)
        path.write_bytes(data)
        return {"receipt": self.action, "finding": digest}, path

    def test_owner_receives_the_specific_unmet_criterion_and_extra_step_in_order(self):
        latest, _ = self.finding([
            dict(criterion="Read the captured head", expected="Match revision", observed="No revision"),
            dict(step="Add a new widget", expected="Remove step", observed="Outside scope")])
        self.assertEqual(feedback(self.cfg, latest),
                         "Read the captured head\nExpected: Match revision\nObserved: No revision\n\n"
                         "Add a new widget\nExpected: Remove step\nObserved: Outside scope")

    def test_modified_finding_cannot_be_attributed_to_the_review(self):
        latest, path = self.finding([])
        path.write_text('{"kind": "changed"}')
        with self.assertRaisesRegex(Refused, "differs from its signed receipt"):
            feedback(self.cfg, latest)

    def test_historical_review_without_feedback_reports_the_absence_of_a_finding(self):
        self.assertEqual(feedback(self.cfg, {"feedback": ""}), "The historical record contains no written finding.")
