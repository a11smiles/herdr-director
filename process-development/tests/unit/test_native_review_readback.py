import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime.dispatch import Refused
from kit.runtime.native_review_worker import result
from kit.runtime.plans import save_bytes
from test_effects import MemoryStore


class NativeReviewReadbackTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.witness = Path(directory.name) / "head"
        self.cfg = {"project": "org/project", "machine": "host", "witness": str(self.witness)}
        self.subject = {"issue": 42, "head": "a" * 40}
        self.action = {"subject": self.subject, "stage": "native-review",
                       "assignedAgent": "reviewer", "status": "reserved"}
        self.store = MemoryStore()
        self.store.state.update(project=self.cfg["project"], owner={"machine": "host"},
                                actions={"receipt": self.action})

    def test_settled_readback_returns_the_archived_verdict_without_launching_another_review(self):
        text = "VERDICT: APPROVED\nThe written result is covered."
        digest = save_bytes(self.witness.with_suffix(".native-reviews"), json.dumps({"text": text}).encode())
        self.action.update(status="settled", assessment=digest)
        with patch("kit.runtime.worker_receipts.receive") as receive:
            observed = result(self.cfg, self.store, "receipt", self.subject)
        receive.assert_not_called()
        self.assertEqual(observed, {"receipt": "receipt", "subject": self.subject, "actor": "reviewer",
                                    "state": "settled", "text": text})

    def test_an_active_review_reads_the_existing_worker_before_reporting_its_state(self):
        self.action["status"] = "launched"
        with patch("kit.runtime.worker_receipts.receive", return_value=dict(self.action, status="acknowledged")) as read:
            observed = result(self.cfg, self.store, "receipt", self.subject)
        read.assert_called_once_with(self.cfg, self.store, "receipt", enabled=None)
        self.assertEqual(observed["state"], "acknowledged")
        self.assertNotIn("text", observed)
        self.action.update(status="settled")
        with patch("kit.runtime.worker_receipts.receive") as receive:
            observed = result(self.cfg, self.store, "receipt", self.subject)
        receive.assert_not_called()
        self.assertEqual(observed, {"receipt": "receipt", "subject": self.subject, "actor": "reviewer",
                                    "state": "settled"})

    def test_a_receipt_for_a_different_revision_cannot_supply_the_requested_verdict(self):
        with patch("kit.runtime.worker_receipts.receive") as receive:
            with self.assertRaisesRegex(Refused, "unknown native review receipt"):
                result(self.cfg, self.store, "receipt", dict(self.subject, head="b" * 40))
        receive.assert_not_called()
        for field, value in (("owner", {"machine": "other"}), ("project", "x")):
            with self.subTest(field), patch.dict(self.store.state, {field: value}), \
                    self.assertRaisesRegex(Refused, "unknown native review receipt"):
                result(self.cfg, self.store, "receipt", self.subject)
