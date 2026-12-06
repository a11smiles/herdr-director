"""Check which shipped adapter suites the public retained command invokes."""
from pathlib import Path
import runpy
import sys
import unittest
from unittest.mock import patch


class RetainedCommandTests(unittest.TestCase):
    def test_runs_both_shipped_codex_suites_once(self):
        runner = Path(__file__).resolve().parents[1] / "run-tests.py"
        observed = []

        def record(argv, **kwargs):
            path = Path(argv[-1])
            self.assertTrue(path.is_file(), path)
            if path.parent.parts[-4:] == ("adapters", "codex", "scripts", "tests"):
                observed.append(path.name)

        with patch.object(sys, "argv", [str(runner), "--suite", "retained"]):
            with patch("subprocess.run", side_effect=record):
                runpy.run_path(str(runner), run_name="__main__")
        self.assertCountEqual(observed, ["run_loop_usage.py", "run_set_verdict.py"])
