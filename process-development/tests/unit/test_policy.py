import json
from pathlib import Path
import unittest
from kit.runtime.dispatch import PROJECT_STAGES,STAGES,TERMINAL

POLICY=Path(__file__).resolve().parents[2]/"kit/policy"


class PolicyTests(unittest.TestCase):
    def test_budgets_match_actual_canonical_names(self):
        data=json.loads((POLICY/"stages.json").read_text())
        self.assertEqual(set(data["stages"]),STAGES)
        self.assertEqual(set(data["projectStages"]),PROJECT_STAGES)
        self.assertEqual(set(data["closedDispositions"]),TERMINAL)
        self.assertEqual(data["defaultMaximumDeliveries"],5)
