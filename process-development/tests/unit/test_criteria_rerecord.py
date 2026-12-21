import unittest

from kit.runtime import criteria_replan


class RerecordTests(unittest.TestCase):
    def test_the_same_words_written_differently_are_recorded_and_changed_words_still_go_back_to_plan(self):
        state = dict(tasks={"7": dict(approvedPlan="p", active=None, stage="development", criteria=["1. It works  fine."])})
        self.assertTrue(criteria_replan.rerecord(state, 7, ["It works fine."]))
        self.assertEqual(state["tasks"]["7"]["criteria"], ["It works fine."])
        self.assertFalse(criteria_replan.rerecord(state, 7, ["It works fine."]))
        self.assertFalse(criteria_replan.rerecord(state, 7, ["It works well."]))


if __name__ == "__main__":
    unittest.main()
