import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from kit.runtime.delivery_review import assessment_bytes
from kit.runtime.dispatch import Refused


class SignedAssessmentReadbackTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.area = Path(folder.name)
        (self.area / "outbox").mkdir()
        self.raw = b'{"result":"passed"}'
        self.digest = hashlib.sha256(self.raw).hexdigest()
        self.report = self.area / "outbox" / (self.digest + ".assessment")
        self.report.write_bytes(self.raw)

    def test_reads_the_exact_worker_report_at_its_allowed_size(self):
        self.assertEqual(assessment_bytes(self.area, self.digest, limit=len(self.raw)), self.raw)

    def test_an_edited_report_cannot_satisfy_the_original_worker_receipt(self):
        self.report.write_bytes(b'{"result":"failed"}')
        with self.assertRaises(Refused):
            assessment_bytes(self.area, self.digest)

    def test_oversize_evidence_is_refused_even_if_it_matches_the_signed_digest(self):
        with self.assertRaises(Refused):
            assessment_bytes(self.area, self.digest, limit=len(self.raw)-1)
