"""Each written outcome names a real scenario whose missing receipt prevents qualification."""
from pathlib import Path
import runpy
import unittest


class CriterionContractTests(unittest.TestCase):
    def test_a_missing_scenario_leaves_its_named_issue_criterion_pending(self):
        root=Path(__file__).resolve().parents[2]
        report=runpy.run_path(str(root/"report-release.py"))
        cases=report["fixture_bindings"](root)
        ids=report["registered_criteria"](root/"register/rules.tsv")
        self.assertEqual(set(cases),ids)
        self.assertEqual(len(list((root/"tests/criteria").glob("*.json"))),
                         len({key.split("/")[1] for key in ids}))
        evidence={case for group in cases.values() for case in group}
        receipt="retained.train-promote.Criteria1to6.test_train_rolls_up_all_merged_children_and_retries_partial_dependency_release"
        self.assertIn(receipt,evidence)
        result=report["coverage"](root,"a"*64,"b"*64,evidence-{receipt})
        for key,scenario in cases.items():
            with self.subTest(criterion=key):
                recorded=result["criteria"][key]
                self.assertEqual(recorded["missing"],[receipt] if receipt in scenario else [])
                self.assertEqual(recorded["result"],"pending" if receipt in scenario else "passed")
