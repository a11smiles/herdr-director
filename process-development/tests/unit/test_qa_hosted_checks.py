from pathlib import Path
import runpy
import sys
import unittest
from unittest.mock import patch

from kit.runtime import delivery


class HostedQACheckTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        script = Path(delivery.__file__).resolve().parents[1] / "scripts" / "qa-gate-check.py"
        with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
            cls.gate = runpy.run_path(str(script))

    def test_a_skipped_optional_job_is_allowed_when_scanning_passed(self):
        checks = [{"name": "Analyze (python)", "bucket": "pass"},
                  {"name": "optional", "bucket": "skipping"}]
        self.assertEqual(self.gate["check_problems"](checks), [])

    def test_skipped_scanning_and_a_pending_verification_are_both_blocking(self):
        checks = [{"name": "CodeQL", "bucket": "skipping"}, {"name": "verify", "bucket": "pending"}]
        self.assertEqual(self.gate["check_problems"](checks),
                         ["G19: check CodeQL is skipping", "G19: check verify is pending"])

    def test_green_jobs_without_a_scanning_check_do_not_satisfy_qa(self):
        self.assertEqual(self.gate["check_problems"]([{"name": "verify", "bucket": "pass"}]),
                         ["G19: no code-scanning check (CodeQL or Analyze)"])

    def test_completion_counts_every_unresolved_thread(self):
        threads = [{"isResolved": True}, {"isResolved": False}, {"isResolved": False}]
        self.assertEqual(self.gate["thread_problems"](threads), ["G19: 2 review threads are unresolved"])
        self.assertEqual(self.gate["thread_problems"]([{"isResolved": True}]), [])
