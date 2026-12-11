from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from kit.runtime.dispatch import Refused
from kit.runtime.plans import save_bytes
from kit.runtime.promotion_baseline import restore_reports


class TrainReportRestoreTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = self.root/"evidence"
        self.destination = self.root/"restored"
        self.config = {"parsers": {"unit": ("junit", "checks/junit.xml")}}

    def test_baseline_replays_only_the_reports_named_by_the_default_branch(self):
        files = {name: save_bytes(self.store, data) for name, data in [
            ("evidence.md", b"verified rows"), ("checks/junit.xml", b"unit result"), ("notes", b"unrequested")]}
        restore_reports(self.destination, self.config, {"files": files}, self.store)
        self.assertEqual((self.destination/"checks/junit.xml").read_bytes(), b"unit result")
        self.assertEqual((self.destination/"evidence.md").read_bytes(), b"verified rows")
        self.assertFalse((self.destination/"notes").exists())

    def test_modified_evidence_cannot_be_used_as_the_default_branch_test_result(self):
        digest = save_bytes(self.store, b"measured test result")
        (self.store/digest).write_bytes(b"different test result")
        with self.assertRaisesRegex(Refused, "differs"):
            restore_reports(self.destination, self.config, {"files": {"checks/junit.xml": digest}}, self.store)
        self.assertFalse((self.destination/"checks/junit.xml").exists())
