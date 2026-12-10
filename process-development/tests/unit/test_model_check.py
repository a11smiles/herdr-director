import json
from pathlib import Path
import subprocess
import sys
import unittest


class ModelTests(unittest.TestCase):
    def test_actual_gate_and_negative_control(self):
        checker = Path(__file__).resolve().parents[2] / "model-check.py"
        ok = subprocess.run(
            [sys.executable, "-B", checker], capture_output=True, text=True
        )
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertGreater(json.loads(ok.stdout)["states"], 100)
        totals = json.loads(ok.stdout)["independent_stage_totals"]
        policy = json.loads((checker.parent/"kit/policy/stages.json").read_text())
        self.assertEqual(json.loads(ok.stdout)["project_stage_totals"],policy["projectStages"])
        self.assertEqual(set(totals),set(policy["stages"]))
        self.assertEqual(set(totals.values()), {5})
        bad = subprocess.run(
            [sys.executable, "-B", checker, "--limit", "4"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(bad.returncode, 1)
        self.assertIn("stage ceiling exceeded", bad.stderr)
