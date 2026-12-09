import hashlib
from io import BytesIO
from pathlib import Path
import tempfile
import unittest

from kit.runtime.dispatch import Refused
from kit.runtime.handoff import install_member


class HandoffEvidenceRestoreTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "evidence" / "result"
        self.content = b"verified evidence"
        self.digest = hashlib.sha256(self.content).hexdigest()

    def test_duplicate_install_reuses_the_verified_evidence_after_a_restart(self):
        install_member(self.path, BytesIO(self.content), self.digest)
        original = self.path.stat().st_ino
        install_member(self.path, BytesIO(b""), self.digest)
        self.assertEqual(self.path.stat().st_ino, original)
        self.assertEqual(self.path.read_bytes(), self.content)

    def test_interrupted_transfer_leaves_no_partial_evidence_on_the_successor(self):
        with self.assertRaisesRegex(Refused, "digest check"):
            install_member(self.path, BytesIO(self.content[:3]), self.digest)
        self.assertEqual(list(self.path.parent.iterdir()), [])

    def test_conflicting_existing_evidence_survives_a_refused_restore(self):
        self.path.parent.mkdir(mode=0o700)
        self.path.write_bytes(b"existing evidence")
        with self.assertRaisesRegex(Refused, "conflicts"):
            install_member(self.path, BytesIO(self.content), self.digest)
        self.assertEqual(self.path.read_bytes(), b"existing evidence")
