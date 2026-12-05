import hashlib
import json
from pathlib import Path
import tempfile
import unittest
import subprocess
import sys

CHECK = Path(__file__).resolve().parents[2] / "audit-executables.py"


class AuditTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.release = self.root / "release"
        self.release.mkdir()
        self.manifest = self.root / "bindings.json"
        self.results = self.root / "results.json"
        self.results.write_text("{}")
        self.manifest.write_text("{}")

    def audit(self):
        return subprocess.run(
            [
                sys.executable,
                "-IB",
                str(CHECK),
                str(self.release),
                str(self.manifest),
                str(self.results),
            ],
            text=True,
            capture_output=True,
        )

    def test_unmapped_executables_including_hidden_and_interpreted(self):
        for name, contents in [
            (".hidden", "#!/bin/sh\ntrue\n"),
            ("helper.py", "if __name__ == '__main__': pass"),
            ("hook", "anything"),
        ]:
            (self.release / name).write_text(contents)
        (self.release / "hook").chmod(0o755)
        report = self.audit()
        self.assertEqual(report.returncode, 1)
        for name in (".hidden", "helper.py", "hook"):
            self.assertIn(name, report.stdout)

    def test_matching_cases_and_source_digest_are_required(self):
        p = self.release / "a.sh"
        p.write_text("exit 0")
        digest = hashlib.sha256(p.read_bytes()).hexdigest()
        self.manifest.write_text(
            json.dumps({"a.sh": ["wrapper.ok", "wrapper.invalid"]})
        )
        self.results.write_text(
            json.dumps({"a.sh": {"sha256": digest, "passed": ["wrapper.ok"]}})
        )
        self.assertEqual(self.audit().returncode, 1)
        self.results.write_text(
            json.dumps(
                {
                    "a.sh": {
                        "sha256": digest,
                        "passed": ["wrapper.ok", "wrapper.invalid"],
                    }
                }
            )
        )
        self.assertEqual(self.audit().returncode, 0)
        p.write_text("exit 1")
        self.assertEqual(self.audit().returncode, 1)

    def test_reject_external_symlink_and_deleted_entry(self):
        (self.release / "linked").symlink_to(self.manifest)
        self.manifest.write_text('{"gone":["example"]}')
        result = self.audit()
        self.assertEqual(result.returncode, 1)
        self.assertIn("linked", result.stdout)
        self.assertIn("gone", result.stdout)
