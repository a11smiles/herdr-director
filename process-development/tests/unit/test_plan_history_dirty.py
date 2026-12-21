import unittest

from kit.runtime.plan_history import progress


class DirtyHistoryTests(unittest.TestCase):
    def test_a_dangling_receipt_a_bare_baseline_and_a_native_review_without_subject_never_raise(self):
        state = dict(actions={"n": dict(stage="native-review", status="settled", disposition="approved")},
                     stages={"7/plan": ["gone"], "native/7/plan": ["n"]},
                     tasks={"7": dict(historyBaseline={})}, migrationInventory={})
        info = progress(state, 7)
        self.assertIn("turnsUsed", info)
        self.assertEqual(progress(dict(actions={}), 7)["turnsUsed"], 0)


if __name__ == "__main__":
    unittest.main()
