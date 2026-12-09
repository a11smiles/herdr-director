from pathlib import Path
import unittest
from unittest.mock import patch

from kit.runtime.dispatch import Refused
from kit.runtime.monitor import retain_rate_hold
from test_effects import MemoryStore


class TrackerHoldOwnershipTests(unittest.TestCase):
    def setUp(self):
        self.db = MemoryStore()
        self.cfg = {"machine": "m", "project": "r"}
        self.receipt = "a"*64
        self.digest = "b"*64
        self.db.state.update(owner={"machine": "m", "terminal": "t1"}, actions={self.receipt:
            {"epoch": 1, "issue": 12, "stage": "qa", "status": "acknowledged"}})
        self.request = dict(schema=1, operation="rate-limit", project="r", epoch=1, issue=12, stage="qa",
                            cause=self.receipt, target=self.digest, expires=200)

    def submit(self):
        signed = self.request, self.digest, b'{"bucket":"rest","wakeAt":300}'
        with patch("kit.runtime.incidental.signed_report", return_value=signed):
            retain_rate_hold(self.cfg, self.db, Path("/fixture"), self.receipt, Path("/fixture/report"))

    def test_a_hold_received_after_the_worker_loses_ownership_cannot_pause_its_replacement(self):
        self.db.state["owner"]["machine"] = "replacement"
        with self.assertRaisesRegex(Refused, "current worker"):
            self.submit()
        self.assertEqual(self.db.tip, 0)

    def test_replaying_an_accepted_hold_after_expiry_keeps_its_original_deadline_and_stage_turn(self):
        with patch("kit.runtime.monitor.time.time", return_value=100):
            self.submit()
        original = self.db.read()
        with patch("kit.runtime.monitor.time.time", return_value=250):
            self.submit()
        self.assertEqual(self.db.read(), original)
        self.assertEqual(self.db.state["actions"][self.receipt]["rateHolds"][self.digest]["wakeAt"], 300)
