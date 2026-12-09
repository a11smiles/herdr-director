from pathlib import Path
import subprocess
import sys
import unittest


class CompletionGateDistributionTests(unittest.TestCase):
    def test_adopted_project_rejects_an_oversize_issue_number_before_querying_the_tracker(self):
        tests=Path(__file__).resolve().parents[1]
        gate=tests/"fixtures/sample-project/.process/scripts/complete-check.py"
        result=subprocess.run([sys.executable,"-IB",gate,"9876543210","10"],
                              cwd=tests,capture_output=True,text=True,timeout=5)
        self.assertEqual(result.returncode,2,result.stderr)
        self.assertIn("usage:",result.stderr.lower())
