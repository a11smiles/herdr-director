from pathlib import Path
import runpy
import sys
import unittest
from unittest.mock import patch

from kit.runtime import settings


class MetadataRequiredCheckTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        script = Path(settings.__file__).resolve().parents[1] / "scripts/pr-metadata.py"
        with patch.object(sys, "path", sys.path.copy()):
            cls.expand = staticmethod(runpy.run_path(str(script))["expand_metadata"])

    def test_registered_code_scanning_check_uses_its_shared_security_classification(self):
        checks = self.expand({"requiredChecks": ["CodeQL"]})["requiredChecks"]
        self.assertEqual(checks, [dict(name="CodeQL", source="check-run", kind="security", label="CodeQL code scanning")])

    def test_each_declared_workflow_result_keeps_its_kind_and_display_label(self):
        workflow = dict(name="Verify", workflow="verify.yml", results={"static": "Lint", "full-suite": "Unit"})
        checks = self.expand({"requiredChecks": [workflow]})["requiredChecks"]
        self.assertEqual(checks, [
            dict(name="Verify", workflow="verify.yml", source="check-run", kind="static", label="Lint"),
            dict(name="Verify", workflow="verify.yml", source="check-run", kind="full-suite", label="Unit")])

    def test_unknown_shared_check_cannot_silently_disappear_from_required_metadata(self):
        with self.assertRaisesRegex(ValueError, "unknown shared PR check"):
            self.expand({"requiredChecks": ["Unregistered check"]})
