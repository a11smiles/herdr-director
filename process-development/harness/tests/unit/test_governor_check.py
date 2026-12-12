import hashlib
from pathlib import Path
import sys
import unittest

from kit.runtime.governor_check import measure, interpret, TARGET


class GovernorCheckTests(unittest.TestCase):
    def test_release_probe_exercises_both_nested_signal_cases(self):
        report=measure(hashlib.sha256(TARGET.read_bytes()).hexdigest(),interpreters=[sys.executable,sys.executable])
        self.assertEqual(len(report["runs"]),2)
        self.assertTrue(all(run["completed"] for run in report["runs"]),report)
        self.assertIn(report["result"],{"pass","fail"})

    def test_branch_requires_two_conclusive_runs_against_the_expected_subject(self):
        self.assertEqual(measure("0"*64,interpreters=[])["result"],"indeterminate")
        completed=lambda status:dict(completed=True,status=status)
        self.assertEqual(interpret([completed(0),completed(0)]),"pass")
        self.assertEqual(interpret([completed(1),completed(0)]),"fail")
        self.assertEqual(interpret([completed(1),dict(completed=False,status=1)]),"indeterminate")
        self.assertEqual(interpret([completed(0)]),"indeterminate")
