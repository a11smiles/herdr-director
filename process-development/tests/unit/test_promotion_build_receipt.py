import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from kit.runtime.dispatch import Refused
from kit.runtime.plans import read_plan, save_bytes
from kit.runtime.promotion_rebuild import rebuild


class PromotionBuildReceiptTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.storage = Path(directory.name)
        record = {"base": "a" * 40, "head": "b" * 40}
        assembly = save_bytes(self.storage, json.dumps({"record": record}).encode())
        self.candidate = {"next": "check-promotion-build", "assembly": assembly}
        self.measurement = dict(record, project="example/project", image="worker-image")

    def advance(self, measurement):
        _, result = rebuild(
            {"slug": "example/project"}, "example/project/train-promotion/slot", {"train": {}},
            self.candidate, self.storage, "worker-image", None, None, None, None,
            build=Mock(return_value=measurement))
        return result

    def test_a_passing_build_advances_the_exact_receipt_to_publication(self):
        measured = dict(self.measurement, passed=True)
        result = self.advance(measured)
        self.assertEqual(result["next"], "publish-promotion-build")
        self.assertEqual(json.loads(read_plan(self.storage, result["build"])), measured)

    def test_a_failed_build_saves_its_evidence_for_isolation(self):
        measured = dict(self.measurement, passed=False)
        result = self.advance(measured)
        self.assertEqual(result["next"], "isolate-promotion-build")
        self.assertEqual(json.loads(read_plan(self.storage, result["build"])), measured)

    def test_a_passing_build_from_another_project_revision_or_image_cannot_advance(self):
        for field in self.measurement:
            with self.subTest(field=field):
                measured = dict(self.measurement, passed=True)
                measured[field] = "different"
                with self.assertRaisesRegex(Refused, "different project, source or image"):
                    self.advance(measured)
