import json
from pathlib import Path
import tempfile
import unittest

from kit.runtime import scope_intake
from kit.runtime.plans import save_bytes


class TaskDeliveryLaneTests(unittest.TestCase):
    def test_development_reads_the_issue_lane_from_its_verified_intake_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            witness = Path(tmp)/"journal"
            record = {"scope": {"body": "### Area\n- Lane: Trivial (single file)"}}
            evidence = save_bytes(witness.with_suffix(".scope-evidence"), json.dumps(record).encode())
            self.assertEqual(scope_intake.delivery_lane({"witness":str(witness)}, {"scope_evidence":evidence}), "Trivial")
            self.assertEqual(scope_intake.delivery_lane({"witness":str(witness)}, {"next":"resume-existing-pr","evidence":evidence}), "Trivial")

    def test_assignment_without_an_intake_record_does_not_invent_a_lane(self):
        self.assertIsNone(scope_intake.delivery_lane({}, {}))
