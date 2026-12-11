import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from kit.runtime.governor_check import measure, interpret, mac_interpreters, TARGET


class GovernorInterpreterDiscoveryTests(unittest.TestCase):
    def test_other_platforms_do_not_offer_mac_evidence(self):
        with patch.object(sys, "platform", "linux"), patch("shutil.which") as lookup:
            self.assertEqual(mac_interpreters(), [])
        lookup.assert_not_called()

    def test_two_paths_to_the_same_interpreter_do_not_qualify_as_two_environments(self):
        with tempfile.TemporaryDirectory() as tmp:
            prefix = Path(tmp)
            (prefix / "bin").mkdir()
            (prefix / "bin/python3").symlink_to(sys.executable)
            with patch.object(sys, "platform", "darwin"), patch("shutil.which", side_effect=["brew", sys.executable]), \
                    patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, stdout=tmp)):
                self.assertEqual(mac_interpreters(), [])

    def test_distinct_brewed_and_system_interpreters_are_both_selected(self):
        with tempfile.TemporaryDirectory() as tmp:
            prefix = Path(tmp)
            (prefix / "bin").mkdir()
            brewed = prefix / "bin/python3"
            brewed.touch()
            with patch.object(sys, "platform", "darwin"), patch("shutil.which", side_effect=["brew", sys.executable]), \
                    patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, stdout=tmp)):
                self.assertEqual(mac_interpreters(), [str(brewed), sys.executable])


class GovernorCheckTests(unittest.TestCase):
    def test_release_probe_exercises_both_nested_signal_cases(self):
        run = subprocess.run

        def run_on_fixture(*args, cwd, **kwargs):
            project = json.loads((cwd / "project.json").read_bytes())
            self.assertTrue((cwd / project["heavyRuns"]["wrapper"]).is_file())
            return run(*args, cwd=cwd, **kwargs)

        with patch("kit.runtime.governor_check.subprocess.run", side_effect=run_on_fixture):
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
